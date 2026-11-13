"""Durable snapshots of completed quick-review predictions."""
from __future__ import annotations

import json
import threading
import uuid
from datetime import datetime
from pathlib import Path


class PredictionHistoryService:
    """Keep recent completed quick-review result snapshots in the user data dir."""

    def __init__(self, path: Path, limit: int = 200):
        self.path = Path(path)
        self.limit = max(1, int(limit))
        self._lock = threading.RLock()

    def _read(self) -> list[dict]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [item for item in payload if isinstance(item, dict)] if isinstance(payload, list) else []

    def list(self, limit: int = 100) -> list[dict]:
        with self._lock:
            return self._read()[:max(1, min(int(limit), self.limit))]

    def get(self, record_id: str) -> dict | None:
        """Read one saved completed review without creating or changing it."""
        with self._lock:
            return next((item for item in self._read()
                         if str(item.get("id")) == str(record_id)), None)

    def _write(self, rows: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        temp_path.write_text(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        temp_path.replace(self.path)

    def rate(self, record_id: str, score: int, note: str = "") -> dict | None:
        """Store feedback on one saved prediction; scores 1–2 are queued for review."""
        score = int(score)
        if not 1 <= score <= 5:
            raise ValueError("评分必须是 1 到 5 分")
        feedback = {
            "score": score,
            "note": str(note or "").strip()[:500],
            "rated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "needs_review": score <= 2,
            "review_status": "待复盘" if score <= 2 else "已记录",
        }
        with self._lock:
            rows = self._read()
            record = next((item for item in rows if str(item.get("id")) == str(record_id)), None)
            if record is None:
                return None
            record["feedback"] = feedback
            self._write(rows)
            return record

    def remove(self, record_id: str) -> bool:
        """Remove exactly one history record and its feedback."""
        with self._lock:
            rows = self._read()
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
            "created_at": created_at or datetime.now().astimezone().isoformat(timespec="seconds"),
            "start_date": str(start_date or "").strip() or None,
            "end_date": str(end_date or "").strip() or None,
            "result": result if isinstance(result, dict) else {},
        }
        with self._lock:
            rows = [record, *self._read()]
            rows = rows[:self.limit]
            self._write(rows)
        return record
