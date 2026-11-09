"""Explicit-root append-only local repository for C4 research snapshots/events."""
from __future__ import annotations

from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import threading
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_SNAPSHOT_SCHEMA = "portfolio-c4-snapshot-v1"
_EVENT_SCHEMA = "portfolio-c4-event-v1"
_LABEL_SCHEMA = "portfolio-c4-maturity-label-v1"
_PROCESS_LOCK = threading.RLock()


class RepositoryError(ValueError):
    """Fail-closed repository contract error."""


class SnapshotConflict(RepositoryError):
    """An immutable identity was reused with different content."""


def _json_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            raise RepositoryError("nonfinite_number")
        return value
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise RepositoryError("invalid_json_key")
        return {key: _json_value(value[key]) for key in sorted(value)}
    raise RepositoryError("non_json_value")


def canonical_hash(value: dict) -> str:
    material = json.dumps(_json_value(value), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
    return hashlib.sha256(material).hexdigest()


def _encode(value: dict) -> bytes:
    return json.dumps(_json_value(value), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def _record_digest(value: dict) -> str:
    material = deepcopy(value)
    material.pop("content_hash", None)
    return canonical_hash(material)


def _decode(path: Path) -> dict:
    try:
        raw = path.read_bytes()
        result = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RepositoryError("record_corrupt_or_unreadable") from exc
    if not isinstance(result, dict):
        raise RepositoryError("record_not_object")
    return result


class PortfolioSnapshotRepository:
    """Atomic append-only JSON repository rooted only at an explicit directory."""

    def __init__(self, root: str | os.PathLike[str]):
        if root is None:
            raise ValueError("explicit_root_required")
        requested = Path(root).expanduser()
        if not requested.is_absolute():
            raise ValueError("root_must_be_absolute")
        self.root = requested.resolve(strict=False)
        self._snapshots = self.root / "snapshots"
        self._events = self.root / "events"
        self._labels = self.root / "labels"

    def _contained(self, path: Path) -> Path:
        resolved = path.resolve(strict=False)
        try:
            resolved.relative_to(self.root)
        except ValueError as exc:
            raise RepositoryError("path_outside_root") from exc
        current = self.root
        for part in resolved.relative_to(self.root).parts:
            current = current / part
            if current.is_symlink():
                raise RepositoryError("symlink_path_rejected")
        return resolved

    @staticmethod
    def _safe_id(value: Any, field: str) -> str:
        if not isinstance(value, str) or not value or value in {".", ".."} or any(c in value for c in "/\\\0"):
            raise RepositoryError(f"{field}_invalid")
        return value

    def _atomic_write(self, destination: Path, data: bytes) -> None:
        destination = self._contained(destination)
        parent = self._contained(destination.parent)
        parent.mkdir(parents=True, exist_ok=True)
        temp = self._contained(parent / ("." + destination.name + ".tmp-" + hashlib.sha256(data).hexdigest()))
        if destination.exists():
            raise SnapshotConflict("immutable_path_exists")
        try:
            with open(temp, "xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            # Same-directory atomic create; never replace an existing record.
            os.link(temp, destination)
            temp.unlink()
            try:
                fd = os.open(parent, os.O_RDONLY)
                try: os.fsync(fd)
                finally: os.close(fd)
            except OSError:
                pass
        finally:
            if temp.exists():
                temp.unlink()

    @contextmanager
    def _append_lock(self, snapshot_id: str, kind: str):
        """Root-contained OS lock serializing chain reads and appends."""
        lock_path = self._contained(self.root / ".locks" / f"{snapshot_id}-{kind}.lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+b") as stream:
            if os.name == "nt":
                import msvcrt
                stream.seek(0, os.SEEK_END)
                if stream.tell() == 0:
                    stream.write(b"0")
                    stream.flush()
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
                try:
                    yield
                finally:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)

    @staticmethod
    def _validate_evidence(record: dict, kind: str) -> None:
        schema = _EVENT_SCHEMA if kind == "event" else _LABEL_SCHEMA
        if record.get("schema_version", schema) != schema:
            raise RepositoryError(f"{kind}_schema_invalid")
        discriminator = "event_type" if kind == "event" else "label_status"
        if not isinstance(record.get(discriminator), str) or not record[discriminator].strip():
            raise RepositoryError(f"{kind}_{discriminator}_required")
        for field in ("recorded_at", "observed_at"):
            value = record.get(field)
            if not isinstance(value, str):
                raise RepositoryError(f"{kind}_{field}_required")
            try:
                stamp = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except (TypeError, ValueError, OverflowError) as exc:
                raise RepositoryError(f"{kind}_{field}_invalid") from exc
            if stamp.tzinfo is None or stamp.utcoffset() is None:
                raise RepositoryError(f"{kind}_{field}_timezone_required")
        refs, hashes = record.get("source_refs"), record.get("source_hashes")
        if not isinstance(refs, (dict, list)) or not refs:
            raise RepositoryError(f"{kind}_source_refs_required")
        if not isinstance(hashes, (dict, list)) or not hashes:
            raise RepositoryError(f"{kind}_source_hashes_required")
        _json_value(refs); _json_value(hashes)

    @staticmethod
    def _validate_actualization_case(record: dict, snapshot: dict) -> None:
        case = record.get("actualization_case")
        if not isinstance(case, dict):
            raise RepositoryError("actualization_case_required")
        required = {"as_of", "currency", "cash_reconciliation_tolerance", "portfolio_snapshot_id",
                    "portfolio_snapshot_hash", "target_date", "target_session", "calendar_id",
                    "calendar_hash", "session_timezone", "price_basis", "starting_state", "requested_deltas", "fills",
                    "cash_flows", "actual_costs", "corporate_actions", "terminal_state"}
        if required - set(case):
            raise RepositoryError("actualization_case_fields_missing")
        if (case.get("portfolio_snapshot_id") != snapshot.get("snapshot_id")
                or case.get("portfolio_snapshot_hash") != snapshot.get("content_hash")):
            raise RepositoryError("actualization_snapshot_binding_mismatch")
        if (not isinstance(case.get("currency"), str) or not case["currency"].strip()
                or not isinstance(case.get("target_date"), str) or not case["target_date"].strip()
                or not isinstance(case.get("target_session"), str) or not case["target_session"].strip()
                or not isinstance(case.get("calendar_id"), str) or not case["calendar_id"].strip()
                or not isinstance(case.get("calendar_hash"), str) or not case["calendar_hash"].strip()
                or not isinstance(case.get("session_timezone"), str) or not case["session_timezone"].strip()
                or not isinstance(case.get("price_basis"), str) or not case["price_basis"].strip()):
            raise RepositoryError("actualization_identity_invalid")
        try:
            datetime.strptime(case["target_date"], "%Y-%m-%d")
        except (TypeError, ValueError) as exc:
            raise RepositoryError("actualization_target_date_invalid") from exc
        if (len(case["calendar_hash"]) != 64
                or any(char not in "0123456789abcdefABCDEF" for char in case["calendar_hash"])):
            raise RepositoryError("actualization_calendar_hash_invalid")
        tolerance = case.get("cash_reconciliation_tolerance")
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)) or tolerance < 0:
            raise RepositoryError("actualization_cash_tolerance_invalid")
        quantity_tolerance = case.get("quantity_reconciliation_tolerance", 0)
        if (isinstance(quantity_tolerance, bool) or not isinstance(quantity_tolerance, (int, float))
                or quantity_tolerance < 0 or not float("-inf") < quantity_tolerance < float("inf")):
            raise RepositoryError("actualization_quantity_tolerance_invalid")
        try:
            ZoneInfo(case["session_timezone"])
        except (ZoneInfoNotFoundError, TypeError, ValueError) as exc:
            raise RepositoryError("actualization_session_timezone_invalid") from exc
        try:
            as_of = datetime.fromisoformat(case["as_of"].strip().replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError, OverflowError) as exc:
            raise RepositoryError("actualization_as_of_invalid") from exc
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise RepositoryError("actualization_as_of_timezone_required")
        event_ids: set[str] = set()

        def timestamp(value: Any, field: str) -> datetime:
            if not isinstance(value, str): raise RepositoryError(f"actualization_{field}_required")
            try: parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            except (TypeError, ValueError, OverflowError) as exc:
                raise RepositoryError(f"actualization_{field}_invalid") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise RepositoryError(f"actualization_{field}_timezone_required")
            if parsed > as_of: raise RepositoryError(f"actualization_{field}_after_as_of")
            return parsed

        def provenance(row: dict, prefix: str) -> None:
            for field in ("source_ref", "source_hash"):
                value = row.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise RepositoryError(f"actualization_{prefix}_{field}_required")
                if field == "source_hash" and (len(value) != 64
                        or any(char not in "0123456789abcdefABCDEF" for char in value)):
                    raise RepositoryError(f"actualization_{prefix}_{field}_invalid")

        timestamp(record.get("observed_at"), "event_observed_at")
        timestamp(record.get("recorded_at"), "event_recorded_at")

        def numeric(row: dict, field: str, *, nonnegative: bool = False, positive: bool = False) -> float:
            value = row.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not (float("-inf") < value < float("inf")):
                raise RepositoryError(f"actualization_{field}_invalid")
            if nonnegative and value < 0 or positive and value <= 0:
                raise RepositoryError(f"actualization_{field}_range_invalid")
            return float(value)

        def unique_id(row: dict, field: str = "id") -> None:
            value = row.get(field)
            if not isinstance(value, str) or not value.strip() or value in event_ids:
                raise RepositoryError("actualization_event_id_missing_or_duplicate")
            event_ids.add(value)

        for state_name in ("starting_state", "terminal_state"):
            state = case[state_name]
            if not isinstance(state, dict): raise RepositoryError(f"actualization_{state_name}_invalid")
            timestamp(state.get("observed_at"), f"{state_name}_observed_at")
            timestamp(state.get("recorded_at"), f"{state_name}_recorded_at")
            provenance(state, state_name)
            numeric(state, "cash_balance") if state_name == "starting_state" else numeric(state, "ending_cash")
            if state.get("currency") != case["currency"]:
                raise RepositoryError(f"actualization_{state_name}_currency_mismatch")
            if state_name == "terminal_state" and (
                    state.get("target_date") != case["target_date"]
                    or state.get("target_session") != case["target_session"]
                    or state.get("calendar_id") != case["calendar_id"]
                    or state.get("calendar_hash") != case["calendar_hash"]
                    or state.get("price_basis") != case["price_basis"]):
                raise RepositoryError("actualization_terminal_identity_mismatch")
            positions = state.get("positions")
            if not isinstance(positions, list): raise RepositoryError(f"actualization_{state_name}_positions_invalid")
            codes: set[str] = set()
            for position in positions:
                if not isinstance(position, dict): raise RepositoryError("actualization_position_invalid")
                code = position.get("code")
                if not isinstance(code, str) or not code.strip() or code in codes: raise RepositoryError("actualization_position_code_invalid")
                codes.add(code)
                numeric(position, "quantity")
                numeric(position, "mark_price", positive=True)
                timestamp(position.get("mark_at"), "mark_at")
                provenance(position, "position")
                if position.get("currency") != case["currency"] or position.get("basis") != case["price_basis"]:
                    raise RepositoryError("actualization_position_identity_mismatch")

        requested_codes: set[str] = set()
        collections = (("requested_deltas", ("code", "quantity_delta")),
                       ("fills", ("fill_id", "quantity", "price", "fees")),
                       ("cash_flows", ("flow_id", "amount")),
                       ("actual_costs", ("cost_id", "amount")),
                       ("corporate_actions", ("action_id", "code", "quantity_delta", "cash_in_lieu")))
        for name, fields in collections:
            rows = case[name]
            if not isinstance(rows, list): raise RepositoryError(f"actualization_{name}_invalid")
            for row in rows:
                if not isinstance(row, dict): raise RepositoryError(f"actualization_{name}_row_invalid")
                if name == "requested_deltas":
                    if not isinstance(row.get("code"), str) or not row["code"].strip(): raise RepositoryError("actualization_requested_code_invalid")
                    if row["code"] in requested_codes: raise RepositoryError("actualization_requested_code_duplicate")
                    requested_codes.add(row["code"])
                    numeric(row, "quantity_delta")
                elif name == "fills":
                    unique_id(row, "fill_id")
                    if not isinstance(row.get("code"), str) or not row["code"].strip(): raise RepositoryError("actualization_fill_code_invalid")
                    if row.get("side") not in {"buy", "sell"}: raise RepositoryError("actualization_fill_side_invalid")
                    numeric(row, "quantity", positive=True); numeric(row, "price", positive=True); numeric(row, "fees", nonnegative=True)
                    for field in ("target_date", "target_session", "basis"):
                        if not isinstance(row.get(field), str) or not row[field].strip():
                            raise RepositoryError(f"actualization_fill_{field}_required")
                    if (row["target_date"] != case["target_date"]
                            or row["target_session"] != case["target_session"]
                            or row["basis"] != case["price_basis"]):
                        raise RepositoryError("actualization_fill_identity_mismatch")
                elif name == "cash_flows":
                    unique_id(row, "flow_id"); numeric(row, "amount")
                    if row.get("kind") not in {"external_capital", "investment_income"}: raise RepositoryError("actualization_cash_flow_kind_invalid")
                elif name == "actual_costs":
                    unique_id(row, "cost_id"); numeric(row, "amount", nonnegative=True)
                else:
                    unique_id(row, "action_id"); numeric(row, "quantity_delta"); numeric(row, "cash_in_lieu")
                    if not isinstance(row.get("code"), str) or not row["code"].strip(): raise RepositoryError("actualization_action_code_invalid")
                    for field in ("effective_session",):
                        if not isinstance(row.get(field), str) or not row[field].strip():
                            raise RepositoryError(f"actualization_action_{field}_required")
                    timestamp(row.get("observed_at"), "corporate_actions_observed_at")
                    timestamp(row.get("recorded_at"), "corporate_actions_recorded_at")
                if name in {"fills", "cash_flows", "actual_costs", "corporate_actions"} and row.get("currency") != case["currency"]:
                    raise RepositoryError(f"actualization_{name}_currency_mismatch")
                if name in {"fills", "cash_flows", "actual_costs"}:
                    timestamp(row.get("observed_at"), f"{name}_observed_at")
                    timestamp(row.get("recorded_at"), f"{name}_recorded_at")
                provenance(row, name)

        request = snapshot.get("request")
        allocation = request.get("allocation") if isinstance(request, dict) else None
        target_weights = allocation.get("target_weights") if isinstance(allocation, dict) else None
        if not isinstance(target_weights, dict):
            raise RepositoryError("actualization_snapshot_allocation_missing")
        expected_codes: set[str] = set()
        for code, weight in target_weights.items():
            if (not isinstance(code, str) or not code.strip() or isinstance(weight, bool)
                    or not isinstance(weight, (int, float)) or not float("-inf") < weight < float("inf") or weight < 0):
                raise RepositoryError("actualization_snapshot_allocation_weights_invalid")
            if weight > 0:
                expected_codes.add(code)
        if not expected_codes or requested_codes != expected_codes:
            raise RepositoryError("actualization_requested_members_snapshot_mismatch")

    def _read_commit(self, body_path: Path, marker_path: Path, expected_hash: str) -> dict:
        body_path = self._contained(body_path); marker_path = self._contained(marker_path)
        if not marker_path.is_file():
            raise RepositoryError("commit_marker_missing")
        marker = _decode(marker_path)
        record = _decode(body_path)
        if marker.get("content_hash") != expected_hash or _record_digest(record) != expected_hash:
            raise RepositoryError("record_hash_mismatch")
        if marker.get("record_id") != record.get("snapshot_id", record.get("event_id", record.get("label_id"))):
            raise RepositoryError("commit_identity_mismatch")
        return deepcopy(record)

    def create_snapshot(self, snapshot: dict) -> dict:
        if not isinstance(snapshot, dict):
            raise RepositoryError("snapshot_must_be_object")
        clean = _json_value(snapshot)
        supplied_id = clean.get("snapshot_id")
        if supplied_id is None:
            supplied_id = "portfolio:" + canonical_hash(clean)
        snapshot_id = self._safe_id(supplied_id, "snapshot_id")
        clean["snapshot_id"] = snapshot_id
        clean.setdefault("schema_version", _SNAPSHOT_SCHEMA)
        digest = canonical_hash(clean)
        clean["content_hash"] = digest
        body = self._snapshots / snapshot_id / "body.json"
        marker = self._snapshots / snapshot_id / "commit.json"
        with _PROCESS_LOCK:
            if body.exists() or marker.exists():
                if not body.is_file() or not marker.is_file():
                    raise RepositoryError("snapshot_partial_commit")
                marker_record = _decode(marker)
                stored_digest = marker_record.get("content_hash")
                if not isinstance(stored_digest, str):
                    raise RepositoryError("snapshot_commit_hash_missing")
                existing = self._read_commit(body, marker, stored_digest)
                if existing != clean:
                    raise SnapshotConflict("snapshot_identity_content_conflict")
                return deepcopy(existing)
            self._atomic_write(body, _encode(clean))
            try:
                self._atomic_write(marker, _encode({"record_id": snapshot_id, "content_hash": digest}))
            except Exception:
                # A body without its marker is never a successful record; retain
                # evidence for explicit recovery rather than deleting or repairing it.
                raise RepositoryError("snapshot_commit_interrupted")
        return deepcopy(clean)

    def get_snapshot(self, snapshot_id: str) -> dict:
        ident = self._safe_id(snapshot_id, "snapshot_id")
        body = self._contained(self._snapshots / ident / "body.json")
        marker = self._contained(self._snapshots / ident / "commit.json")
        record = _decode(body)
        digest = record.get("content_hash")
        if not isinstance(digest, str):
            raise RepositoryError("snapshot_hash_missing")
        clean = deepcopy(record); clean.pop("content_hash", None)
        if canonical_hash(clean) != digest:
            raise RepositoryError("snapshot_hash_mismatch")
        verified = self._read_commit(body, marker, digest)
        if verified.get("snapshot_id") != ident:
            raise RepositoryError("snapshot_identity_mismatch")
        return deepcopy(verified)

    def _records(self, directory: Path, snapshot_id: str, kind: str) -> list[dict]:
        base = self._contained(directory / self._safe_id(snapshot_id, "snapshot_id"))
        if not base.exists():
            return []
        records = []
        for body in sorted(base.glob("*.json")):
            if body.name.endswith(".commit.json"):
                continue
            body = self._contained(body)
            marker = self._contained(body.with_name(body.stem + ".commit.json"))
            raw = _decode(body); digest = raw.get("content_hash")
            if not isinstance(digest, str): raise RepositoryError("record_hash_missing")
            verified = self._read_commit(body, marker, digest)
            if verified.get("portfolio_snapshot_id") != snapshot_id or verified.get("record_kind") != kind:
                raise RepositoryError("record_parent_or_kind_mismatch")
            records.append(verified)
        self._verify_chain(records)
        return records

    @staticmethod
    def _verify_chain(records: list[dict]) -> None:
        previous = None
        for ordinal, record in enumerate(records, 1):
            if record.get("ordinal") != ordinal or record.get("previous_hash") != previous:
                raise RepositoryError("append_chain_broken")
            previous = record.get("content_hash")

    def _append(self, *, directory: Path, snapshot_id: str, record: dict,
                idempotency_key: str, kind: str) -> dict:
        ident = self._safe_id(snapshot_id, "snapshot_id")
        key = self._safe_id(idempotency_key, "idempotency_key")
        parent = self.get_snapshot(ident)
        clean = _json_value(record)
        if kind == "event" and clean.get("event_type") == "actualization_case":
            self._validate_actualization_case(clean, parent)
        supplied_id = clean.get("event_id" if kind == "event" else "label_id")
        if supplied_id is None:
            supplied_id = f"{kind}:{canonical_hash(clean)}"
        record_id = self._safe_id(supplied_id, f"{kind}_id")
        clean["event_id" if kind == "event" else "label_id"] = record_id
        clean.setdefault("schema_version", _EVENT_SCHEMA if kind == "event" else _LABEL_SCHEMA)
        clean["record_kind"] = kind
        clean["portfolio_snapshot_id"] = ident
        clean["idempotency_key"] = key
        request_hash = canonical_hash(clean)
        with _PROCESS_LOCK, self._append_lock(ident, kind):
            existing = self._records(directory, ident, kind)
            for item in existing:
                if item.get("idempotency_key") == key:
                    if item.get("request_hash") == request_hash:
                        return deepcopy(item)
                    raise SnapshotConflict("idempotency_content_conflict")
                if item.get("event_id" if kind == "event" else "label_id") == record_id:
                    raise SnapshotConflict("record_id_content_conflict")
            ordinal = len(existing) + 1
            previous_hash = existing[-1].get("content_hash") if existing else None
            clean.update({"ordinal": ordinal, "previous_hash": previous_hash, "request_hash": request_hash})
            if kind == "label":
                self._validate_label_supersedes(clean, existing)
            digest = canonical_hash(clean)
            clean["content_hash"] = digest
            record_path = self._contained(directory / ident / f"{ordinal:08d}-{record_id}.json")
            marker_path = record_path.with_name(record_path.stem + ".commit.json")
            self._atomic_write(record_path, _encode(clean))
            try:
                self._atomic_write(marker_path, _encode({"record_id": record_id, "content_hash": digest}))
            except Exception as exc:
                raise RepositoryError("append_commit_interrupted") from exc
            return deepcopy(clean)

    @staticmethod
    def _validate_label_supersedes(label: dict, existing: list[dict]) -> None:
        supersedes = label.get("supersedes")
        current = [row for row in existing if row.get("label_status") not in {"superseded", "pending", "incomplete"}]
        if supersedes is None:
            if current:
                raise RepositoryError("label_revision_requires_supersedes")
            return
        ids = {row.get("label_id") for row in existing}
        if supersedes not in ids:
            raise RepositoryError("label_supersedes_target_missing")

    def append_event(self, snapshot_id: str, event: dict, idempotency_key: str) -> dict:
        if not isinstance(event, dict): raise RepositoryError("event_must_be_object")
        self._validate_evidence(event, "event")
        return self._append(directory=self._events, snapshot_id=snapshot_id,
                            record=event, idempotency_key=idempotency_key, kind="event")

    def append_maturity_label(self, snapshot_id: str, label_event: dict, idempotency_key: str) -> dict:
        if not isinstance(label_event, dict): raise RepositoryError("label_must_be_object")
        self._validate_evidence(label_event, "label")
        return self._append(directory=self._labels, snapshot_id=snapshot_id,
                            record=label_event, idempotency_key=idempotency_key, kind="label")

    def list_events(self, snapshot_id: str, cursor: int = 0, limit: int | None = None) -> dict:
        return self._paginate(self._records(self._events, snapshot_id, "event"), cursor, limit)

    def list_labels(self, snapshot_id: str, cursor: int = 0, limit: int | None = None) -> dict:
        return self._paginate(self._records(self._labels, snapshot_id, "label"), cursor, limit)

    @staticmethod
    def _paginate(records: list[dict], cursor: int, limit: int | None) -> dict:
        if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
            raise ValueError("cursor_invalid")
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or limit < 0):
            raise ValueError("limit_invalid")
        page = records[cursor:] if limit is None else records[cursor:cursor + limit]
        next_cursor = cursor + len(page)
        return deepcopy({"records": page, "counts": {"total": len(records), "returned": len(page)},
                         "next_cursor": next_cursor if next_cursor < len(records) else None,
                         "collection_hash": canonical_hash(records)})
