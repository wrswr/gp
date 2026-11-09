"""Atomic, append-only JSONL repository for immutable daily forecasts (P3b)."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timezone
import hashlib
import heapq
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any, Iterator


NAMESPACE = "daily-forecast-v1"
_LOCAL_LOCK = threading.RLock()
_FORECAST_ID_RE = re.compile(r"^dfv1-[0-9a-f]{64}$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_HORIZONS = (1, 2, 3)


def _require_json_value(value: Any, path: str = "$") -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"strict_json_non_finite:{path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _require_json_value(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"strict_json_object_key_not_string:{path}")
            _require_json_value(item, f"{path}.{key}")
        return
    raise ValueError(f"strict_json_type_unsupported:{path}:{type(value).__name__}")


def canonical_json(value: Any) -> bytes:
    """Serialize strict JSON; unsupported values and NaN/Infinity are errors."""
    _require_json_value(value)
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def _json_loads(data: bytes | str) -> Any:
    def no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate_json_object_key:{key}")
            result[key] = value
        return result

    return json.loads(
        data, parse_constant=_reject_constant, object_pairs_hook=no_duplicate_keys,
    )


def _without(record: dict[str, Any], key: str) -> dict[str, Any]:
    return {name: value for name, value in record.items() if name != key}


def _safe_date(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field}_invalid")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field}_invalid") from exc
    if parsed.isoformat() != value:
        raise ValueError(f"{field}_invalid")
    return value


def _aware_iso(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field}_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field}_invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field}_timezone_required")
    return parsed.isoformat()


def _evidence_value(source: dict[str, Any], event: dict[str, Any],
                    source_field: str, event_field: str, reason: str) -> Any:
    source_value = source.get(source_field)
    event_value = event.get(event_field)
    if source_value not in (None, "") and event_value not in (None, ""):
        if source_value != event_value:
            raise ValueError(reason)
    return source_value if source_value not in (None, "") else event_value


def _extended_io_path(path: str | Path) -> str:
    """Return an absolute Win32 extended-length path for filesystem calls."""
    raw = os.fspath(path)
    if os.name != "nt" or raw.startswith("\\\\?\\"):
        return raw
    absolute = os.path.abspath(raw)
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def _logical_path(path: str | Path) -> Path:
    """Strip only the Win32 I/O prefix; retain normal path semantics for checks."""
    raw = os.fspath(path)
    if raw.startswith("\\\\?\\UNC\\"):
        raw = "\\\\" + raw[8:]
    elif raw.startswith("\\\\?\\"):
        raw = raw[4:]
    return Path(raw)


def _resolved_path(path: str | Path) -> Path:
    return _logical_path(os.path.realpath(_extended_io_path(path)))


def _path_exists(path: str | Path) -> bool:
    return os.path.exists(_extended_io_path(path))


def _path_is_symlink(path: str | Path) -> bool:
    return os.path.islink(_extended_io_path(path))


def _path_is_dir(path: str | Path) -> bool:
    return os.path.isdir(_extended_io_path(path))


def _path_is_file(path: str | Path) -> bool:
    return os.path.isfile(_extended_io_path(path))


def _make_dirs(path: str | Path, *, exist_ok: bool = True) -> None:
    os.makedirs(_extended_io_path(path), exist_ok=exist_ok)


def _open_file(path: str | Path, mode: str):
    return open(_extended_io_path(path), mode)


def _read_bytes(path: str | Path) -> bytes:
    with _open_file(path, "rb") as stream:
        return stream.read()


def _mkdtemp(*, prefix: str, directory: str | Path) -> Path:
    created = tempfile.mkdtemp(prefix=prefix, dir=_extended_io_path(directory))
    return _logical_path(created)


def _replace_path(source: str | Path, destination: str | Path) -> None:
    os.replace(_extended_io_path(source), _extended_io_path(destination))


def _within(path: Path, parent: Path) -> bool:
    try:
        _resolved_path(path).relative_to(_resolved_path(parent))
        return True
    except (ValueError, OSError, RuntimeError):
        return False


def _fsync_directory(path: Path) -> None:
    """Best-effort directory fsync where the platform exposes directory fds."""
    if os.name == "nt":
        return
    descriptor = None
    try:
        descriptor = os.open(_extended_io_path(path), os.O_RDONLY)
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        if descriptor is not None:
            os.close(descriptor)


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """One process/thread lock for all namespace mutations and reads."""
    _make_dirs(path.parent)
    if _path_is_symlink(path):
        raise ValueError("repository_lock_path_must_not_be_symlink")
    with _LOCAL_LOCK, _open_file(path, "a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
            os.fsync(handle.fileno())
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


class DailyForecastRepository:
    """Persist P3a snapshots unchanged and append verifiable events/labels.

    Callers must pass an explicit root. All operations remain under that root;
    this class never chooses a production data location.
    """

    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser()

    def _root_path(self) -> Path:
        try:
            return _resolved_path(self.root)
        except (OSError, RuntimeError) as exc:
            raise ValueError("repository_root_invalid") from exc

    def _namespace_path(self, *, create: bool = False) -> Path:
        root = self._root_path()
        namespace = root / NAMESPACE
        if not _within(namespace, root):
            raise ValueError("repository_namespace_escapes_root")
        if create:
            if _path_is_symlink(namespace):
                raise ValueError("repository_namespace_must_not_be_symlink")
            _make_dirs(namespace)
        if _path_exists(namespace) and _path_is_symlink(namespace):
            raise ValueError("repository_namespace_must_not_be_symlink")
        resolved = _resolved_path(namespace)
        if not _within(resolved, root):
            raise ValueError("repository_namespace_escapes_root")
        return resolved

    def _lock_path(self, *, create: bool = False) -> Path:
        namespace = self._namespace_path(create=create)
        return namespace / ".repository.lock"

    @staticmethod
    def _storage_key(forecast_id: str) -> str:
        value = str(forecast_id or "").strip()
        if not _FORECAST_ID_RE.fullmatch(value):
            raise ValueError("invalid forecast_id")
        return f".f-{value[5:37]}"

    def forecast_dir(self, forecast_id: str) -> Path:
        value = str(forecast_id or "").strip()
        if not _FORECAST_ID_RE.fullmatch(value):
            raise ValueError("invalid forecast_id")
        namespace = self._namespace_path()
        # Keep the external full ID in every record, but use a stable short
        # physical key so deeply nested Windows temp roots stay below path limits.
        candidate = namespace / self._storage_key(value)
        if _path_is_symlink(candidate):
            raise ValueError("forecast_path_must_not_be_symlink")
        resolved = _resolved_path(candidate)
        if not _within(resolved, namespace):
            raise ValueError("forecast_path_escapes_namespace")
        return resolved

    @staticmethod
    def _line(record: dict[str, Any]) -> bytes:
        return canonical_json(record) + b"\n"

    @staticmethod
    def _validate_snapshot(
        snapshot: Any, *, require_model_input_snapshot: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(snapshot, dict):
            raise ValueError("snapshot_must_be_mapping")
        frozen = _json_loads(canonical_json(snapshot))
        if frozen.get("schema_version") != NAMESPACE:
            raise ValueError("unsupported_daily_forecast_schema")
        forecast_id = frozen.get("forecast_id")
        identity_hash = frozen.get("identity_hash")
        if not isinstance(forecast_id, str) or not _FORECAST_ID_RE.fullmatch(forecast_id):
            raise ValueError("invalid_forecast_id")
        if not isinstance(identity_hash, str) or not _HASH_RE.fullmatch(identity_hash):
            raise ValueError("invalid_identity_hash")
        if forecast_id != f"dfv1-{identity_hash}":
            raise ValueError("forecast_id_identity_hash_mismatch")
        if not isinstance(frozen.get("request_id"), str) or not frozen["request_id"].strip():
            raise ValueError("request_id_required")
        if frozen.get("target_definition_version") != "close-session-return-v1":
            raise ValueError("target_definition_version_unsupported")
        horizons = frozen.get("horizon_results")
        if (
            not isinstance(horizons, list)
            or any(not isinstance(item, dict) for item in horizons)
            or any(
                isinstance(item.get("horizon_sessions"), bool)
                or not isinstance(item.get("horizon_sessions"), int)
                for item in horizons if isinstance(item, dict)
            )
            or [item.get("horizon_sessions") for item in horizons] != list(_HORIZONS)
        ):
            raise ValueError("snapshot_requires_horizons_1_2_3")
        content_hash = frozen.get("content_hash")
        if not isinstance(content_hash, str) or not _HASH_RE.fullmatch(content_hash):
            raise ValueError("snapshot_content_hash_invalid")
        if sha256_json(_without(frozen, "content_hash")) != content_hash:
            raise ValueError("snapshot_content_hash_mismatch")
        model_input = frozen.get("model_input_snapshot")
        if model_input is None:
            existing_input_ref = frozen.get("input_ref")
            if (isinstance(existing_input_ref, dict)
                    and existing_input_ref.get("model_input_snapshot_sha256") is not None):
                raise ValueError("model_input_snapshot_missing")
            if require_model_input_snapshot and frozen.get("data_status") == "available":
                raise ValueError("prospective_model_input_snapshot_required")
        else:
            if not isinstance(model_input, dict):
                raise ValueError("model_input_snapshot_invalid")
            if model_input.get("schema_version") != "daily-forecast-model-input-v1":
                raise ValueError("model_input_snapshot_schema_unsupported")
            records = model_input.get("records")
            if not isinstance(records, list) or not records:
                raise ValueError("model_input_snapshot_records_missing")
            snapshot_hash = model_input.get("sha256")
            input_ref = frozen.get("input_ref")
            if not isinstance(snapshot_hash, str) or not _HASH_RE.fullmatch(snapshot_hash):
                raise ValueError("model_input_snapshot_hash_invalid")
            payload = {"schema_version": model_input["schema_version"], "records": records}
            if sha256_json(payload) != snapshot_hash:
                raise ValueError("model_input_snapshot_hash_mismatch")
            if (not isinstance(input_ref, dict)
                    or input_ref.get("model_input_snapshot_sha256") != snapshot_hash):
                raise ValueError("model_input_snapshot_identity_mismatch")
        return frozen

    @staticmethod
    def _comparison_payload(snapshot: dict[str, Any]) -> dict[str, Any]:
        # generated_at may vary across an idempotent retry; no other field may.
        return {
            key: value for key, value in snapshot.items()
            if key not in {"generated_at", "content_hash"}
        }

    @staticmethod
    def _write_fsync(path: Path, content: bytes) -> None:
        with _open_file(path, "xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

    @staticmethod
    def _commit_marker(forecast_id: str, identity_hash: str,
                       snapshot_hash: str) -> dict[str, Any]:
        marker = {
            "commit_version": 1,
            "forecast_id": forecast_id,
            "identity_hash": identity_hash,
            "snapshot_sha256": snapshot_hash,
        }
        marker["commit_sha256"] = sha256_json(marker)
        return marker

    def create_forecast(
        self, snapshot: dict[str, Any], *, require_model_input_snapshot: bool = False,
    ) -> dict[str, Any]:
        frozen = self._validate_snapshot(
            snapshot, require_model_input_snapshot=require_model_input_snapshot,
        )
        forecast_id = frozen["forecast_id"]
        namespace = self._namespace_path(create=True)
        folder = self.forecast_dir(forecast_id)
        lock = self._lock_path(create=True)
        with _file_lock(lock):
            if _path_exists(folder):
                previous = self._load_committed(forecast_id)
                if previous["identity_hash"] != frozen["identity_hash"]:
                    raise ValueError("forecast_id_exists_with_different_identity")
                if self._comparison_payload(previous) != self._comparison_payload(frozen):
                    raise ValueError("forecast_id_exists_with_different_snapshot_content")
                return previous

            staging = _mkdtemp(prefix=".stg-", directory=namespace)
            # A staging directory is intentionally never treated as committed.
            snapshot_bytes = self._line(frozen)
            snapshot_hash = sha256_json(frozen)
            events = [
                {
                    "event_id": "forecast-created",
                    "forecast_id": forecast_id,
                    "event_type": "forecast_created",
                    "recorded_at": frozen.get("generated_at"),
                    "snapshot_sha256": snapshot_hash,
                }
            ]
            for item in frozen["horizon_results"]:
                events.append({
                    "event_id": f"label-pending-h{item['horizon_sessions']}",
                    "forecast_id": forecast_id,
                    "event_type": "label_pending",
                    "target_horizon": item["horizon_sessions"],
                    "target_date": item.get("target_date"),
                    "recorded_at": frozen.get("generated_at"),
                    "reason_codes": ["awaiting_target_maturity"],
                })
            event_lines = []
            for event in events:
                event["event_sha256"] = sha256_json(event)
                event_lines.append(self._line(event))
            marker = self._commit_marker(forecast_id, frozen["identity_hash"], snapshot_hash)
            self._write_fsync(staging / "snapshot.jsonl", snapshot_bytes)
            self._write_fsync(staging / "events.jsonl", b"".join(event_lines))
            self._write_fsync(staging / "labels.jsonl", b"")
            self._write_fsync(staging / "COMMIT.json", canonical_json(marker))
            _fsync_directory(staging)
            if _path_exists(folder) or _path_is_symlink(folder):
                raise ValueError("forecast_path_appeared_during_commit")
            _replace_path(staging, folder)
            _fsync_directory(namespace)
            return frozen

    def _require_local_file(self, folder: Path, filename: str) -> Path:
        path = folder / filename
        if _path_is_symlink(path):
            raise ValueError(f"{filename}_must_not_be_symlink")
        resolved = _resolved_path(path)
        if not _within(resolved, folder):
            raise ValueError(f"{filename}_escapes_forecast_folder")
        return resolved

    @staticmethod
    def _read_jsonl(path: Path, *, allow_empty: bool) -> list[dict[str, Any]]:
        if not _path_is_file(path):
            if allow_empty:
                return []
            raise ValueError(f"missing_stream:{path.name}")
        raw = _read_bytes(path)
        if not raw:
            if allow_empty:
                return []
            raise ValueError(f"empty_stream:{path.name}")
        if not raw.endswith(b"\n"):
            raise ValueError(f"unterminated_jsonl_record:{path.name}")
        records: list[dict[str, Any]] = []
        for line in raw.splitlines():
            if not line:
                raise ValueError(f"empty_jsonl_record:{path.name}")
            value = _json_loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"jsonl_record_not_object:{path.name}")
            records.append(value)
        return records

    @staticmethod
    def _verify_hashed_rows(rows: list[dict[str, Any]], hash_field: str,
                            id_field: str) -> list[dict[str, Any]]:
        seen: set[str] = set()
        for row in rows:
            record_id = row.get(id_field)
            digest = row.get(hash_field)
            if not isinstance(record_id, str) or not record_id:
                raise ValueError(f"{id_field}_missing")
            if record_id in seen:
                raise ValueError(f"duplicate_{id_field}")
            seen.add(record_id)
            if not isinstance(digest, str) or not _HASH_RE.fullmatch(digest):
                raise ValueError(f"{hash_field}_invalid")
            if sha256_json(_without(row, hash_field)) != digest:
                raise ValueError(f"{hash_field}_mismatch")
        return rows

    def _read_stream_unlocked(self, forecast_id: str, filename: str) -> list[dict[str, Any]]:
        if filename not in {"events.jsonl", "labels.jsonl"}:
            raise ValueError("unsupported_daily_forecast_stream")
        folder = self.forecast_dir(forecast_id)
        if not _path_is_dir(folder):
            raise FileNotFoundError("unknown_daily_forecast")
        path = self._require_local_file(folder, filename)
        rows = self._read_jsonl(path, allow_empty=(filename == "labels.jsonl"))
        if any(row.get("forecast_id") != forecast_id for row in rows):
            raise ValueError(f"foreign_forecast_record:{filename}")
        if filename == "events.jsonl":
            self._verify_hashed_rows(rows, "event_sha256", "event_id")
        else:
            self._verify_hashed_rows(rows, "label_sha256", "label_event_id")
        return rows

    def _load_committed(self, forecast_id: str) -> dict[str, Any]:
        folder = self.forecast_dir(forecast_id)
        if not _path_is_dir(folder):
            raise FileNotFoundError("unknown_daily_forecast")
        marker_path = self._require_local_file(folder, "COMMIT.json")
        if not _path_is_file(marker_path):
            raise ValueError("daily_forecast_not_committed")
        marker = _json_loads(_read_bytes(marker_path))
        if not isinstance(marker, dict):
            raise ValueError("daily_forecast_commit_marker_invalid")
        marker_hash = marker.get("commit_sha256")
        if not isinstance(marker_hash, str) or not _HASH_RE.fullmatch(marker_hash):
            raise ValueError("daily_forecast_commit_hash_invalid")
        if sha256_json(_without(marker, "commit_sha256")) != marker_hash:
            raise ValueError("daily_forecast_commit_hash_mismatch")
        if marker.get("forecast_id") != forecast_id:
            raise ValueError("storage_key_collision")

        snapshot_path = self._require_local_file(folder, "snapshot.jsonl")
        rows = self._read_jsonl(snapshot_path, allow_empty=False)
        if len(rows) != 1:
            raise ValueError("daily_forecast_snapshot_stream_corrupt")
        snapshot = self._validate_snapshot(rows[0])
        if snapshot.get("forecast_id") != forecast_id:
            raise ValueError("daily_forecast_snapshot_id_mismatch")
        if snapshot.get("identity_hash") != marker.get("identity_hash"):
            raise ValueError("daily_forecast_commit_identity_mismatch")
        if sha256_json(snapshot) != marker.get("snapshot_sha256"):
            raise ValueError("daily_forecast_committed_snapshot_hash_mismatch")
        self._read_stream_unlocked(forecast_id, "events.jsonl")
        labels = self._read_stream_unlocked(forecast_id, "labels.jsonl")
        self._effective_labels(snapshot, labels)
        return snapshot

    def get_forecast(self, forecast_id: str) -> dict[str, Any]:
        folder = self.forecast_dir(forecast_id)
        if not _path_exists(folder):
            raise FileNotFoundError("unknown_daily_forecast")
        with _file_lock(self._lock_path()):
            return self._load_committed(forecast_id)

    def list_forecasts(self, *, limit: int = 1000) -> list[dict[str, Any]]:
        """Return newest entries; use the scoped method for evaluation."""
        return self.list_forecasts_with_scope(limit=limit)["entries"]

    def list_forecasts_with_scope(self, *, limit: int = 1000) -> dict[str, Any]:
        """Read committed snapshots and their latest labels without creating files.

        This is intended for the authenticated C6 history view. It deliberately
        avoids ``_file_lock`` because that helper creates a lock file when one
        is absent; a GET-only archive view must not mutate an account store.
        Atomic snapshot commits and hash-checked append-only streams make a
        concurrent partial label append fail closed instead of appearing as a
        successful partial history.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 10000:
            raise ValueError("daily_forecast_list_limit_invalid")
        namespace = self._namespace_path()
        if not _path_exists(namespace):
            return {"entries": [], "total_validated_forecasts": 0}
        if _path_is_symlink(namespace) or not _path_is_dir(namespace):
            raise ValueError("repository_namespace_invalid")

        # Keep only the requested newest entries in memory. Account archives
        # are append-only and can grow for years; retaining every parsed
        # snapshot/label before slicing to ``limit`` makes a read-only history
        # request's peak memory scale with the entire archive.
        newest: list[tuple[tuple[datetime, str], dict[str, Any]]] = []
        total_validated_forecasts = 0
        for folder in namespace.iterdir():
            name = folder.name
            if name.startswith(".stg-"):
                # An interrupted staging directory is not a committed forecast.
                continue
            if not name.startswith(".f-"):
                continue
            if not re.fullmatch(r"\.f-[0-9a-f]{32}", name):
                raise ValueError("daily_forecast_archive_entry_invalid")
            if _path_is_symlink(folder) or not _path_is_dir(folder):
                raise ValueError("daily_forecast_archive_entry_invalid")
            resolved_folder = _resolved_path(folder)
            if not _within(resolved_folder, namespace):
                raise ValueError("repository_namespace_escapes_root")
            snapshot_path = self._require_local_file(resolved_folder, "snapshot.jsonl")
            rows = self._read_jsonl(snapshot_path, allow_empty=False)
            if len(rows) != 1:
                raise ValueError("daily_forecast_archive_snapshot_count_invalid")
            forecast_id = rows[0].get("forecast_id")
            if (not isinstance(forecast_id, str)
                    or self._storage_key(forecast_id) != name):
                raise ValueError("daily_forecast_archive_identity_mismatch")
            snapshot = self._load_committed(forecast_id)
            labels = self._read_stream_unlocked(forecast_id, "labels.jsonl")
            current = self._effective_labels(snapshot, labels)
            latest = []
            for horizon in _HORIZONS:
                if horizon in current:
                    latest.append(current[horizon])
                else:
                    horizon_row = next(
                        row for row in snapshot["horizon_results"]
                        if row["horizon_sessions"] == horizon
                    )
                    latest.append({
                        "forecast_id": forecast_id,
                        "horizon_sessions": horizon,
                        "target_date": horizon_row.get("target_date"),
                        "label_state": "pending",
                        "version": 0,
                        "reason_codes": ["awaiting_target_maturity"],
                    })
            entry = {"snapshot": snapshot, "latest_labels": latest}
            total_validated_forecasts += 1
            generated_at = datetime.fromisoformat(
                _aware_iso(snapshot.get("generated_at"), "generated_at").replace("Z", "+00:00")
            ).astimezone(timezone.utc)
            order_key = (generated_at, str(snapshot.get("forecast_id") or ""))
            candidate = (order_key, entry)
            if len(newest) < limit:
                heapq.heappush(newest, candidate)
            elif order_key > newest[0][0]:
                heapq.heapreplace(newest, candidate)

        return {
            "entries": [entry for _, entry in sorted(newest, key=lambda item: item[0], reverse=True)],
            "total_validated_forecasts": total_validated_forecasts,
        }

    def _append_stream_unlocked(self, forecast_id: str, filename: str,
                                record: dict[str, Any]) -> None:
        folder = self.forecast_dir(forecast_id)
        path = self._require_local_file(folder, filename)
        with _open_file(path, "ab") as stream:
            stream.write(self._line(record))
            stream.flush()
            os.fsync(stream.fileno())
        _fsync_directory(folder)

    def append_status(self, forecast_id: str, event: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(event, dict):
            raise ValueError("status_event_must_be_mapping")
        normalized = _json_loads(canonical_json(event))
        event_type = normalized.get("event_type")
        event_id = normalized.get("event_id")
        if not isinstance(event_type, str) or not event_type.strip():
            raise ValueError("status_event_type_required")
        if not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,120}", event_id):
            raise ValueError("status_event_id_invalid")
        with _file_lock(self._lock_path()):
            self._load_committed(forecast_id)
            record = {**normalized, "event_id": event_id, "forecast_id": forecast_id}
            record.pop("event_sha256", None)
            record["event_sha256"] = sha256_json(record)
            previous = self._read_stream_unlocked(forecast_id, "events.jsonl")
            for row in previous:
                if row["event_id"] == event_id:
                    if row["event_sha256"] == record["event_sha256"]:
                        return {
                            "status": "duplicate_identical",
                            "event_id": event_id,
                            "event_sha256": record["event_sha256"],
                        }
                    raise ValueError("event_id_exists_with_different_contents")
            self._append_stream_unlocked(forecast_id, "events.jsonl", record)
        return {"status": "appended", "event_id": event_id,
                "event_sha256": record["event_sha256"]}

    @staticmethod
    def _positive_finite(value: Any, field: str) -> float:
        if isinstance(value, bool) or value is None:
            raise ValueError(f"{field}_invalid")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{field}_invalid") from exc
        if not math.isfinite(number) or number <= 0:
            raise ValueError(f"{field}_must_be_positive_finite")
        return number

    @staticmethod
    def _current_label_by_horizon(snapshot: dict[str, Any],
                                  rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        current: dict[int, dict[str, Any]] = {}
        superseded: set[str] = set()
        for row in rows:
            horizon = row.get("horizon_sessions")
            if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon not in _HORIZONS:
                raise ValueError("label_horizon_invalid_in_stream")
            event_id = row.get("label_event_id")
            supersedes = row.get("supersedes")
            expected_version = 1
            if supersedes is not None:
                prior = current.get(horizon)
                if prior is None or prior.get("label_event_id") != supersedes:
                    raise ValueError("label_supersedes_not_current_in_stream")
                if supersedes in superseded:
                    raise ValueError("label_supersedes_already_superseded")
                expected_version = prior["version"] + 1
                superseded.add(supersedes)
            elif horizon in current:
                raise ValueError("label_stream_revision_missing_supersedes")
            version = row.get("version")
            if isinstance(version, bool) or not isinstance(version, int) or version != expected_version:
                raise ValueError("label_version_sequence_invalid")
            current[horizon] = row
        return current

    def _effective_labels(self, snapshot: dict[str, Any],
                          rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
        return self._current_label_by_horizon(snapshot, rows)

    def _validate_mature_label(self, snapshot: dict[str, Any], horizon: int,
                               event: dict[str, Any]) -> tuple[str, float, float, dict[str, Any]]:
        horizon_row = next(
            (row for row in snapshot["horizon_results"]
             if row["horizon_sessions"] == horizon), None,
        )
        if horizon_row is None:
            raise ValueError("forecast_horizon_missing")
        expected_date = horizon_row.get("target_date")
        if not isinstance(expected_date, str):
            raise ValueError("mature_label_target_date_unconfirmed")
        target_date = _safe_date(expected_date, "forecast_target_date")
        supplied_date = event.get("target_date", event.get("target_at", target_date))
        if _safe_date(supplied_date, "label_target_date") != target_date:
            raise ValueError("label_target_date_mismatch")

        source = event.get("source")
        if not isinstance(source, dict):
            raise ValueError("mature_label_source_evidence_required")
        # Validate source object as strict JSON before retaining it.
        source = _json_loads(canonical_json(source))
        source_name = source.get("source")
        provider_name = source.get("provider")
        if source_name not in (None, "") and provider_name not in (None, ""):
            if source_name != provider_name:
                raise ValueError("label_source_name_conflict")
        source_name = source_name or provider_name or event.get("source_name")
        source_version = _evidence_value(
            source, event, "version", "source_version", "label_source_version_conflict",
        )
        observed_at = _evidence_value(
            source, event, "observed_at", "observed_at", "label_source_observed_at_conflict",
        )
        if not isinstance(source_name, str) or not source_name.strip():
            raise ValueError("mature_label_source_name_required")
        if not isinstance(source_version, str) or not source_version.strip():
            raise ValueError("mature_label_source_version_required")
        normalized_observed_at = _aware_iso(observed_at, "label_source_observed_at")
        complete = _evidence_value(
            source, event, "complete", "complete", "label_source_completion_conflict",
        )
        if complete is not True:
            raise ValueError("mature_label_source_not_explicitly_complete")

        source_through = source.get("source_complete_through_date")
        event_through = event.get("source_complete_through_date", event.get("source_complete_through"))
        if source_through not in (None, "") and event_through not in (None, ""):
            if _safe_date(source_through, "source_complete_through_date") != _safe_date(
                event_through, "source_complete_through_date",
            ):
                raise ValueError("label_source_completion_date_conflict")
        source_through = source_through if source_through not in (None, "") else event_through
        source_through = _safe_date(source_through, "source_complete_through_date")
        if source_through < target_date:
            raise ValueError("source_not_complete_through_target")

        expected_code = snapshot.get("code")
        expected_exchange = snapshot.get("exchange")
        exchange_aliases = {
            "SH": "SH", "SSE": "SH", "XSHG": "SH", "SHANGHAI": "SH",
            "SZ": "SZ", "SZSE": "SZ", "XSHE": "SZ", "SHENZHEN": "SZ",
        }
        if (not isinstance(expected_code, str)
                or expected_code != expected_code.strip()
                or not re.fullmatch(r"\d{6}", expected_code)):
            raise ValueError("mature_label_forecast_security_code_invalid")
        if not isinstance(expected_exchange, str) or not expected_exchange.strip():
            raise ValueError("mature_label_forecast_exchange_missing")
        normalized_exchange = exchange_aliases.get(expected_exchange.strip().upper())
        if normalized_exchange is None:
            raise ValueError("mature_label_forecast_exchange_invalid")
        expected_adjustment = (snapshot.get("input_ref") or {}).get("price_adjustment")
        evidence_code = _evidence_value(
            source, event, "code", "code", "label_security_code_conflict",
        )
        evidence_exchange = _evidence_value(
            source, event, "exchange", "exchange", "label_exchange_conflict",
        )
        evidence_adjustment = _evidence_value(
            source, event, "price_adjustment", "price_adjustment",
            "label_price_adjustment_conflict",
        )
        if evidence_code != expected_code:
            raise ValueError("label_security_code_mismatch")
        if evidence_exchange not in (None, ""):
            supplied_exchange = (
                exchange_aliases.get(evidence_exchange.strip().upper())
                if isinstance(evidence_exchange, str) else None
            )
            if supplied_exchange is None or supplied_exchange != normalized_exchange:
                raise ValueError("label_exchange_mismatch")
        if not expected_adjustment or evidence_adjustment != expected_adjustment:
            raise ValueError("label_price_adjustment_mismatch")

        actual_close = self._positive_finite(event.get("actual_close"), "actual_close")
        anchor = snapshot.get("anchor")
        if not isinstance(anchor, dict):
            raise ValueError("forecast_anchor_missing")
        anchor_price = self._positive_finite(anchor.get("price"), "forecast_anchor_price")
        actual_return = actual_close / anchor_price - 1.0
        if not math.isfinite(actual_return):
            raise ValueError("actual_return_nonfinite")
        if "actual_return" in event:
            declared_return = event["actual_return"]
            if isinstance(declared_return, bool):
                raise ValueError("declared_actual_return_invalid")
            try:
                declared_return = float(declared_return)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("declared_actual_return_invalid") from exc
            if not math.isfinite(declared_return) or not math.isclose(
                declared_return, actual_return, rel_tol=1e-12, abs_tol=1e-12,
            ):
                raise ValueError("declared_actual_return_mismatch")
        normalized_source = {
            **source,
            "source": source_name.strip(),
            "version": source_version.strip(),
            "observed_at": normalized_observed_at,
            "complete": True,
            "source_complete_through_date": source_through,
            "code": expected_code,
            "exchange": normalized_exchange,
            "exchange_match_basis": (
                "source_evidence" if evidence_exchange not in (None, "")
                else "forecast_snapshot_context_inherited"
            ),
            "price_adjustment": expected_adjustment,
        }
        return target_date, actual_close, actual_return, normalized_source

    def append_label(self, forecast_id: str, label_event: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(label_event, dict):
            raise ValueError("label_event_must_be_mapping")
        incoming = _json_loads(canonical_json(label_event))
        event_id = incoming.get("label_event_id") or incoming.get("event_id")
        if not isinstance(event_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", event_id):
            raise ValueError("label_event_id_invalid")
        horizon = incoming.get("horizon_sessions", incoming.get("target_horizon"))
        if isinstance(horizon, bool) or not isinstance(horizon, int) or horizon not in _HORIZONS:
            raise ValueError("label_horizon_must_be_1_2_or_3")
        state = incoming.get("label_state")
        if not isinstance(state, str) or state.strip().lower() not in {
            "pending", "mature", "unavailable", "missing", "ambiguous",
        }:
            raise ValueError("label_state_unsupported")
        state = state.strip().lower()
        reasons = incoming.get("reason_codes")
        if state == "pending" and reasons is None:
            # A pending label is a meaningful state, so retain why it is pending
            # even when the caller has no more specific maturity detail yet.
            reasons = ["awaiting_target_maturity"]
            incoming["reason_codes"] = reasons
        if state in {"pending", "unavailable", "missing", "ambiguous"}:
            if (not isinstance(reasons, list) or not reasons
                    or any(not isinstance(item, str) or not item.strip() for item in reasons)):
                raise ValueError("non_mature_label_requires_reason_codes")

        with _file_lock(self._lock_path()):
            snapshot = self._load_committed(forecast_id)
            previous = self._read_stream_unlocked(forecast_id, "labels.jsonl")
            current = self._effective_labels(snapshot, previous)
            horizon_row = next(row for row in snapshot["horizon_results"]
                               if row["horizon_sessions"] == horizon)
            target_date = horizon_row.get("target_date")
            supplied_date = incoming.get("target_date", incoming.get("target_at", target_date))
            if target_date is not None and supplied_date != target_date:
                raise ValueError("label_target_date_conflicts_with_forecast")
            if supplied_date is not None:
                supplied_date = _safe_date(supplied_date, "label_target_date")

            normalized_source = None
            actual_close = None
            actual_return = None
            if state == "mature":
                supplied_date, actual_close, actual_return, normalized_source = (
                    self._validate_mature_label(snapshot, horizon, incoming)
                )
            prior_by_id = {row["label_event_id"]: row for row in previous}
            existing = prior_by_id.get(event_id)
            supersedes = incoming.get(
                "supersedes",
                existing.get("supersedes") if existing is not None else None,
            )
            prior_same = current.get(horizon)
            expected_version = existing["version"] if existing is not None else 1
            if existing is None:
                if supersedes is not None:
                    if not isinstance(supersedes, str) or supersedes not in prior_by_id:
                        raise ValueError("superseded_label_event_not_found")
                    if prior_same is None or prior_same["label_event_id"] != supersedes:
                        raise ValueError("superseded_label_event_not_current")
                    expected_version = prior_same["version"] + 1
                elif prior_same is not None:
                    raise ValueError("label_revision_requires_supersedes")
            version = incoming.get(
                "version", existing["version"] if existing is not None else expected_version,
            )
            if isinstance(version, bool) or not isinstance(version, int) or version != expected_version:
                raise ValueError("label_version_must_increment")

            record = {
                **incoming,
                "forecast_id": forecast_id,
                "label_event_id": event_id,
                "horizon_sessions": horizon,
                "target_date": supplied_date,
                "label_state": state,
                "version": version,
                "supersedes": supersedes,
            }
            record.pop("event_id", None)
            if state == "mature":
                record["actual_close"] = actual_close
                record["actual_return"] = actual_return
                record["source"] = normalized_source
            record.pop("label_sha256", None)
            record["label_sha256"] = sha256_json(record)

            for old in previous:
                if old["label_event_id"] == event_id:
                    if old["label_sha256"] == record["label_sha256"]:
                        return {"status": "duplicate_identical",
                                "label_event_id": event_id,
                                "label_sha256": record["label_sha256"]}
                    raise ValueError("label_event_id_exists_with_different_contents")

            self._append_stream_unlocked(forecast_id, "labels.jsonl", record)
        return {"status": "appended", "label_event_id": event_id,
                "label_sha256": record["label_sha256"], "version": version}

    def list_events(self, forecast_id: str) -> list[dict[str, Any]]:
        with _file_lock(self._lock_path()):
            self._load_committed(forecast_id)
            return self._read_stream_unlocked(forecast_id, "events.jsonl")

    def list_labels(self, forecast_id: str) -> list[dict[str, Any]]:
        with _file_lock(self._lock_path()):
            snapshot = self._load_committed(forecast_id)
            rows = self._read_stream_unlocked(forecast_id, "labels.jsonl")
            self._effective_labels(snapshot, rows)
            return rows

    def latest_labels(self, forecast_id: str) -> list[dict[str, Any]]:
        with _file_lock(self._lock_path()):
            snapshot = self._load_committed(forecast_id)
            rows = self._read_stream_unlocked(forecast_id, "labels.jsonl")
            current = self._effective_labels(snapshot, rows)
            result = []
            for horizon in _HORIZONS:
                if horizon in current:
                    result.append(current[horizon])
                else:
                    horizon_row = next(row for row in snapshot["horizon_results"]
                                       if row["horizon_sessions"] == horizon)
                    result.append({
                        "forecast_id": forecast_id,
                        "horizon_sessions": horizon,
                        "target_date": horizon_row.get("target_date"),
                        "label_state": "pending",
                        "version": 0,
                        "reason_codes": ["awaiting_target_maturity"],
                    })
            return result

    # Compatibility aliases for the pre-existing candidate API.
    def create_snapshot(
        self, snapshot: dict[str, Any], *, require_model_input_snapshot: bool = False,
    ) -> dict[str, Any]:
        return self.create_forecast(
            snapshot, require_model_input_snapshot=require_model_input_snapshot,
        )

    def get_snapshot(self, forecast_id: str) -> dict[str, Any]:
        return self.get_forecast(forecast_id)

    def append_status_event(self, forecast_id: str, event: dict[str, Any]) -> dict[str, Any]:
        return self.append_status(forecast_id, event)

    def append_label_event(self, forecast_id: str, label_event: dict[str, Any]) -> dict[str, Any]:
        return self.append_label(forecast_id, label_event)

    def read_status_events(self, forecast_id: str) -> list[dict[str, Any]]:
        return self.list_events(forecast_id)

    def read_label_events(self, forecast_id: str) -> list[dict[str, Any]]:
        return self.list_labels(forecast_id)
