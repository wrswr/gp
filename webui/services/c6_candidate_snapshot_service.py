"""Immutable, user-scoped snapshots of completed C6 candidate queries.

This service stores a caller-supplied query result after it has been produced.
It does not fetch market data, create forecasts, or claim that caller-declared
source/as-of metadata is independently verified.
"""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import hashlib
import heapq
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid
from typing import Any, Iterator, Mapping


SCHEMA_VERSION = "lumo-c6-candidate-query-snapshot-v2"
_MAX_MEMBERS = 10000
_MAX_SNAPSHOT_BYTES = 16 * 1024 * 1024
_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


class CandidateSnapshotError(ValueError):
    def __init__(self, code: str, status_code: int = 400) -> None:
        self.code = code
        self.status_code = status_code
        super().__init__(code)


def _canonical_json(value: Any) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise CandidateSnapshotError("payload_not_canonical_json") from exc


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _required_text(value: Any, code: str, *, max_length: int = 256) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > max_length:
        raise CandidateSnapshotError(code)
    return value.strip()


def _safe_id(value: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise CandidateSnapshotError("invalid_query_id")
    return value


class C6CandidateSnapshotService:
    """Append-only JSON snapshot store rooted below one account's data dir."""

    def __init__(self, data_root: Path) -> None:
        self.root = Path(data_root) / "c6_candidate_snapshots"
        self._thread_lock = threading.RLock()

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        lock_path = self.root / ".store.lock"
        try:
            with self._thread_lock, lock_path.open("a+b") as handle:
                if os.name == "nt":
                    import msvcrt
                    if handle.seek(0, os.SEEK_END) == 0:
                        handle.write(b"\0")
                        handle.flush()
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    if os.name == "nt":
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError as exc:
            raise CandidateSnapshotError("snapshot_storage_unavailable", 503) from exc

    @staticmethod
    def _validate_request(payload: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not isinstance(payload, Mapping):
            raise CandidateSnapshotError("request_not_object")
        query = payload.get("query")
        members = payload.get("members")
        if not isinstance(query, Mapping):
            raise CandidateSnapshotError("query_not_object")
        source = _required_text(query.get("source"), "query_source_required")
        filters = query.get("filters")
        if not isinstance(filters, Mapping):
            raise CandidateSnapshotError("query_filters_required")
        if not isinstance(members, list) or len(members) > _MAX_MEMBERS:
            raise CandidateSnapshotError("members_count_invalid")

        normalized_members: list[dict[str, Any]] = []
        seen: set[str] = set()
        included = excluded = not_evaluated = 0
        for item in members:
            if not isinstance(item, Mapping):
                raise CandidateSnapshotError("member_not_object")
            symbol = _required_text(item.get("symbol"), "member_symbol_required", max_length=32)
            if symbol in seen:
                raise CandidateSnapshotError("duplicate_member_symbol")
            seen.add(symbol)
            disposition = item.get("disposition")
            if not isinstance(disposition, str) or disposition not in {
                "included", "excluded", "not_evaluated",
            }:
                raise CandidateSnapshotError("member_disposition_invalid")
            row = dict(item)
            row["symbol"] = symbol
            if disposition in {"excluded", "not_evaluated"}:
                _required_text(item.get("reason"), "member_reason_required", max_length=512)
            if disposition == "excluded":
                excluded += 1
            elif disposition == "not_evaluated":
                not_evaluated += 1
            else:
                included += 1
            normalized_members.append(row)

        normalized_query = dict(query)
        normalized_query["source"] = source
        normalized_query["filters"] = dict(filters)
        snapshot = {
            "schema_version": SCHEMA_VERSION,
            "query": normalized_query,
            "members": normalized_members,
            "denominator": {
                "requested": len(normalized_members),
                "included": included,
                "excluded": excluded,
                "not_evaluated": not_evaluated,
            },
            # Metadata is supplied by the caller. A content hash protects the
            # saved bytes against later modification; it does not attest source truth.
            "provenance_status": "caller_declared_unverified",
        }
        encoded = _canonical_json(snapshot)
        if len(encoded) > _MAX_SNAPSHOT_BYTES:
            raise CandidateSnapshotError("snapshot_too_large")
        return snapshot, normalized_members

    def save_query(self, payload: Any) -> dict[str, Any]:
        snapshot, _ = self._validate_request(payload)
        query_id = str(uuid.uuid4())
        saved_at = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        snapshot["query_id"] = query_id
        snapshot["saved_at_utc"] = saved_at
        snapshot_hash = _sha256(_canonical_json(snapshot))
        envelope = {"snapshot": snapshot, "snapshot_sha256": snapshot_hash}
        raw = _canonical_json(envelope) + b"\n"
        if len(raw) > _MAX_SNAPSHOT_BYTES:
            raise CandidateSnapshotError("snapshot_too_large")

        with self._locked():
            path = self.root / f"{query_id}.json"
            temp_path: Path | None = None
            try:
                fd, temp_name = tempfile.mkstemp(prefix=f".{query_id}.", suffix=".tmp", dir=self.root)
                temp_path = Path(temp_name)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                if path.exists():  # UUID collision must never overwrite.
                    raise CandidateSnapshotError("query_id_collision", 503)
                os.replace(temp_path, path)
                temp_path = None
            except OSError as exc:
                raise CandidateSnapshotError("snapshot_write_failed", 503) from exc
            finally:
                if temp_path is not None:
                    temp_path.unlink(missing_ok=True)
        return {**snapshot, "snapshot_sha256": snapshot_hash}

    def _read_one(self, path: Path) -> dict[str, Any]:
        if path.is_symlink() or not path.is_file():
            raise CandidateSnapshotError("stored_snapshot_not_regular_file", 503)
        try:
            raw = path.read_bytes()
            if len(raw) > _MAX_SNAPSHOT_BYTES:
                raise CandidateSnapshotError("stored_snapshot_too_large", 503)
            envelope = json.loads(raw.decode("utf-8"))
        except CandidateSnapshotError:
            raise
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise CandidateSnapshotError("stored_snapshot_unreadable", 503) from exc
        if not isinstance(envelope, dict) or not isinstance(envelope.get("snapshot"), dict):
            raise CandidateSnapshotError("stored_snapshot_invalid", 503)
        snapshot = envelope["snapshot"]
        if _sha256(_canonical_json(snapshot)) != envelope.get("snapshot_sha256"):
            raise CandidateSnapshotError("stored_snapshot_hash_mismatch", 503)
        if path.stem != snapshot.get("query_id"):
            raise CandidateSnapshotError("stored_snapshot_id_mismatch", 503)
        return {**snapshot, "snapshot_sha256": envelope["snapshot_sha256"]}

    def get_query(self, query_id: str) -> dict[str, Any]:
        query_id = _safe_id(query_id)
        with self._locked():
            path = self.root / f"{query_id}.json"
            if not path.is_file():
                raise CandidateSnapshotError("query_not_found", 404)
            return self._read_one(path)

    def list_queries(self, *, limit: int = 50) -> dict[str, Any]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise CandidateSnapshotError("limit_invalid")
        with self._locked():
            def candidates() -> Iterator[tuple[int, str, Path]]:
                for path in self.root.glob("*.json"):
                    try:
                        modified_ns = path.lstat().st_mtime_ns
                    except OSError as exc:
                        raise CandidateSnapshotError("stored_snapshot_unreadable", 503) from exc
                    yield modified_ns, path.name, path

            # Keep only the requested newest entries instead of retaining and
            # sorting every archived path in memory. lstat also avoids following
            # a planted link before _read_one applies its no-symlink check.
            files = [entry[2] for entry in heapq.nlargest(
                limit, candidates(), key=lambda entry: (entry[0], entry[1]),
            )]
            items = []
            for path in files:
                snapshot = self._read_one(path)
                items.append({
                    "query_id": snapshot["query_id"],
                    "saved_at_utc": snapshot["saved_at_utc"],
                    "source": snapshot["query"]["source"],
                    "denominator": snapshot["denominator"],
                    "provenance_status": snapshot["provenance_status"],
                    "snapshot_sha256": snapshot["snapshot_sha256"],
                })
            return {"items": items, "returned": len(items), "limit": limit}

