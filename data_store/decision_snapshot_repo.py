"""Append-only JSONL repository for multi-day decision research snapshots.

No production schema is changed here. Each run is an immutable directory;
later labels and corrections are separate append-only records.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import threading
from datetime import datetime
from typing import Any, Iterator


SCHEMA_VERSION = "w4-decision-ledger-v1"
_LOCAL_LOCK = threading.RLock()


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False, default=str).encode("utf-8")


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Serialize appends across threads and processes on supported hosts."""
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCAL_LOCK, lock_path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class DecisionSnapshotRepository:
    """Persist immutable run manifests, roster rows and later outcome rows."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def run_dir(self, run_id: str) -> Path:
        value = str(run_id or "").strip()
        if (not value or value in {".", ".."}
                or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for ch in value)):
            raise ValueError("run_id must contain only letters, digits, '-' or '_'")
        return self.root / SCHEMA_VERSION / value

    @staticmethod
    def _line(record: dict[str, Any]) -> bytes:
        return canonical_json(record) + b"\n"

    def create_run(self, manifest: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
        run_id = str(manifest.get("run_id") or "").strip()
        folder = self.run_dir(run_id)
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("完整 roster 必须至少含一条成员记录；空 roster 不创建快照")
        normalized = []
        for raw in candidates:
            if not isinstance(raw, dict):
                raise ValueError("roster 成员必须是 mapping")
            row = dict(raw)
            code = str(row.get("code") or row.get("instrument_id") or "").strip()
            if not code:
                raise ValueError("roster 成员必须有 code 或 instrument_id")
            row["code"] = code
            row["security_id"] = row.get("security_id") or row.get("instrument_id") or code
            row.pop("record_sha256", None)
            normalized.append(row)
        candidates = sorted(normalized, key=lambda row: (
            str(row.get("exchange") or ""), str(row.get("code") or "")
        ))
        codes = [str(row.get("code") or "").strip() for row in candidates]
        if any(not code for code in codes) or len(set(codes)) != len(codes):
            raise ValueError("roster 中 code 必须非空且唯一")
        eligible_count = sum(row.get("eligibility") == "eligible"
                             and row.get("scope_membership") == "in" for row in candidates)
        ineligible_count = sum(row.get("eligibility") == "ineligible"
                               or row.get("scope_membership") == "out" for row in candidates)
        unknown_count = len(candidates) - eligible_count - ineligible_count
        # The snapshot hash covers the supplied roster facts. Derived join keys
        # (decision_id and this hash itself) are excluded to avoid circularity.
        hash_rows = [{key: value for key, value in row.items()
                      if key not in {"decision_id", "universe_snapshot_hash"}}
                     for row in candidates]
        frozen_manifest = {**manifest, "schema_version": SCHEMA_VERSION,
                           "roster_count": len(candidates),
                           "eligible_count": eligible_count,
                           "ineligible_count": ineligible_count,
                           "unknown_count": unknown_count,
                           "universe_snapshot_hash": sha256_json(hash_rows)}
        frozen_manifest["manifest_sha256"] = sha256_json(frozen_manifest)
        folder.parent.mkdir(parents=True, exist_ok=True)
        # Exact replay is idempotent. A changed payload can never reuse a run id.
        if folder.exists():
            previous = self.records(run_id, "manifest.jsonl")
            previous_roster = self.records(run_id, "candidates.jsonl")
            expected_roster = [
                {**row, "run_id": run_id,
                 "record_sha256": sha256_json({**row, "run_id": run_id})}
                for row in candidates
            ]
            if (len(previous) == 1
                    and previous[0].get("manifest_sha256") == frozen_manifest["manifest_sha256"]
                    and previous_roster == expected_roster):
                return {"run_id": run_id, "path": str(folder),
                        "manifest_sha256": frozen_manifest["manifest_sha256"],
                        "universe_snapshot_hash": frozen_manifest["universe_snapshot_hash"],
                        "roster_count": len(candidates), "status": "duplicate_identical"}
            raise ValueError("run_id 已存在且内容不完全相同；不可覆盖，必须使用新 run_id")
        # mkdir is the immutable run-id claim; an existing run is never replaced.
        folder.mkdir()
        try:
            manifest_path = folder / "manifest.jsonl"
            with manifest_path.open("xb") as stream:
                stream.write(self._line(frozen_manifest))
                stream.flush()
                os.fsync(stream.fileno())
            roster_path = folder / "candidates.jsonl"
            with roster_path.open("xb") as stream:
                for row in candidates:
                    record = {**row, "run_id": run_id}
                    record["record_sha256"] = sha256_json(record)
                    stream.write(self._line(record))
                stream.flush()
                os.fsync(stream.fileno())
            with (folder / "outcomes.jsonl").open("xb") as stream:
                stream.flush()
                os.fsync(stream.fileno())
            events_path = folder / "events.jsonl"
            with events_path.open("xb") as stream:
                event = {"run_id": run_id, "event": "run_created",
                         "recorded_at": manifest.get("created_at"),
                         "manifest_sha256": frozen_manifest["manifest_sha256"]}
                event["event_sha256"] = sha256_json(event)
                stream.write(self._line(event))
        except Exception:
            # Preserve a failed partial run for audit; never delete evidence.
            try:
                self.append_event(run_id, {"event": "run_create_failed", "reason": "partial_write"})
            except Exception:
                pass
            raise
        return {"run_id": run_id, "path": str(folder),
                "manifest_sha256": frozen_manifest["manifest_sha256"],
                "universe_snapshot_hash": frozen_manifest["universe_snapshot_hash"],
                "roster_count": len(candidates)}

    def _append(self, run_id: str, filename: str, row: dict[str, Any], key_fields: tuple[str, ...]) -> dict[str, Any]:
        folder = self.run_dir(run_id)
        if not (folder / "manifest.jsonl").is_file():
            raise FileNotFoundError("未知 run；不得无 manifest 写入结果")
        record = {**row, "run_id": run_id}
        record["record_sha256"] = sha256_json(record)
        path = folder / filename
        with _file_lock(path):
            if path.exists():
                with path.open("rb") as stream:
                    for raw in stream:
                        if not raw.strip():
                            continue
                        previous = json.loads(raw)
                        if all(previous.get(key) == record.get(key) for key in key_fields):
                            if previous.get("record_sha256") == record["record_sha256"]:
                                return {"status": "duplicate_identical", "record_sha256": record["record_sha256"]}
                            raise ValueError("相同记录身份但内容不同；不可覆盖，必须追加更正事件和新记录身份")
            with path.open("ab") as stream:
                stream.write(self._line(record))
                stream.flush()
                os.fsync(stream.fileno())
        return {"status": "appended", "record_sha256": record["record_sha256"]}

    def append_outcome(self, run_id: str, outcome: dict[str, Any]) -> dict[str, Any]:
        outcome = dict(outcome)
        outcome.setdefault("horizon_days", outcome.get("horizon_trading_days"))
        outcome.setdefault("target_at", outcome.get("target_end_at"))
        required = ("decision_id", "code", "horizon_days", "evaluation_role", "label_state")
        if any(outcome.get(key) in (None, "") for key in required):
            raise ValueError("结果记录缺少 decision_id/code/期限/角色/成熟状态")
        outcome.setdefault("target_at", None)
        if outcome.get("label_state") == "mature":
            if not outcome.get("target_at") or not outcome.get("source_complete_through"):
                raise ValueError("mature 结果必须有明确 target_at 与 source_complete_through 水位")
            try:
                target_dt = datetime.fromisoformat(str(outcome["target_at"]).replace("Z", "+00:00"))
                watermark_dt = datetime.fromisoformat(str(outcome["source_complete_through"]).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("mature 结果 target_at 与 source_complete_through 必须是 ISO 时间") from exc
            if target_dt.tzinfo is None or watermark_dt.tzinfo is None:
                raise ValueError("mature 结果 target_at 与 source_complete_through 必须带时区")
            if watermark_dt < target_dt:
                raise ValueError("source_complete_through 早于 target_at，不能标记 mature")
        if outcome.get("label_state") == "mature" and not outcome.get("source_complete_through"):
            raise ValueError("mature 结果必须附 source_complete_through 水位")
        identity = ("decision_id", "code", "horizon_days", "target_at", "evaluation_role")
        return self._append(run_id, "outcomes.jsonl", outcome, identity)

    def append_event(self, run_id: str, event: dict[str, Any]) -> dict[str, Any]:
        event = {**event, "run_id": run_id}
        event.setdefault("recorded_at", None)
        event["event_sha256"] = sha256_json(event)
        folder = self.run_dir(run_id)
        if not (folder / "manifest.jsonl").is_file():
            raise FileNotFoundError("未知 run")
        path = folder / "events.jsonl"
        with _file_lock(path):
            with path.open("ab") as stream:
                stream.write(self._line(event))
                stream.flush()
                os.fsync(stream.fileno())
        return {"status": "appended", "event_sha256": event["event_sha256"]}

    def records(self, run_id: str, filename: str) -> list[dict[str, Any]]:
        if filename not in {"manifest.jsonl", "candidates.jsonl", "outcomes.jsonl", "events.jsonl"}:
            raise ValueError("unsupported ledger stream")
        path = self.run_dir(run_id) / filename
        if not path.is_file():
            return []
        with path.open("r", encoding="utf-8") as stream:
            return [json.loads(line) for line in stream if line.strip()]
