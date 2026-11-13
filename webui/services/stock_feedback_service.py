"""Per-stock human review feedback kept separate from market scoring.

The three labels are a user's assessment of the usefulness of one completed
review, not a market outcome.  They therefore stay in a per-stock feedback
ledger and never update the global factor model.  Mature market labels remain
the only input to global factor-weight learning.
"""
from __future__ import annotations

import json
import math
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path


SCHEMA_VERSION = "stock-feedback-v1"
LABELS = {
    "poor": {"value": -1.0, "label": "差"},
    "fair": {"value": 0.0, "label": "中"},
    "excellent": {"value": 1.0, "label": "优秀"},
}
DEFAULT_HALF_LIFE_DAYS = 30.0
DEFAULT_PRIOR_COUNT = 3.0
MAX_BIAS = 6.0


def _clamp(value: float, lower: float, upper: float) -> float:
    return max(lower, min(upper, float(value)))


def _parse_time(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


class StockFeedbackService:
    """Append-only per-stock feedback with latest-per-review aggregation."""

    def __init__(self, path: Path, *, half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
                 prior_count: float = DEFAULT_PRIOR_COUNT, max_bias: float = MAX_BIAS):
        self.path = Path(path)
        self.half_life_days = max(1.0, float(half_life_days))
        self.prior_count = max(0.0, float(prior_count))
        self.max_bias = max(0.0, float(max_bias))
        self._lock = threading.RLock()

    def _read(self) -> list[dict]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if isinstance(payload, dict):
            payload = payload.get("events", [])
        return [row for row in payload if isinstance(row, dict)] if isinstance(payload, list) else []

    def _write(self, rows: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(self.path.suffix + ".tmp")
        temp.write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temp.replace(self.path)

    @staticmethod
    def _review_codes(history_record: dict | None) -> set[str]:
        if not isinstance(history_record, dict):
            return set()
        stocks = ((history_record.get("result") or {}).get("stocks") or [])
        return {str(row.get("code") or "").strip() for row in stocks if isinstance(row, dict)}

    def record(self, *, review_id: str, stock_code: str, label: str,
               history_record: dict | None, base_score: float | None = None,
               note: str = "") -> dict:
        """Record a feedback event only for a saved completed review.

        ``history_record`` is supplied by the caller after looking up the
        immutable prediction snapshot.  This prevents arbitrary browser input
        from creating a score for a stock that was never reviewed.
        """
        review_id = str(review_id or "").strip()
        stock_code = str(stock_code or "").strip()
        label = str(label or "").strip().lower()
        if not review_id or not stock_code:
            raise ValueError("review_id_and_stock_code_required")
        if label not in LABELS:
            raise ValueError("label_must_be_poor_fair_or_excellent")
        if str(history_record.get("id") if isinstance(history_record, dict) else "") != review_id:
            raise ValueError("review_not_found")
        if stock_code not in self._review_codes(history_record):
            raise ValueError("stock_not_in_review")
        history_stock = next(
            (row for row in ((history_record.get("result") or {}).get("stocks") or [])
             if isinstance(row, dict) and str(row.get("code") or "").strip() == stock_code),
            {},
        )
        # The browser-provided score is only a convenience for the response;
        # the correction ledger must be anchored to the immutable review
        # snapshot, never to a user-editable request field.
        snapshot_base = history_stock.get("base_decision_score", history_stock.get("decision_score"))
        try:
            if snapshot_base is not None:
                base_score = float(snapshot_base)
        except (TypeError, ValueError):
            base_score = None
        if base_score is not None and (not math.isfinite(base_score) or not 0 <= base_score <= 100):
            base_score = None
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock:
            rows = self._read()
            previous = next((row for row in reversed(rows)
                             if str(row.get("review_id")) == review_id
                             and str(row.get("stock_code")) == stock_code), None)
            event = {
                "schema_version": SCHEMA_VERSION,
                "event_id": uuid.uuid4().hex,
                "review_id": review_id,
                "stock_code": stock_code,
                "label": label,
                "label_text": LABELS[label]["label"],
                "label_value": LABELS[label]["value"],
                "base_score": _clamp(float(base_score), 0.0, 100.0) if base_score is not None else None,
                "note": str(note or "").strip()[:500],
                "created_at": now,
                "supersedes_event_id": previous.get("event_id") if previous else None,
            }
            self._write([event, *rows])
        return self.decorate_stock({"code": stock_code, "decision_score": base_score})

    def _latest_events(self, stock_code: str, rows: list[dict]) -> list[dict]:
        latest: dict[str, dict] = {}
        for row in rows:
            if str(row.get("stock_code") or "").strip() != stock_code:
                continue
            review_id = str(row.get("review_id") or "").strip()
            if review_id and review_id not in latest:
                latest[review_id] = row
        return list(latest.values())

    def snapshot(self, stock_code: str, *, now: datetime | None = None) -> dict:
        stock_code = str(stock_code or "").strip()
        if not stock_code:
            return {"feedback_status": "not_recorded", "feedback_count": 0,
                    "effective_feedback_count": 0, "feedback_bias": 0.0}
        now = now or datetime.now(timezone.utc)
        with self._lock:
            rows = self._read()
        events = self._latest_events(stock_code, rows)
        weighted = 0.0
        weight_sum = 0.0
        for row in events:
            created = _parse_time(row.get("created_at"))
            age_days = max(0.0, (now - created).total_seconds() / 86400.0) if created else self.half_life_days
            decay = math.exp(-math.log(2.0) * age_days / self.half_life_days)
            value = float(row.get("label_value") or 0.0)
            weighted += decay * value
            weight_sum += decay
        if not events or weight_sum <= 0:
            return {
                "feedback_status": "not_recorded",
                "feedback_count": 0,
                "effective_feedback_count": 0.0,
                "feedback_bias": 0.0,
                "feedback_label": None,
                "feedback_half_life_days": self.half_life_days,
            }
        smoothed = weighted / (self.prior_count + weight_sum)
        bias = _clamp(smoothed * self.max_bias, -self.max_bias, self.max_bias)
        latest = max(events, key=lambda row: _parse_time(row.get("created_at")) or datetime.min.replace(tzinfo=timezone.utc))
        return {
            "feedback_status": "recorded",
            "feedback_count": len(events),
            "effective_feedback_count": round(weight_sum, 4),
            "feedback_bias": round(bias, 4),
            "feedback_label": latest.get("label"),
            "feedback_half_life_days": self.half_life_days,
        }

    def decorate_stock(self, stock: dict) -> dict:
        """Attach experience feedback without changing scores or admission inputs."""
        result = dict(stock or {})
        code = str(result.get("code") or result.get("stock_code") or "").strip()
        base = result.get("base_decision_score", result.get("decision_score"))
        try:
            base_score = float(base) if base is not None else None
        except (TypeError, ValueError):
            base_score = None
        if base_score is not None and (not math.isfinite(base_score) or not 0 <= base_score <= 100):
            base_score = None
        meta = self.snapshot(code)
        result["base_decision_score"] = base_score
        result.update(meta)
        # Backward compatibility: historical rows may have persisted a feedback-
        # adjusted decision_score. Prefer their immutable base score and restore
        # the actual model score; feedback remains an adjacent UX annotation.
        result["decision_score"] = base_score
        result["feedback_experience_signal"] = meta.get("feedback_bias", 0.0)
        result["feedback_adjustment_applied_to_score"] = False
        return result

    def decorate_history(self, items: list[dict]) -> list[dict]:
        output = []
        for item in items or []:
            copied = dict(item)
            result = dict(copied.get("result") or {})
            result["stocks"] = [self.decorate_stock(stock) for stock in (result.get("stocks") or [])]
            copied["result"] = result
            output.append(copied)
        return output
