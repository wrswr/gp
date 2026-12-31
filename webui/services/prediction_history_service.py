"""Durable snapshots of completed quick-review predictions."""
from __future__ import annotations

import copy
import json
import threading
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo

_CN_TZ = _ZoneInfo("Asia/Shanghai")

def _cn_now():
    return datetime.now(_CN_TZ)

from pathlib import Path

_RETIRED_WEIGHTED_SCORE_FIELDS = (
    "decision_score_contract_version", "decision_score_coverage_pct",
    "decision_score_effective_weights", "decision_score_missing_dimensions",
    "information_score", "technical_score", "partial_score",
    "partial_score_weight_pct", "score_validation_status", "score_validation_note",
    "technical_breakdown", "technical_audit_notes", "coverage", "total_coverage_pct",
)


def _clear_retired_weighted_score(stock: dict) -> bool:
    """Remove retired weighted-score values from a saved review snapshot."""
    if not isinstance(stock, dict):
        return False
    observability = stock.get("quick_review_observability")
    legacy_observability = isinstance(observability, dict) and (
        observability.get("schema_version") == "quick-review-observability-v1"
        or any(key in observability for key in (
            "scores", "coverage_pct", "effective_weights", "score_was_recomputed",
        ))
    )
    has_weighted_score = (
        any(key in stock for key in (
            "decision_score_contract_version", "decision_score_coverage_pct",
            "decision_score_effective_weights", "decision_score_missing_dimensions",
            "information_score", "technical_score", "partial_score",
            "partial_score_weight_pct", "score_validation_status", "score_validation_note",
            "technical_breakdown", "technical_audit_notes",
        ))
        or stock.get("decision_score_status_note") == (
            "已下线的历史综合评分已移除；该记录未按当前研判逻辑重算"
        )
        or legacy_observability
    )
    changed = False
    if has_weighted_score:
        changed = True
        for key in _RETIRED_WEIGHTED_SCORE_FIELDS:
            if key in stock:
                stock.pop(key, None)
                changed = True
        if isinstance(observability, dict):
            if (observability.get("schema_version") == "quick-review-observability-v1"
                    or any(key in observability for key in (
                        "scores", "coverage_pct", "effective_weights", "score_was_recomputed",
                    ))):
                stock.pop("quick_review_observability", None)
                changed = True
        admission = stock.get("admission")
        if isinstance(admission, dict):
            admission["eligible"] = False
            admission["label"] = "历史准入未重算"
            admission.pop("score_validation_status", None)
            admission.pop("coverage_pct", None)
            admission.pop("basis", None)
            checks = admission.get("checks")
            if isinstance(checks, dict):
                for key in ("score", "score_validation", "coverage"):
                    checks.pop(key, None)
            details = admission.get("check_details")
            if isinstance(details, list):
                admission["check_details"] = [
                    item for item in details if not isinstance(item, dict)
                    or not any(token in str(item.get("name") or "").lower() for token in (
                        "score", "coverage", "研判分", "评分", "覆盖",
                    ))
                ]
            thresholds = admission.get("thresholds")
            if isinstance(thresholds, dict):
                thresholds.pop("min_score", None)
                thresholds.pop("min_coverage_pct", None)
            reasons = admission.get("reasons")
            if isinstance(reasons, list):
                admission["reasons"] = [
                    reason for reason in reasons
                    if not any(token in str(reason).lower() for token in (
                        "70/20/10", "decision score", "研判分", "评分", "覆盖率",
                    ))
                ]
                if "历史准入未按当前研判逻辑重算" not in admission["reasons"]:
                    admission["reasons"].append("历史准入未按当前研判逻辑重算")
        if stock.get("decision_score") is not None:
            stock["decision_score"] = None
            changed = True
        if stock.get("base_decision_score") is not None:
            stock["base_decision_score"] = None
            changed = True
        stock["decision_score_status"] = "unavailable"
        stock["decision_score_status_note"] = (
            "已下线的历史综合评分已移除；该记录未按当前研判逻辑重算"
        )
    return changed


def _sanitize_history_records(rows: list[dict]) -> None:
    for record in rows:
        result = record.get("result") if isinstance(record, dict) else None
        stocks = result.get("stocks") if isinstance(result, dict) else None
        weighted_snapshot_found = False
        for stock in stocks if isinstance(stocks, list) else []:
            weighted_snapshot_found = _clear_retired_weighted_score(stock) or weighted_snapshot_found
        if weighted_snapshot_found and isinstance(result, dict):
            result.pop("scored_count", None)
            result.pop("partial_scored_count", None)


def clear_invalid_decision_score(stock: dict) -> bool:
    """Clear the old result shape produced when scoring failed with zero coverage."""
    if (stock.get("processing_status") != "评分异常"
            or stock.get("total_coverage_pct") != 0
            or stock.get("decision_score") is None
            or any(stock.get(key) is not None for key in (
                "information_score", "technical_score", "partial_score", "base_decision_score",
            ))):
        return False
    stock["decision_score"] = None
    stock["decision_score_status"] = "unavailable"
    note = "评分异常且加权覆盖率为 0%，历史研判分无效"
    stock["decision_score_status_note"] = note
    admission = stock.get("admission")
    if isinstance(admission, dict):
        admission["eligible"] = False
        checks = admission.get("checks")
        if isinstance(checks, dict):
            checks.update(complete=False, score=False)
        reasons = admission.get("reasons")
        admission["reasons"] = [note, *(reasons if isinstance(reasons, list) else [])]
    return True


class PredictionHistoryService:
    """Keep recent completed quick-review result snapshots in the user data dir."""

    def __init__(self, path: Path, limit: int = 200):
        self.path = Path(path)
        self.limit = max(1, int(limit))
        self._lock = threading.RLock()
        self._cache_stat: tuple[int, int] | None = None
        self._cache_records: list[dict] | None = None

    def _read(self, *, copy_records: bool = True) -> list[dict]:
        try:
            st = self.path.stat()
            stat_key = (st.st_mtime_ns, st.st_size)
        except OSError:
            self._cache_stat = None
            self._cache_records = None
            return []
        if self._cache_stat == stat_key and self._cache_records is not None:
            return copy.deepcopy(self._cache_records) if copy_records else self._cache_records
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._cache_stat = None
            self._cache_records = None
            return []
        records = [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []
        for record in records:
            result = record.get("result")
            stocks = result.get("stocks") if isinstance(result, dict) else None
            for stock in stocks if isinstance(stocks, list) else []:
                if isinstance(stock, dict):
                    clear_invalid_decision_score(stock)
        _sanitize_history_records(records)
        self._cache_stat = stat_key
        # Summary reads are read-only, so let them walk the cached snapshot
        # without copying the entire (potentially multi-megabyte) history file.
        self._cache_records = records
        return copy.deepcopy(records) if copy_records else records

    def list(self, limit: int = 100) -> list[dict]:
        with self._lock:
            rows = self._read(copy_records=False)[:max(1, min(int(limit), self.limit))]
            return copy.deepcopy(rows)

    @staticmethod
    def _summarize_record(record: dict) -> dict:
        result = record.get("result") if isinstance(record.get("result"), dict) else {}
        raw_stocks = result.get("stocks") if isinstance(result.get("stocks"), list) else []
        compact_stocks = []
        for stock in raw_stocks:
            if not isinstance(stock, dict):
                continue
            adm = stock.get("admission") if isinstance(stock.get("admission"), dict) else {}
            compact_stocks.append({
                "code": stock.get("code"),
                "name": stock.get("name"),
                "admission": {"eligible": adm.get("eligible") is True},
            })
        return {
            "id": record.get("id"),
            "job_id": record.get("job_id"),
            "created_at": record.get("created_at"),
            "start_date": record.get("start_date"),
            "end_date": record.get("end_date"),
            "feedback": record.get("feedback"),
            "summary_only": True,
            "result": {"stocks": compact_stocks},
        }

    def list_summaries(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._read(copy_records=False)[:max(1, min(int(limit), self.limit))]
            return [self._summarize_record(item) for item in rows]

    def get(self, record_id: str) -> dict | None:
        """Read one saved completed review without creating or changing it."""
        with self._lock:
            record = next((item for item in self._read(copy_records=False)
                           if str(item.get("id")) == str(record_id)), None)
            return copy.deepcopy(record) if record is not None else None

    def _write(self, rows: list[dict]) -> None:
        _sanitize_history_records(rows)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
        try:
            with temp_path.open("w", encoding="utf-8", newline="") as stream:
                for chunk in encoder.iterencode(rows):
                    stream.write(chunk)
            temp_path.replace(self.path)
        except Exception:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        try:
            st = self.path.stat()
            self._cache_stat = (st.st_mtime_ns, st.st_size)
            # Callers pass private working lists. Keeping that list as the cache
            # avoids a second full copy of large historical review snapshots.
            self._cache_records = rows
        except OSError:
            self._cache_stat = None
            self._cache_records = None

    def rate(self, record_id: str, score: int, note: str = "") -> dict | None:
        """Store feedback on one saved prediction; scores 1–2 are queued for review."""
        score = int(score)
        if not 1 <= score <= 5:
            raise ValueError("评分必须是 1 到 5 分")
        feedback = {
            "score": score,
            "note": str(note or "").strip()[:500],
            "rated_at": _cn_now().astimezone().isoformat(timespec="seconds"),
            "needs_review": score <= 2,
            "review_status": "待复盘" if score <= 2 else "已记录",
        }
        with self._lock:
            cached_rows = self._read(copy_records=False)
            index = next((index for index, item in enumerate(cached_rows)
                          if str(item.get("id")) == str(record_id)), None)
            if index is None:
                return None
            rows = list(cached_rows)
            record = copy.deepcopy(rows[index])
            record["feedback"] = feedback
            rows[index] = record
            self._write(rows)
            return copy.deepcopy(record)

    def remove(self, record_id: str) -> bool:
        """Remove exactly one history record and its feedback."""
        with self._lock:
            rows = self._read(copy_records=False)
            remaining = [item for item in rows if str(item.get("id")) != str(record_id)]
            if len(remaining) == len(rows):
                return False
            self._write(remaining)
            return True

    def save(self, *, job_id: str, result: dict, start_date: str | None = None,
             end_date: str | None = None, created_at: str | None = None) -> dict:
        record = {
            "id": uuid.uuid4().hex,
            "job_id": str(job_id),
            "created_at": created_at or _cn_now().astimezone().isoformat(timespec="seconds"),
            "start_date": str(start_date or "").strip() or None,
            "end_date": str(end_date or "").strip() or None,
            "result": result if isinstance(result, dict) else {},
        }
        _sanitize_history_records([record])
        with self._lock:
            rows = [record, *self._read(copy_records=False)]
            rows = rows[:self.limit]
            self._write(rows)
        return copy.deepcopy(record)
