"""Append-only storage for knowledge-graph research records.

Structured facts live here; vector indexes are separate derived artifacts. A
caller must keep this store under its configured research-data root. Without an
explicit root, the default remains the historical lab_tmp namespace used by tests.
"""
from __future__ import annotations
from collections import Counter
from datetime import date, datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterator

from .contracts import ContractError, _parse_time, canonical_json, pit_availability, sha256_json, validate_record


class StorageBoundaryError(RuntimeError):
    pass


class ImmutableConflict(RuntimeError):
    pass


class RevisionError(ValueError):
    pass


_ID_FIELD = {
    "source_document":"doc_id", "instrument":"instrument_id", "entity":"entity_id", "event":"event_id",
    "relation":"relation_id", "bar":"bar_id", "market_calendar":"calendar_id", "factor_observation":"observation_id",
    "factor_definition":"factor_version_id", "factor_weight_snapshot":"weight_snapshot_id",
    "trial_spec":"trial_version_id", "universe_roster":"roster_id", "evaluation_run":"evaluation_id",
    "retrieval_run":"retrieval_id", "forecast_snapshot":"snapshot_id", "label_event":"label_id",
    "forecast_run":"run_id",
    "factor_promotion_approval":"approval_id",
    "factor_release":"release_id",
    "candidate_unit":"candidate_unit_id",
    "candidate_attempt":"attempt_id",
    "conflict_group":"conflict_group_id",
    "paired_cohort":"cohort_id",
    "paired_ledger_index":"index_id",
}
_IMMUTABLE_RECORD_TYPES = {"factor_weight_snapshot", "trial_spec", "universe_roster", "retrieval_run", "forecast_snapshot", "forecast_run", "evaluation_run", "factor_promotion_approval", "candidate_unit", "candidate_attempt", "paired_cohort"}


class KnowledgeGraphStore:
    """Research-only immutable record store; it never selects the app database."""

    def __init__(self, research_root: str | Path, *, allowed_root: str | Path | None = None):
        raw = Path(research_root).expanduser().absolute()
        self._reject_symlink_components(raw)
        root = raw.resolve(strict=False)
        if allowed_root is None:
            project_root = Path(__file__).resolve().parents[2]
            expected_root = (project_root / "lab_tmp" / "knowledge_graph").resolve(strict=False)
        else:
            allowed = Path(allowed_root).expanduser().absolute()
            self._reject_symlink_components(allowed)
            expected_root = allowed.resolve(strict=False)
            if expected_root == Path(expected_root.anchor) or expected_root == Path(__file__).resolve().parents[2]:
                raise StorageBoundaryError("research_allowed_root_is_too_broad")
        try:
            self._comparison_path(root).relative_to(self._comparison_path(expected_root))
        except ValueError as exc:
            raise StorageBoundaryError(
                "research_root_must_be_within_isolated_working_lab_tmp_knowledge_graph"
                if allowed_root is None else "research_root_must_be_within_configured_research_data_root"
            ) from exc
        self.root = root
        self.database = self.root / "research.sqlite3"

    @staticmethod
    def _comparison_path(path: Path) -> Path:
        """Normalize equivalent Windows extended-length paths for containment only."""
        value = str(path)
        if value[:8].casefold() == "\\\\?\\unc\\":
            return Path("\\\\" + value[8:])
        if (
            len(value) >= 7
            and value[:4] == "\\\\?\\"
            and value[4].isalpha()
            and value[5] == ":"
            and value[6] in "\\\\/"
        ):
            return Path(value[4:])
        return path

    @staticmethod
    def _reject_symlink_components(path: Path) -> None:
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current = current / part
            if current.is_symlink():
                raise StorageBoundaryError(f"symlink_component_rejected:{current}")

    def _connect(self, *, create: bool) -> sqlite3.Connection | None:
        self._reject_symlink_components(self.database)
        if not self.database.exists() and not create:
            return None
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.database), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        if create:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            self._initialize(conn)
        return conn

    @staticmethod
    def _initialize(conn: sqlite3.Connection) -> None:
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > 1:
            raise StorageBoundaryError(f"unsupported_schema_version:{version}")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS research_record (
              record_type TEXT NOT NULL,
              record_id TEXT NOT NULL,
              revision INTEGER NOT NULL CHECK(revision >= 1),
              schema_version INTEGER NOT NULL CHECK(schema_version = 1),
              pit_available_at_ingest INTEGER NOT NULL CHECK(pit_available_at_ingest IN (0,1)),
              pit_reason_at_ingest TEXT NOT NULL,
              payload_json TEXT NOT NULL,
              payload_sha256 TEXT NOT NULL CHECK(length(payload_sha256)=64),
              created_at TEXT NOT NULL,
              PRIMARY KEY(record_type, record_id, revision)
            ) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS idx_research_record_type_id
              ON research_record(record_type, record_id, revision);
            CREATE TRIGGER IF NOT EXISTS research_record_no_update
              BEFORE UPDATE ON research_record
              BEGIN SELECT RAISE(ABORT, 'immutable_research_record'); END;
            CREATE TRIGGER IF NOT EXISTS research_record_no_delete
              BEFORE DELETE ON research_record
              BEGIN SELECT RAISE(ABORT, 'immutable_research_record'); END;
            PRAGMA user_version=1;
            """
        )
        # JSON expression indexes are an optimization only. Older SQLite
        # builds use the streaming Python-filter fallback in iter_records().
        for statement in (
            "CREATE INDEX IF NOT EXISTS idx_research_bar_instrument_frequency_date "
            "ON research_record(json_extract(payload_json, '$.metadata.instrument_id'), "
            "json_extract(payload_json, '$.frequency'), json_extract(payload_json, '$.trade_date')) "
            "WHERE record_type='bar'",
            "CREATE INDEX IF NOT EXISTS idx_research_calendar_exchange_range "
            "ON research_record(json_extract(payload_json, '$.exchange'), "
            "json_extract(payload_json, '$.start_date'), json_extract(payload_json, '$.end_date')) "
            "WHERE record_type='market_calendar'",
            "CREATE INDEX IF NOT EXISTS idx_research_snapshot_instrument_anchor "
            "ON research_record(json_extract(payload_json, '$.instrument_id'), "
            "json_extract(payload_json, '$.anchor_at')) "
            "WHERE record_type='forecast_snapshot'",
            "CREATE INDEX IF NOT EXISTS idx_research_factor_observation_instrument_anchor "
            "ON research_record(json_extract(payload_json, '$.instrument_id'), "
            "json_extract(payload_json, '$.anchor_at')) "
            "WHERE record_type='factor_observation'",
            "CREATE INDEX IF NOT EXISTS idx_research_candidate_attempt_unit "
            "ON research_record(json_extract(payload_json, '$.candidate_unit_id'), created_at, record_id) "
            "WHERE record_type='candidate_attempt'",
        ):
            try:
                conn.execute(statement)
            except sqlite3.OperationalError as exc:
                if "json_extract" not in str(exc).lower():
                    raise

    def append(self, record_type: str, payload: dict[str, Any], *, pit_anchor_at: str | None = None) -> dict[str, Any]:
        """Append a revision. Same identity+content is idempotent; changed reuse fails."""
        record = validate_record(record_type, payload)
        record_id = str(record[_ID_FIELD[record_type]])
        revision = record["revision"]
        if record_type in _IMMUTABLE_RECORD_TYPES and revision != 1:
            raise RevisionError(f"{record_type}_is_immutable_create_a_new_identity_for_changes")
        if pit_anchor_at is None:
            pit, reason = False, "anchor_not_supplied"
        else:
            pit, reason = pit_availability(record_type, record, pit_anchor_at)
        payload_json = canonical_json(record)
        digest = sha256_json(record)
        conn = self._connect(create=True)
        assert conn is not None
        try:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT payload_sha256 FROM research_record WHERE record_type=? AND record_id=? AND revision=?",
                (record_type, record_id, revision),
            ).fetchone()
            if existing:
                conn.execute("ROLLBACK")
                if existing["payload_sha256"] == digest:
                    return {"status":"already_present", "record_type":record_type, "record_id":record_id, "revision":revision, "payload_sha256":digest, "pit_available":pit, "pit_reason":reason}
                raise ImmutableConflict("record_revision_already_exists_with_different_content")
            prior = conn.execute(
                "SELECT revision,payload_json FROM research_record WHERE record_type=? AND record_id=? ORDER BY revision DESC LIMIT 1",
                (record_type, record_id),
            ).fetchone()
            expected_revision = 1 if prior is None else int(prior["revision"]) + 1
            if revision != expected_revision:
                raise RevisionError(f"revision_must_be_sequential:expected_{expected_revision}:got_{revision}")
            if prior is not None and record_type in {"event", "relation"}:
                self._validate_state_transition(record_type, json.loads(prior["payload_json"]), record)
            # Read the ledger clock after acquiring the write lock.
            created_at = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
            conn.execute(
                "INSERT INTO research_record(record_type,record_id,revision,schema_version,pit_available_at_ingest,pit_reason_at_ingest,payload_json,payload_sha256,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (record_type, record_id, revision, record["schema_version"], int(pit), reason, payload_json, digest, created_at),
            )
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()
        return {"status":"appended", "record_type":record_type, "record_id":record_id, "revision":revision, "payload_sha256":digest, "pit_available":pit, "pit_reason":reason}

    @staticmethod
    def _validate_state_transition(record_type: str, previous: dict[str, Any], current: dict[str, Any]) -> None:
        """Keep announced relationship/event state from silently moving backward."""
        old, new = previous.get("state"), current.get("state")
        stages = {"intention": 0, "announced": 1, "signed": 2, "implemented": 3, "terminated": 4}
        if new == "corrected":
            if current.get("correction_of") != current.get(_ID_FIELD[record_type]):
                raise RevisionError("corrected_revision_must_reference_same_logical_record")
            return
        if old == "corrected" and new != "corrected":
            raise RevisionError("corrected_revision_is_terminal_for_this_record_id")
        if old in stages and new in stages and stages[new] < stages[old]:
            raise RevisionError("event_or_relation_state_cannot_move_backward")
        if old in stages and new == "unknown":
            raise RevisionError("known_state_cannot_be_downgraded_to_unknown")

    def iter_records(
        self, record_type: str | None = None, *, record_id: str | None = None,
        instrument_id: str | None = None, frequency: str | None = None,
        trade_date_from: str | None = None, trade_date_to: str | None = None,
        exchange: str | None = None, candidate_unit_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Stream records with optional indexed domain filters.

        The Python fallback preserves correctness on SQLite builds without
        JSON1, while still avoiding materializing the entire table at once.
        """
        if record_type is not None and record_type not in _ID_FIELD:
            raise ValueError("record_type_unknown")
        if record_id is not None and (not isinstance(record_id, str) or not record_id):
            raise ValueError("record_id_invalid")
        if instrument_id is not None and (record_type not in {"bar", "forecast_snapshot", "factor_observation"} or not isinstance(instrument_id, str) or not instrument_id):
            raise ValueError("instrument_filter_requires_supported_record_type")
        if frequency is not None and (record_type != "bar" or not isinstance(frequency, str) or not frequency):
            raise ValueError("frequency_filter_requires_bar_record_type")
        if any(value is not None for value in (trade_date_from, trade_date_to)) and record_type != "bar":
            raise ValueError("trade_date_filter_requires_bar_record_type")
        if exchange is not None and (record_type != "market_calendar" or not isinstance(exchange, str) or not exchange):
            raise ValueError("exchange_filter_requires_calendar_record_type")
        if candidate_unit_id is not None and (
            record_type != "candidate_attempt" or not isinstance(candidate_unit_id, str)
            or not candidate_unit_id
        ):
            raise ValueError("candidate_unit_filter_requires_candidate_attempt_record_type")
        for field, value in (("trade_date_from", trade_date_from), ("trade_date_to", trade_date_to)):
            if value is not None:
                try:
                    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                        raise ValueError(field + "_invalid")
                except (TypeError, ValueError) as exc:
                    raise ValueError(field + "_invalid") from exc
        if trade_date_from is not None and trade_date_to is not None and trade_date_from > trade_date_to:
            raise ValueError("trade_date_range_invalid")
        conn = self._connect(create=False)
        if conn is None:
            return
        clauses = []
        params: list[Any] = []
        if record_type is not None:
            clauses.append("record_type=?")
            params.append(record_type)
        if record_id is not None:
            clauses.append("record_id=?")
            params.append(record_id)
        json_filters: list[tuple[str, str, Any]] = []
        if instrument_id is not None:
            instrument_path = "$.metadata.instrument_id" if record_type == "bar" else "$.instrument_id"
            json_filters.append((instrument_path, "=", instrument_id))
        if frequency is not None:
            json_filters.append(("$.frequency", "=", frequency))
        if trade_date_from is not None:
            json_filters.append(("$.trade_date", ">=", trade_date_from))
        if trade_date_to is not None:
            json_filters.append(("$.trade_date", "<=", trade_date_to))
        if exchange is not None:
            json_filters.append(("$.exchange", "=", exchange))
        if candidate_unit_id is not None:
            json_filters.append(("$.candidate_unit_id", "=", candidate_unit_id))
        filtered_clauses = list(clauses)
        filtered_params = list(params)
        for path, operator, value in json_filters:
            filtered_clauses.append(f"json_extract(payload_json, '{path}') {operator} ?")
            filtered_params.append(value)
        where = " WHERE " + " AND ".join(filtered_clauses) if filtered_clauses else ""
        fallback_where = " WHERE " + " AND ".join(clauses) if clauses else ""
        if record_type == "candidate_attempt":
            order = " ORDER BY created_at,record_id,revision"
        else:
            order = " ORDER BY record_type,record_id,revision" if record_type is None else " ORDER BY record_id,revision"

        def does_not_match(payload: dict[str, Any], path: str, operator: str, value: Any) -> bool:
            metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
            values = {
                "$.metadata.instrument_id": metadata.get("instrument_id"),
                "$.instrument_id": payload.get("instrument_id"),
                "$.frequency": payload.get("frequency"),
                "$.trade_date": payload.get("trade_date"),
                "$.exchange": payload.get("exchange"),
                "$.candidate_unit_id": payload.get("candidate_unit_id"),
            }
            current = values[path]
            if current is None:
                return True
            if operator == "=":
                return current != value
            if operator == ">=":
                return current < value
            return current > value

        cursor: sqlite3.Cursor | None = None
        try:
            try:
                cursor = conn.execute("SELECT * FROM research_record" + where + order, filtered_params)
                python_filter = False
            except sqlite3.OperationalError as exc:
                if not json_filters or "json_extract" not in str(exc).lower():
                    raise
                if record_type == "factor_observation" and instrument_id is not None:
                    # Candidate-factor reads must stay bounded to one instrument.
                    # Without JSON1 there is no safe indexed fallback for this query.
                    raise StorageBoundaryError("factor_observation_instrument_index_unavailable") from exc
                cursor = conn.execute("SELECT * FROM research_record" + fallback_where + order, params)
                python_filter = True
            for row in cursor:
                item = self._decode(row)
                if python_filter:
                    payload = item["payload"]
                    if any(does_not_match(payload, path, operator, value) for path, operator, value in json_filters):
                        continue
                yield item
        finally:
            if cursor is not None:
                cursor.close()
            conn.close()

    def list_records(self, record_type: str | None = None) -> list[dict[str, Any]]:
        """Compatibility wrapper; callers needing large reads should stream."""
        return list(self.iter_records(record_type))

    def get_record(self, record_type: str, record_id: str, revision: int | None = None) -> dict[str, Any] | None:
        conn = self._connect(create=False)
        if conn is None:
            return None
        try:
            if revision is None:
                row = conn.execute(
                    "SELECT * FROM research_record WHERE record_type=? AND record_id=? ORDER BY revision DESC LIMIT 1",
                    (record_type, record_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM research_record WHERE record_type=? AND record_id=? AND revision=?",
                    (record_type, record_id, revision),
                ).fetchone()
            return self._decode(row) if row else None
        finally:
            conn.close()

    def pit_partition(self, record_type: str, anchor_at: str) -> dict[str, Any]:
        """Filter by payload PIT and actual ledger ingest time; preserve every exclusion."""
        eligible: list[dict[str, Any]] = []
        excluded: Counter[str] = Counter()
        total = 0
        for item in self.iter_records(record_type):
            total += 1
            ok, reason = self.record_pit_availability(item, anchor_at)
            if ok:
                eligible.append(item)
            else:
                excluded[reason] += 1
        return {"record_type":record_type, "anchor_at":anchor_at, "total":total, "available":len(eligible), "excluded":dict(sorted(excluded.items())), "records":eligible}

    @staticmethod
    def record_ledger_integrity(item: dict[str, Any]) -> tuple[bool, str]:
        """Verify row identity, schema, canonical payload hash, and ledger clock."""
        if not isinstance(item, dict):
            return False, "invalid_ledger_row"
        record_type = item.get("record_type")
        if not isinstance(record_type, str) or record_type not in _ID_FIELD:
            return False, "unknown_record_type"
        try:
            payload = validate_record(record_type, item.get("payload"))
        except ContractError as exc:
            return False, f"invalid_payload:{exc.code}"
        if item.get("record_id") != payload.get(_ID_FIELD[record_type]):
            return False, "ledger_record_identity_mismatch"
        revision = item.get("revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision != payload.get("revision"):
            return False, "ledger_revision_mismatch"
        schema_version = item.get("schema_version")
        if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version != payload.get("schema_version"):
            return False, "ledger_schema_version_mismatch"
        digest = item.get("payload_sha256")
        if not isinstance(digest, str) or digest != sha256_json(payload):
            return False, "ledger_payload_hash_mismatch"
        try:
            created_at = _parse_time(item.get("created_at"), "ledger_created_at")
        except (ContractError, TypeError, ValueError):
            return False, "invalid_ledger_created_at"
        if not isinstance(created_at, datetime):
            return False, "invalid_ledger_clock"

        return True, "valid"

    @staticmethod
    def record_pit_availability(item: dict[str, Any], anchor_at: str) -> tuple[bool, str]:
        """Require a valid immutable ledger row created no later than the PIT anchor.

        Payload-declared publication/first-seen times alone are insufficient: a
        historical backfill can be archived today while claiming an older
        ``first_seen_at``. The append ledger clock is an independent lower
        bound on when this copy could have been used.
        """
        integrity_ok, integrity_reason = KnowledgeGraphStore.record_ledger_integrity(item)
        if not integrity_ok:
            return False, integrity_reason
        try:
            anchor = _parse_time(anchor_at, "anchor_at")
            created_at = _parse_time(item.get("created_at"), "ledger_created_at")
        except (ContractError, TypeError, ValueError):
            return False, "invalid_anchor_or_ledger_clock"
        if not isinstance(anchor, datetime) or not isinstance(created_at, datetime):
            return False, "invalid_ledger_clock"
        if created_at > anchor:
            return False, "record_created_after_anchor"
        return pit_availability(item["record_type"], item["payload"], anchor_at)

    def count(self, record_type: str | None = None) -> int:
        conn = self._connect(create=False)
        if conn is None:
            return 0
        try:
            if record_type is None:
                return int(conn.execute("SELECT count(*) FROM research_record").fetchone()[0])
            return int(conn.execute("SELECT count(*) FROM research_record WHERE record_type=?", (record_type,)).fetchone()[0])
        finally:
            conn.close()

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "record_type":row["record_type"], "record_id":row["record_id"], "revision":row["revision"],
            "schema_version":row["schema_version"], "pit_available_at_ingest":bool(row["pit_available_at_ingest"]),
            "pit_reason_at_ingest":row["pit_reason_at_ingest"], "payload":json.loads(row["payload_json"]),
            "payload_sha256":row["payload_sha256"], "created_at":row["created_at"],
        }

