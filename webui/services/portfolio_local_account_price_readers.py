"""Read local paper-account and approved observation metadata without writes.

This adapter is intentionally conservative. It accepts a tenant identity and
root already authenticated by its caller, opens only the tenant SQLite file in
read-only mode, and never creates missing directories/tables/accounts. The
current paper schema has no point-in-time available/locked quantities or
timezone-aware valuation timestamp, so C1 must keep account valuation
incomplete. Daily OHLCV observation metadata is provenance only; it is never
converted into the current quote required by C1.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import stat
from typing import Any, Iterator


TENANT_ID_RE = re.compile(r"^[0-9a-f]{32}$")
CODE_RE = re.compile(r"^[0-9]{6}$")
RIGHTS_REGISTRY_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "source_rights_registry.json"
)
RIGHTS_PURPOSE = "current_review"
RIGHTS_DATASET = "ohlcv"
RIGHTS_FREQUENCY = "1d"
RIGHTS_OPERATIONS = ("cache_read", "portfolio_valuation")
SQLITE_BATCH_SIZE = 300
DATABASE_RELATIVE_PATH = "data/lumo_data.sqlite"

PAPER_ACCOUNT_COLUMNS = frozenset(
    {"id", "initial_cash", "cash", "created_at", "updated_at"}
)
PAPER_POSITION_COLUMNS = frozenset(
    {"ts_code", "name", "qty", "avg_cost", "opened_at", "updated_at"}
)
OBSERVATION_BATCH_COLUMNS = frozenset(
    {
        "batch_id", "dataset", "code", "frequency", "source",
        "adjustment_contract_id", "adjustment_contract_status", "received_at",
        "observed_start", "observed_end", "row_count", "payload_sha256",
        "fetch_status", "persist_status", "recorded_at",
        "provider_contract_version", "provider_complete_through",
        "provider_published_at",
    }
)


class ReaderBlocked(RuntimeError):
    """Stable reason for a fail-closed local read."""

    def __init__(self, reason_code: str):
        self.reason_code = reason_code
        super().__init__(reason_code)


def _canonical_as_of(value: Any) -> tuple[str, datetime]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("as_of_must_be_timezone_aware_iso8601")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("as_of_must_be_timezone_aware_iso8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("as_of_must_be_timezone_aware_iso8601")
    utc = parsed.astimezone(timezone.utc)
    return utc.isoformat(timespec="microseconds").replace("+00:00", "Z"), utc


def _aware_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _canonical_digest(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _assert_existing_plain_path(path: Path, *, expected_kind: str) -> None:
    """Reject absent, linked, or reparse-point path components without creating any."""
    if not path.is_absolute() or ".." in path.parts:
        raise ReaderBlocked("trusted_path_must_be_absolute_and_normalized")
    current = Path(path.anchor)
    components = path.parts[1:]
    for component in components:
        current = current / component
        try:
            info = current.lstat()
        except OSError as exc:
            raise ReaderBlocked("trusted_path_component_missing") from exc
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if stat.S_ISLNK(info.st_mode) or (
            reparse_flag and getattr(info, "st_file_attributes", 0) & reparse_flag
        ):
            raise ReaderBlocked("trusted_path_component_is_link_or_reparse_point")
    info = path.lstat()
    if expected_kind == "directory" and not stat.S_ISDIR(info.st_mode):
        raise ReaderBlocked("trusted_path_not_directory")
    if expected_kind == "file" and not stat.S_ISREG(info.st_mode):
        raise ReaderBlocked("trusted_path_not_regular_file")


def _code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if CODE_RE.fullmatch(text) else None


def _rows_as_json(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        # Fail closed on blobs, NaN/Infinity, or other values that C1 cannot
        # represent canonically. Do not silently coerce source fields.
        _canonical_digest(item)
        result.append(item)
    return result


class _ReadSession:
    def __init__(self, owner: "PortfolioLocalAccountPriceReaders") -> None:
        self.owner = owner
        self.connection: sqlite3.Connection | None = None
        self.database_relative_path = DATABASE_RELATIVE_PATH

    def open(self) -> sqlite3.Connection:
        if self.connection is not None:
            return self.connection
        db_path = self.owner._database_path()
        # Do not attach to a WAL/rollback-journal state that could be changing
        # concurrently. A later integration can add a separately reviewed
        # snapshot mechanism; this adapter will not checkpoint or copy a DB.
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                Path(str(db_path) + suffix).lstat()
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise ReaderBlocked("sqlite_sidecar_state_unavailable") from exc
            raise ReaderBlocked("sqlite_sidecar_present_read_snapshot_unavailable")
        try:
            connection = sqlite3.connect(
                db_path.as_uri() + "?mode=ro", uri=True, isolation_level=None
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only=ON")
            query_only = connection.execute("PRAGMA query_only").fetchone()
            if query_only is None or int(query_only[0]) != 1:
                connection.close()
                raise ReaderBlocked("sqlite_query_only_not_confirmed")
            journal_mode = connection.execute("PRAGMA journal_mode").fetchone()
            if journal_mode is None or str(journal_mode[0]).lower() == "wal":
                connection.close()
                raise ReaderBlocked("sqlite_wal_snapshot_not_supported")
            connection.execute("BEGIN")
        except ReaderBlocked:
            raise
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise ReaderBlocked("sqlite_read_only_open_failed") from exc
        self.connection = connection
        return connection

    def close(self) -> None:
        if self.connection is None:
            return
        try:
            self.connection.rollback()
        except sqlite3.Error:
            pass
        try:
            self.connection.close()
        finally:
            self.connection = None


class PortfolioLocalAccountPriceReaders:
    """Provide bounded, read-only account and daily-batch metadata C1 readers.

    ``authenticated_tenant_id`` and ``trusted_tenant_root`` must come from an
    already authenticated caller. The adapter does not resolve request paths,
    process-wide environment overrides, current-user context, or real DB
    configuration. The required tenant layout is ``.../accounts/<32-hex-id>``.
    """

    def __init__(
        self,
        *,
        authenticated_tenant_id: str,
        trusted_tenant_root: str | Path,
        as_of: str,
    ) -> None:
        if not isinstance(authenticated_tenant_id, str) or not TENANT_ID_RE.fullmatch(
            authenticated_tenant_id
        ):
            raise ValueError("authenticated_tenant_id_invalid")
        self.tenant_id = authenticated_tenant_id
        self.tenant_root = Path(trusted_tenant_root)
        if (
            not self.tenant_root.is_absolute()
            or self.tenant_root.name != self.tenant_id
            or self.tenant_root.parent.name != "accounts"
        ):
            raise ValueError("trusted_tenant_root_identity_mismatch")
        self.as_of, self.as_of_datetime = _canonical_as_of(as_of)

    def _database_path(self) -> Path:
        _assert_existing_plain_path(self.tenant_root, expected_kind="directory")
        data_dir = self.tenant_root / "data"
        _assert_existing_plain_path(data_dir, expected_kind="directory")
        db_path = data_dir / "lumo_data.sqlite"
        _assert_existing_plain_path(db_path, expected_kind="file")
        return db_path

    @staticmethod
    def _table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
        if table not in {"paper_account", "paper_position", "ohlcv_observation_batch"}:
            raise ReaderBlocked("sqlite_table_not_allowlisted")
        row = connection.execute(
            "SELECT type FROM sqlite_master WHERE name=?", (table,)
        ).fetchone()
        if row is None or row[0] != "table":
            raise ReaderBlocked("required_sqlite_table_missing_or_not_table")
        # Table names are compile-time allowlist constants; PRAGMA does not
        # accept a bound identifier parameter.
        columns = connection.execute(f"PRAGMA table_info({table})").fetchall()
        names = {str(column[1]) for column in columns}
        required = {
            "paper_account": PAPER_ACCOUNT_COLUMNS,
            "paper_position": PAPER_POSITION_COLUMNS,
            "ohlcv_observation_batch": OBSERVATION_BATCH_COLUMNS,
        }[table]
        if not required <= names:
            raise ReaderBlocked("required_sqlite_columns_missing")
        return names

    def _read_account(self, connection: sqlite3.Connection) -> dict[str, Any]:
        self._table_columns(connection, "paper_account")
        self._table_columns(connection, "paper_position")
        account_row = connection.execute(
            "SELECT id, initial_cash, cash, created_at, updated_at "
            "FROM paper_account WHERE id=1"
        ).fetchone()
        position_rows = connection.execute(
            "SELECT ts_code, name, qty, avg_cost, opened_at, updated_at "
            "FROM paper_position ORDER BY ts_code"
        ).fetchall()
        raw_account = _rows_as_json([account_row])[0] if account_row is not None else None
        raw_positions = _rows_as_json(position_rows)

        account = None
        if raw_account is not None:
            account = {
                "account_id": f"paper:{raw_account['id']}",
                "source_kind": "paper",
                "cash": raw_account.get("cash"),
                # updated_at is naive local wall time in the writer and this
                # schema has no valuation snapshot timestamp. Preserve it only
                # inside source_raw_row; never claim it is C1 valuation_at.
                "valuation_at": None,
                "reported_equity": None,
                "source_ref": {
                    "path": DATABASE_RELATIVE_PATH,
                    "table": "paper_account",
                    "row_key": "id=1",
                    "row_sha256": _canonical_digest(raw_account),
                },
                "source_raw_row": raw_account,
            }

        positions: list[dict[str, Any]] = []
        for raw in raw_positions:
            positions.append(
                {
                    "code": raw.get("ts_code"),
                    "name": raw.get("name"),
                    "qty": raw.get("qty"),
                    "avg_cost": raw.get("avg_cost"),
                    # The persisted schema does not have these values. None is
                    # intentional and makes C1 mark quantities incomplete.
                    "available_qty": None,
                    "locked_qty": None,
                    "source_ref": {
                        "path": DATABASE_RELATIVE_PATH,
                        "table": "paper_position",
                        "row_key": f"ts_code={raw.get('ts_code')}",
                        "row_sha256": _canonical_digest(raw),
                    },
                    "source_raw_row": raw,
                }
            )
        return {
            "source_id": "local_paper_sqlite",
            "account": account,
            "positions": positions,
        }

    def _read_rights(self) -> tuple[list[str], list[dict[str, Any]], str | None]:
        registry_path = RIGHTS_REGISTRY_PATH
        try:
            _assert_existing_plain_path(registry_path, expected_kind="file")
            raw_bytes = registry_path.read_bytes()
            registry = json.loads(raw_bytes.decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, ReaderBlocked) as exc:
            return [], [
                {
                    "source_id": None,
                    "allowed": False,
                    "reason_code": "SOURCE_RIGHTS_REGISTRY_UNAVAILABLE",
                    "diagnostic_class": type(exc).__name__,
                }
            ], None
        if (
            not isinstance(registry, dict)
            or registry.get("registry_version") != "w0-source-rights-registry-v1"
            or registry.get("default_rights_status") != "pending_written_evidence"
            or not isinstance(registry.get("sources"), dict)
        ):
            return [], [
                {
                    "source_id": None,
                    "allowed": False,
                    "reason_code": "SOURCE_RIGHTS_REGISTRY_INVALID",
                }
            ], hashlib.sha256(raw_bytes).hexdigest()

        try:
            # Supplying only the controlled registry path keeps the gate in
            # documented mode and avoids loading any per-tenant access file.
            from data_store.source_rights_gate import check_source_rights
        except Exception as exc:
            return [], [
                {
                    "source_id": None,
                    "allowed": False,
                    "reason_code": "SOURCE_RIGHTS_GATE_UNAVAILABLE",
                    "diagnostic_class": type(exc).__name__,
                }
            ], hashlib.sha256(raw_bytes).hexdigest()

        allowed: list[str] = []
        decisions: list[dict[str, Any]] = []
        for source_id, source in sorted(registry["sources"].items()):
            if not isinstance(source_id, str) or not isinstance(source, dict):
                continue
            datasets = source.get("datasets")
            ohlcv = datasets.get(RIGHTS_DATASET) if isinstance(datasets, dict) else None
            frequencies = ohlcv.get("frequencies") if isinstance(ohlcv, dict) else None
            if not isinstance(frequencies, dict) or RIGHTS_FREQUENCY not in frequencies:
                continue
            try:
                decision = check_source_rights(
                    source_id,
                    RIGHTS_DATASET,
                    RIGHTS_PURPOSE,
                    frequency=RIGHTS_FREQUENCY,
                    requested_source_contract_version=source.get("source_contract_version"),
                    operations=RIGHTS_OPERATIONS,
                    at=self.as_of_datetime,
                    registry_path=registry_path,
                )
                allowed_flag = bool(decision.allowed)
                reason_code = str(decision.reason_code)
                evidence_ref = decision.evidence_ref
            except Exception as exc:
                allowed_flag = False
                reason_code = "SOURCE_RIGHTS_GATE_ERROR"
                evidence_ref = None
                decisions.append(
                    {
                        "source_id": source_id,
                        "allowed": False,
                        "reason_code": reason_code,
                        "diagnostic_class": type(exc).__name__,
                    }
                )
                continue
            decisions.append(
                {
                    "source_id": source_id,
                    "allowed": allowed_flag,
                    "reason_code": reason_code,
                    "evidence_ref": evidence_ref,
                }
            )
            if allowed_flag:
                allowed.append(source_id)
        return allowed, decisions, hashlib.sha256(raw_bytes).hexdigest()

    def _read_batch_references(
        self,
        connection: sqlite3.Connection,
        codes: list[str],
        allowed_sources: list[str],
    ) -> dict[str, list[dict[str, Any]]]:
        result: dict[str, list[dict[str, Any]]] = {code: [] for code in codes}
        if not codes or not allowed_sources:
            return result
        self._table_columns(connection, "ohlcv_observation_batch")
        for code_start in range(0, len(codes), SQLITE_BATCH_SIZE):
            code_chunk = codes[code_start:code_start + SQLITE_BATCH_SIZE]
            for source_start in range(0, len(allowed_sources), SQLITE_BATCH_SIZE):
                source_chunk = allowed_sources[source_start:source_start + SQLITE_BATCH_SIZE]
                code_slots = ",".join("?" for _ in code_chunk)
                source_slots = ",".join("?" for _ in source_chunk)
                query = (
                    "SELECT batch_id, code, frequency, source, "
                    "adjustment_contract_id, adjustment_contract_status, received_at, "
                    "observed_start, observed_end, row_count, payload_sha256, "
                    "fetch_status, persist_status, recorded_at, "
                    "provider_contract_version, provider_complete_through, "
                    "provider_published_at "
                    "FROM ohlcv_observation_batch "
                    "WHERE dataset=? AND frequency=? "
                    f"AND code IN ({code_slots}) AND source IN ({source_slots}) "
                    "ORDER BY code, received_at, batch_id"
                )
                rows = connection.execute(
                    query,
                    [RIGHTS_DATASET, RIGHTS_FREQUENCY, *code_chunk, *source_chunk],
                ).fetchall()
                for raw in _rows_as_json(rows):
                    code = raw.get("code")
                    if code not in result:
                        continue
                    received = _aware_time(raw.get("received_at"))
                    if received is None:
                        time_status = "received_at_timezone_unknown"
                    elif received > self.as_of_datetime:
                        time_status = "received_after_as_of"
                    else:
                        time_status = "received_at_aware_not_after_as_of"
                    result[code].append(
                        {
                            **raw,
                            "time_status": time_status,
                            "payload_sha256_status": (
                                "syntax_only_unverified"
                                if isinstance(raw.get("payload_sha256"), str)
                                and re.fullmatch(r"[0-9a-fA-F]{64}", raw["payload_sha256"])
                                else "missing_or_invalid"
                            ),
                            "reference_sha256": _canonical_digest(raw),
                        }
                    )
        return result

    @staticmethod
    def _unquoted_price_records(
        codes: list[str], *, reason_codes: list[str],
        batch_refs: dict[str, list[dict[str, Any]]] | None = None,
    ) -> list[dict[str, Any]]:
        refs = batch_refs or {}
        records: list[dict[str, Any]] = []
        for code in codes:
            records.append(
                {
                    "code": code,
                    "price": None,
                    "price_at": None,
                    "received_at": None,
                    "source_id": None,
                    "basis": "daily_close",
                    "raw_error": {
                        "reason_codes": sorted(set(reason_codes + ["daily_close_is_not_quote"])),
                        "batch_references": refs.get(code, []),
                        "price_value_used": False,
                    },
                }
            )
        return records

    @contextmanager
    def c1_readers(self) -> Iterator[dict[str, Any]]:
        """Yield scoped C1 callbacks and mutable diagnostics; always close read txn.

        Call ``account_reader`` once before ``price_reader`` once. A single
        read-only connection/transaction is reused for both callbacks.
        """
        session = _ReadSession(self)
        diagnostics: dict[str, Any] = {
            "schema_version": "portfolio-local-account-price-reader-diagnostics-v1",
            "tenant_id": self.tenant_id,
            "as_of": self.as_of,
            "database_relative_path": session.database_relative_path,
            "connection_status": "not_opened",
            "account": {"status": "not_read", "raw_account_row": None, "raw_position_rows": []},
            "prices": {
                "status": "not_read", "requested_codes": [],
                "batch_table_read": False, "batch_references": {},
                "rights_decisions": [], "rights_registry_sha256": None,
            },
            "diagnostics": [],
        }
        account_called = False
        price_called = False

        def account_reader() -> dict[str, Any]:
            nonlocal account_called
            if account_called:
                raise ReaderBlocked("account_reader_may_only_be_called_once")
            account_called = True
            try:
                connection = session.open()
                diagnostics["connection_status"] = "read_only_transaction_open"
                envelope = self._read_account(connection)
                account = envelope.get("account")
                diagnostics["account"] = {
                    "status": "read" if account is not None else "account_row_missing",
                    "raw_account_row": account.get("source_raw_row") if isinstance(account, dict) else None,
                    "raw_position_rows": [
                        position.get("source_raw_row")
                        for position in envelope["positions"]
                        if isinstance(position, dict)
                    ],
                }
                return envelope
            except Exception as exc:
                attribute_name = getattr(exc, "name", None)
                attribute_owner = getattr(exc, "obj", None)
                diagnostics["account"] = {
                    "status": "blocked",
                    "reason_code": getattr(exc, "reason_code", "local_account_read_failed"),
                    "diagnostic_class": type(exc).__name__,
                    # AttributeError.name is a bounded symbol name, unlike the
                    # exception text which could contain local paths or data.
                    "diagnostic_attribute": (
                        attribute_name
                        if isinstance(attribute_name, str)
                        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", attribute_name)
                        else None
                    ),
                    "diagnostic_attribute_owner": (
                        type(attribute_owner).__name__
                        if isinstance(attribute_name, str) and attribute_owner is not None
                        else None
                    ),
                }
                diagnostics["connection_status"] = (
                    "read_only_transaction_open" if session.connection is not None else "blocked"
                )
                raise

        def price_reader(codes: list[str], as_of: str) -> list[dict[str, Any]]:
            nonlocal price_called
            if price_called:
                raise ReaderBlocked("price_reader_may_only_be_called_once")
            price_called = True
            raw_codes = list(codes) if isinstance(codes, list) else []
            normalized: list[str] = []
            invalid_count = 0
            for raw in raw_codes:
                code = _code(raw)
                if code is None:
                    invalid_count += 1
                elif code not in normalized:
                    normalized.append(code)
            diagnostics["prices"]["requested_codes"] = raw_codes

            try:
                requested_as_of, _ = _canonical_as_of(as_of)
            except ValueError:
                requested_as_of = None
            if requested_as_of != self.as_of:
                diagnostics["prices"].update(
                    status="blocked_as_of_mismatch", invalid_code_occurrences=invalid_count
                )
                return self._unquoted_price_records(
                    normalized, reason_codes=["reader_as_of_mismatch"]
                )
            if not account_called or diagnostics["account"].get("status") not in {
                "read", "account_row_missing"
            }:
                diagnostics["prices"].update(
                    status="blocked_account_stage_not_complete",
                    invalid_code_occurrences=invalid_count,
                )
                return self._unquoted_price_records(
                    normalized, reason_codes=["account_stage_not_complete"]
                )

            allowed_sources, decisions, registry_sha256 = self._read_rights()
            diagnostics["prices"]["rights_decisions"] = decisions
            diagnostics["prices"]["rights_registry_sha256"] = registry_sha256
            if not allowed_sources:
                reasons = sorted(
                    {str(item.get("reason_code")) for item in decisions if item.get("reason_code")}
                ) or ["SOURCE_RIGHTS_PURPOSE_UNREGISTERED"]
                diagnostics["prices"].update(
                    status="blocked_w0", invalid_code_occurrences=invalid_count,
                    batch_table_read=False,
                )
                return self._unquoted_price_records(normalized, reason_codes=reasons)

            connection = session.connection
            if connection is None:
                diagnostics["prices"].update(
                    status="blocked_sqlite_connection_unavailable",
                    invalid_code_occurrences=invalid_count,
                    batch_table_read=False,
                )
                return self._unquoted_price_records(
                    normalized, reason_codes=["sqlite_read_only_connection_unavailable"]
                )
            try:
                refs = self._read_batch_references(connection, normalized, allowed_sources)
                diagnostics["prices"].update(
                    status="daily_close_metadata_only",
                    invalid_code_occurrences=invalid_count,
                    batch_table_read=bool(normalized),
                    batch_references=refs,
                )
                reasons = ["current_quote_not_available_from_daily_observation_batch"]
                if invalid_count:
                    reasons.append("invalid_requested_code_occurrences_preserved_by_c1")
                return self._unquoted_price_records(
                    normalized, reason_codes=reasons, batch_refs=refs
                )
            except Exception as exc:
                diagnostics["prices"].update(
                    status="data_incomplete",
                    reason_code=getattr(exc, "reason_code", "observation_batch_read_failed"),
                    diagnostic_class=type(exc).__name__,
                    batch_table_read=False,
                    invalid_code_occurrences=invalid_count,
                )
                return self._unquoted_price_records(
                    normalized,
                    reason_codes=[
                        str(diagnostics["prices"]["reason_code"]),
                        "current_quote_not_available",
                    ],
                )

        bindings = {
            "account_reader": account_reader,
            "price_reader": price_reader,
            "diagnostics": diagnostics,
        }
        try:
            yield bindings
        finally:
            session.close()
            if diagnostics["connection_status"] == "read_only_transaction_open":
                diagnostics["connection_status"] = "read_only_transaction_closed"
