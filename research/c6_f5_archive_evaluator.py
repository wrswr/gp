"""Read-only, fail-closed evaluation over immutable P3 forecast archives.

This bridge keeps every archived forecast in each horizon denominator and
scores only mature, shape-valid labels. File hashes detect archive damage;
they do not authenticate market-data provenance or confirm forecast quality.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import tempfile
from typing import Any, Mapping, Sequence

from data_store.daily_forecast_repo import NAMESPACE, DailyForecastRepository
from research.c6_f4_confirmatory_statistics import evaluate_confirmatory_daily_rank_ic


SCHEMA_VERSION = "lumo-c6-f5-archive-evaluation-v1"
_FORECAST_ID_RE = re.compile(r"^dfv1-[0-9a-f]{64}$")
_FORECAST_DIR_RE = re.compile(r"^\.f-[0-9a-f]{32}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_HORIZONS = (1, 2, 3)
_MAX_SNAPSHOTS = 100_000
_MAX_ARCHIVE_FILE_BYTES = 4 * 1024 * 1024
_MAX_REQUESTED_SLOTS = 100_000


class ArchiveEvaluationError(ValueError):
    """Stable failure while reading a frozen forecast archive."""


class _ArchiveEvaluationSpool:
    """Disk-backed indexes for large archive evaluation runs.

    Forecast slots, distinct securities, and scored cross-section rows grow
    with the archive. Keep them in a disposable SQLite file with an 8 MiB
    page cache, then materialize only one model/horizon/date cross-section at
    a time for rank calculation.
    """

    def __init__(self) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory(
            prefix="lumo-c6-f5-archive-eval-"
        )
        path = Path(self._temporary_directory.name) / "evaluation-spool.sqlite3"
        self.connection = sqlite3.connect(str(path))
        self.connection.execute("PRAGMA cache_size=-8192")
        self.connection.execute("PRAGMA temp_store=FILE")
        self.connection.execute("PRAGMA journal_mode=OFF")
        self.connection.execute("PRAGMA synchronous=OFF")
        self.connection.executescript(
            "CREATE TABLE observed_slots ("
            "group_key TEXT NOT NULL, security_code TEXT NOT NULL, anchor_date TEXT NOT NULL,"
            "PRIMARY KEY (group_key, security_code, anchor_date)) WITHOUT ROWID;"
            "CREATE TABLE observed_securities ("
            "group_key TEXT NOT NULL, security_code TEXT NOT NULL,"
            "PRIMARY KEY (group_key, security_code)) WITHOUT ROWID;"
            "CREATE TABLE rank_rows ("
            "group_key TEXT NOT NULL, horizon TEXT NOT NULL, anchor_date TEXT NOT NULL,"
            "security_code TEXT NOT NULL, predicted REAL NOT NULL, actual REAL NOT NULL,"
            "target_date TEXT NOT NULL);"
            "CREATE INDEX rank_rows_by_cross_section ON rank_rows "
            "(group_key, horizon, anchor_date, security_code);"
        )

    def add_observed_slot(self, group_key: str, security_code: str, anchor_date: str) -> bool:
        cursor = self.connection.execute(
            "INSERT OR IGNORE INTO observed_slots(group_key, security_code, anchor_date) "
            "VALUES (?, ?, ?)", (group_key, security_code, anchor_date)
        )
        return cursor.rowcount == 1

    def add_security(self, group_key: str, security_code: str) -> None:
        self.connection.execute(
            "INSERT OR IGNORE INTO observed_securities(group_key, security_code) VALUES (?, ?)",
            (group_key, security_code)
        )

    def add_rank_row(self, group_key: str, horizon: str, anchor_date: str,
                     security_code: str, predicted: float, actual: float,
                     target_date: str) -> None:
        self.connection.execute(
            "INSERT INTO rank_rows(group_key, horizon, anchor_date, security_code, "
            "predicted, actual, target_date) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (group_key, horizon, anchor_date, security_code, predicted, actual, target_date)
        )

    def commit(self) -> None:
        self.connection.commit()

    def observed_slot_count(self, group_key: str | None = None) -> int:
        if group_key is None:
            row = self.connection.execute("SELECT count(*) FROM observed_slots").fetchone()
        else:
            row = self.connection.execute(
                "SELECT count(*) FROM observed_slots WHERE group_key=?", (group_key,)
            ).fetchone()
        return int(row[0])

    def security_count(self, group_key: str) -> int:
        row = self.connection.execute(
            "SELECT count(*) FROM observed_securities WHERE group_key=?", (group_key,)
        ).fetchone()
        return int(row[0])

    def rank_dates(self, group_key: str, horizon: str) -> list[str]:
        rows = self.connection.execute(
            "SELECT DISTINCT anchor_date FROM rank_rows WHERE group_key=? AND horizon=?",
            (group_key, horizon)
        )
        return [str(row[0]) for row in rows]

    def rank_rows(self, group_key: str, horizon: str, anchor_date: str
                  ) -> list[tuple[str, float, float, str]]:
        rows = self.connection.execute(
            "SELECT security_code, predicted, actual, target_date FROM rank_rows "
            "WHERE group_key=? AND horizon=? AND anchor_date=? ORDER BY security_code",
            (group_key, horizon, anchor_date)
        )
        return [(str(code), float(predicted), float(actual), str(target_date))
                for code, predicted, actual, target_date in rows]

    def close(self) -> None:
        try:
            self.connection.close()
        finally:
            self._temporary_directory.cleanup()


def _utc_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed


def _finite_positive(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) and result > 0 else None


def _model_group_key(model_id: str, model_version: str) -> str:
    """Encode the model identity without delimiter-based key collisions."""
    return json.dumps([model_id, model_version], ensure_ascii=False,
                      separators=(",", ":"), allow_nan=False)


def _model_group_identity(group_key: str) -> tuple[str, str]:
    try:
        identity = json.loads(group_key)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ArchiveEvaluationError("model_group_identity_invalid") from exc
    if (not isinstance(identity, list) or len(identity) != 2
            or any(not isinstance(value, str) or not value for value in identity)):
        raise ArchiveEvaluationError("model_group_identity_invalid")
    return identity[0], identity[1]


def _average_ranks(values: list[float]) -> list[float]:
    ordered = sorted(enumerate(values), key=lambda item: item[1])
    ranks = [0.0] * len(values)
    start = 0
    while start < len(ordered):
        stop = start + 1
        while stop < len(ordered) and ordered[stop][1] == ordered[start][1]:
            stop += 1
        average_rank = ((start + 1) + stop) / 2.0
        for offset in range(start, stop):
            ranks[ordered[offset][0]] = average_rank
        start = stop
    return ranks


def _daily_rank_ic(rows: list[tuple[str, float, float, str]]) -> tuple[float | None, str]:
    """Spearman IC for a complete cross-section; rows are code,pred,y,target_at."""
    if len(rows) < 10:
        return None, "cross_section_below_minimum_10"
    codes = [row[0] for row in rows]
    if len(set(codes)) != len(codes):
        return None, "duplicate_security_in_cross_section"
    if len({row[3] for row in rows}) != 1:
        return None, "target_date_mismatch_in_cross_section"
    pred_ranks = _average_ranks([row[1] for row in rows])
    actual_ranks = _average_ranks([row[2] for row in rows])
    pred_mean = sum(pred_ranks) / len(pred_ranks)
    actual_mean = sum(actual_ranks) / len(actual_ranks)
    pred_centered = [rank - pred_mean for rank in pred_ranks]
    actual_centered = [rank - actual_mean for rank in actual_ranks]
    pred_ss = sum(value * value for value in pred_centered)
    actual_ss = sum(value * value for value in actual_centered)
    if pred_ss <= 0 or actual_ss <= 0:
        return None, "rank_ic_undefined_constant_cross_section"
    covariance = sum(a * b for a, b in zip(pred_centered, actual_centered))
    return covariance / math.sqrt(pred_ss * actual_ss), "scored"


def _inventory(repo: DailyForecastRepository) -> tuple[Path, list[tuple[str, tuple[tuple[str, int, int], ...]]]]:
    root = repo.root / NAMESPACE
    if not root.exists():
        return root, []
    if root.is_symlink() or not root.is_dir():
        raise ArchiveEvaluationError("archive_namespace_not_regular_directory")
    entries = sorted(root.iterdir(), key=lambda item: item.name)
    if len(entries) > _MAX_SNAPSHOTS:
        raise ArchiveEvaluationError("archive_snapshot_limit_exceeded")
    inventory = []
    for folder in entries:
        if folder.name == ".repository.lock":
            if folder.is_symlink() or not folder.is_file():
                raise ArchiveEvaluationError("archive_repository_lock_invalid")
            continue
        if folder.name.startswith(".stg-"):
            # The repository writes snapshots in a staging directory and only
            # publishes them after creating COMMIT.json. An interrupted stage
            # is outside the committed forecast denominator.
            if folder.is_symlink() or not folder.is_dir():
                raise ArchiveEvaluationError("archive_staging_entry_invalid")
            continue
        if (folder.is_symlink() or not folder.is_dir()
                or not _FORECAST_DIR_RE.fullmatch(folder.name)):
            raise ArchiveEvaluationError("archive_contains_unexpected_entry")
        files = []
        for filename in ("snapshot.jsonl", "events.jsonl", "labels.jsonl", "COMMIT.json"):
            path = folder / filename
            if path.is_symlink() or not path.is_file():
                raise ArchiveEvaluationError("archive_snapshot_incomplete")
            stat = path.stat()
            if stat.st_size > _MAX_ARCHIVE_FILE_BYTES:
                raise ArchiveEvaluationError("archive_file_limit_exceeded")
            files.append((filename, stat.st_size, stat.st_mtime_ns))
        snapshot_rows = repo._read_jsonl(folder / "snapshot.jsonl", allow_empty=False)
        if len(snapshot_rows) != 1:
            raise ArchiveEvaluationError("archive_snapshot_identity_invalid")
        forecast_id = snapshot_rows[0].get("forecast_id")
        if (not isinstance(forecast_id, str)
                or not _FORECAST_ID_RE.fullmatch(forecast_id)
                or f".f-{forecast_id[5:37]}" != folder.name):
            raise ArchiveEvaluationError("archive snapshot identity is corrupt")
        inventory.append((forecast_id, tuple(files)))
    return root, inventory


def _archive_digest(repo: DailyForecastRepository, ids: list[str]) -> str:
    digest = hashlib.sha256()
    for forecast_id in ids:
        snapshot = repo.get_snapshot(forecast_id)
        labels = repo.read_label_events(forecast_id)
        events = repo.read_status_events(forecast_id)
        identity_hash = snapshot.get("identity_hash", snapshot.get("idempotency_hash"))
        if not isinstance(identity_hash, str) or not _SHA256_RE.fullmatch(identity_hash):
            raise ArchiveEvaluationError("archive_forecast_identity_hash_missing")
        material = {
            "forecast_id": forecast_id,
            "identity_hash": identity_hash,
            "label_hashes": [row["label_sha256"] for row in labels],
            "event_hashes": [row["event_sha256"] for row in events],
        }
        digest.update(json.dumps(material, sort_keys=True, separators=(",", ":"),
                                 allow_nan=False).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _active_label(events: list[dict[str, Any]], status_events: list[dict[str, Any]],
                  horizon: int) -> tuple[dict[str, Any] | None, str | None]:
    rows = [row for row in events
            if row.get("horizon_sessions", row.get("target_horizon")) == horizon]
    if not rows:
        pending = any(row.get("event_type") == "label_pending"
                      and row.get("horizon_sessions", row.get("target_horizon")) == horizon
                      for row in status_events)
        return None, "pending" if pending else "missing_label"
    superseded = {row.get("supersedes") for row in rows if row.get("supersedes")}
    leaves = [row for row in rows if row.get("label_event_id") not in superseded]
    if len(leaves) != 1:
        return None, "ambiguous_label_revision_chain"
    return leaves[0], None


def _input_evidence_error(snapshot: Mapping[str, Any]) -> str | None:
    """Fail closed when the forecast's point-in-time input chain is incomplete."""
    evidence = snapshot.get("input_evidence_ref")
    input_ref = snapshot.get("input_ref")
    if not isinstance(evidence, Mapping) or not isinstance(input_ref, Mapping):
        return "input_evidence_timing_unverified"

    received = _utc_timestamp(evidence.get("source_received_at"))
    cutoff = _utc_timestamp(evidence.get("decision_cutoff"))
    analysis_as_of = _utc_timestamp(snapshot.get("analysis_as_of"))
    generated = _utc_timestamp(snapshot.get("generated_at"))
    if any(value is None for value in (received, cutoff, analysis_as_of, generated)):
        return "input_evidence_timing_unverified"
    assert received is not None and cutoff is not None
    assert analysis_as_of is not None and generated is not None
    if received > cutoff:
        return "input_received_after_decision_cutoff"
    if analysis_as_of != cutoff:
        return "analysis_as_of_decision_cutoff_mismatch"
    if generated <= cutoff:
        return "forecast_not_generated_after_decision_cutoff"

    required_hashes = (
        "source_sha256", "feature_sha256", "adjustment_definition_sha256",
        "target_calendar_sha256", "persisted_range_input_sha256",
        "p1_input_contract_sha256",
    )
    if any(not isinstance(evidence.get(key), str)
           or not _SHA256_RE.fullmatch(evidence[key])
           for key in required_hashes):
        return "input_evidence_hash_missing"

    try:
        data_as_of = date.fromisoformat(str(input_ref.get("data_as_of")))
        last_bar = date.fromisoformat(str(input_ref.get("last_bar_at")))
        anchor = snapshot.get("anchor")
        anchor_date = date.fromisoformat(str(anchor.get("date"))) if isinstance(anchor, Mapping) else None
    except (TypeError, ValueError):
        return "input_data_asof_unverified"
    if anchor_date is None or last_bar != anchor_date or data_as_of != anchor_date:
        return "input_anchor_date_mismatch"
    if data_as_of > cutoff.date():
        return "input_data_after_decision_cutoff"
    return None


def _score_state(snapshot: Mapping[str, Any], horizon_row: Mapping[str, Any],
                 label_events: list[dict[str, Any]], status_events: list[dict[str, Any]],
                 horizon: int) -> tuple[str, float | None, float | None]:
    target_contract = snapshot.get("target_contract")
    if (not isinstance(target_contract, Mapping)
            or target_contract.get("target_resolution") != "confirmed"
            or horizon_row.get("target_resolution") != "confirmed"):
        return "target_calendar_unconfirmed", None, None
    forecast = horizon_row.get("point_return")
    if isinstance(forecast, bool) or not isinstance(forecast, (int, float)) or not math.isfinite(float(forecast)):
        return "forecast_value_invalid", None, None
    evidence_error = _input_evidence_error(snapshot)
    if evidence_error:
        return evidence_error, None, None
    label, error = _active_label(label_events, status_events, horizon)
    if error:
        return error, None, None
    assert label is not None
    state = label.get("label_state")
    if state != "mature":
        return str(state) if state in {"pending", "missing", "ambiguous"} else "label_state_invalid", None, None
    target_at = horizon_row.get("target_date", horizon_row.get("target_at"))
    label_target = label.get("target_date", label.get("target_at"))
    if not isinstance(target_at, str) or label_target != target_at:
        return "label_target_mismatch", None, None
    anchor = snapshot.get("anchor")
    anchor_price = _finite_positive(anchor.get("price") if isinstance(anchor, Mapping) else None)
    actual_close = _finite_positive(label.get("actual_close"))
    if anchor_price is None or actual_close is None:
        return "label_price_invalid", None, None
    source = label.get("source")
    source_hash = source.get("sha256") if isinstance(source, Mapping) else None
    source_name = (source.get("source", source.get("provider", source.get("name")))
                   if isinstance(source, Mapping) else None)
    if (not isinstance(source, Mapping) or not isinstance(source_name, str)
            or not source_name.strip() or not isinstance(source_hash, str)
            or not _SHA256_RE.fullmatch(source_hash)):
        return "label_source_evidence_incomplete", None, None
    # A provider can retain a closing price during a suspension.
    if "tradestatus" in source and str(source["tradestatus"]) != "1":
        return "label_endpoint_not_traded", None, None
    input_ref = snapshot.get("input_ref")
    anchor_basis = input_ref.get("price_adjustment") if isinstance(input_ref, Mapping) else None
    label_basis = source.get("price_adjustment")
    if not isinstance(anchor_basis, str) or not anchor_basis or label_basis != anchor_basis:
        return "label_price_adjustment_unmatched", None, None
    target_close = _utc_timestamp(f"{target_at}T15:00:00+08:00")
    generated_at = _utc_timestamp(snapshot.get("generated_at"))
    if target_close is None or generated_at is None:
        return "forecast_timing_unverified", None, None
    if generated_at >= target_close:
        return "forecast_generated_at_or_after_target_close", None, None
    source_complete_date = source.get(
        "source_complete_through_date",
        label.get("source_complete_through_date", label.get("source_complete_through")),
    )
    try:
        complete_through_date = date.fromisoformat(str(source_complete_date)).isoformat()
    except (TypeError, ValueError):
        complete_through_date = None
    observed_at = _utc_timestamp(source.get("observed_at", label.get("source_observed_at")))
    recorded_at = _utc_timestamp(label.get("recorded_at"))
    if (complete_through_date is None or complete_through_date < target_at
            or observed_at is None or observed_at < target_close
            or recorded_at is None or recorded_at < observed_at):
        return "label_maturity_timing_unverified", None, None
    predicted_pct = float(forecast) * 100.0
    actual_pct = (actual_close / anchor_price - 1.0) * 100.0
    if not math.isfinite(predicted_pct) or not math.isfinite(actual_pct):
        return "label_metric_nonfinite", None, None
    return "scored", predicted_pct, actual_pct


class _HorizonAccumulator:
    def __init__(self) -> None:
        self.requested = 0
        self.scored = 0
        self.states: Counter[str] = Counter()
        self.abs_error_sum = 0.0
        self.squared_error_sum = 0.0
        self.zero_abs_sum = 0.0
        self.zero_squared_sum = 0.0
        self.directional = 0
        self.directional_correct = 0

    def add(self, state: str, predicted: float | None, actual: float | None) -> None:
        self.requested += 1
        self.states[state] += 1
        if state != "scored" or predicted is None or actual is None:
            return
        error = predicted - actual
        self.scored += 1
        self.abs_error_sum += abs(error)
        self.squared_error_sum += error * error
        self.zero_abs_sum += abs(actual)
        self.zero_squared_sum += actual * actual
        if predicted != 0 and actual != 0:
            self.directional += 1
            self.directional_correct += int((predicted > 0) == (actual > 0))

    def result(self) -> dict[str, Any]:
        n = self.scored
        total = self.requested
        return {
            "requested_denominator": total,
            "scored_denominator": n,
            "coverage": n / total if total else 0.0,
            "state_counts": dict(sorted(self.states.items())),
            "mae_pp": self.abs_error_sum / n if n else None,
            "rmse_pp": math.sqrt(self.squared_error_sum / n) if n else None,
            "zero_return_baseline_mae_pp": self.zero_abs_sum / n if n else None,
            "zero_return_baseline_rmse_pp": math.sqrt(self.zero_squared_sum / n) if n else None,
            "directional_accuracy_nonzero_only": (self.directional_correct / self.directional
                                                   if self.directional else None),
            "directional_denominator": self.directional,
        }


def _normalize_requested_slots(
    requested_slots: Sequence[Mapping[str, Any]] | None,
) -> tuple[dict[str, set[tuple[str, str]]], str | None, int]:
    if requested_slots is None:
        return {}, None, 0
    if (not isinstance(requested_slots, Sequence)
            or isinstance(requested_slots, (str, bytes, bytearray))
            or not requested_slots or len(requested_slots) > _MAX_REQUESTED_SLOTS):
        raise ArchiveEvaluationError("requested_slot_manifest_invalid")
    grouped: dict[str, set[tuple[str, str]]] = {}
    keys: set[tuple[str, str, str]] = set()
    normalized = []
    for item in requested_slots:
        if (not isinstance(item, Mapping)
                or set(item) != {"model_id", "model_version", "code", "anchor_date"}):
            raise ArchiveEvaluationError("requested_slot_fields_invalid")
        model_id, model_version, code, anchor_date = (
            item.get("model_id"), item.get("model_version"), item.get("code"), item.get("anchor_date"))
        values = (model_id, model_version, code, anchor_date)
        if (any(not isinstance(value, str) or not value or value != value.strip()
                for value in values)):
            raise ArchiveEvaluationError("requested_slot_value_invalid")
        try:
            if date.fromisoformat(anchor_date).isoformat() != anchor_date:
                raise ValueError
        except ValueError as exc:
            raise ArchiveEvaluationError("requested_slot_anchor_date_invalid") from exc
        group_key = _model_group_key(model_id, model_version)
        key = (group_key, code, anchor_date)
        if key in keys:
            raise ArchiveEvaluationError("requested_slot_duplicate")
        keys.add(key)
        grouped.setdefault(group_key, set()).add((code, anchor_date))
        normalized.append({"model_id": model_id, "model_version": model_version,
                           "code": code, "anchor_date": anchor_date})
    normalized.sort(key=lambda row: (row["model_id"], row["model_version"],
                                     row["code"], row["anchor_date"]))
    schedule_bytes = json.dumps(normalized, ensure_ascii=False, sort_keys=True,
                                separators=(",", ":"), allow_nan=False).encode("utf-8")
    return grouped, hashlib.sha256(schedule_bytes).hexdigest(), len(keys)


def _evaluate_archive_repository_with_spool(
    repository: DailyForecastRepository,
    *, requested_slots: Sequence[Mapping[str, Any]] | None = None,
    spool: _ArchiveEvaluationSpool,
) -> dict[str, Any]:
    """Evaluate every archived snapshot without retaining archive-sized row sets.

    Snapshot files are read one at a time. Growing slot/security indexes and
    scored daily rows stay in a bounded-cache temporary SQLite spool; only one
    cross-section is loaded for rank calculation. The before/after inventory
    check aborts if a forecast or label stream changes during evaluation.
    Results are always exploratory because repository hashes are not signatures.
    """
    if not isinstance(repository, DailyForecastRepository):
        raise ArchiveEvaluationError("daily_forecast_repository_required")
    expected_by_group, requested_slots_sha256, requested_slot_count = (
        _normalize_requested_slots(requested_slots))
    root, inventory = _inventory(repository)
    ids = [item[0] for item in inventory]
    before_digest = _archive_digest(repository, ids) if ids else hashlib.sha256(b"").hexdigest()
    groups: dict[str, dict[str, Any]] = {}
    first_generated_at: datetime | None = None
    first_generated_at_text: str | None = None
    invalid_generated_at_count = 0
    decision_cutoff_counts: Counter[str] = Counter()
    evidence_hash_counts = {
        field: {"missing": 0, "malformed": 0, "well_formed": 0}
        for field in ("source_sha256", "feature_sha256", "adjustment_definition_sha256",
                      "input_calendar_sha256", "target_calendar_sha256")
    }
    for forecast_id in ids:
        snapshot = repository.get_snapshot(forecast_id)
        code = snapshot.get("code")
        generated_at = snapshot.get("generated_at")
        model_ref = snapshot.get("model_ref")
        if (not isinstance(code, str) or not code.strip()
                or not isinstance(generated_at, str) or not generated_at.strip()
                or not isinstance(model_ref, Mapping)):
            raise ArchiveEvaluationError("archive_forecast_identity_incomplete")
        generated_stamp = _utc_timestamp(generated_at)
        if generated_stamp is None:
            invalid_generated_at_count += 1
        elif first_generated_at is None or generated_stamp < first_generated_at:
            first_generated_at = generated_stamp
            first_generated_at_text = generated_at
        evidence_ref = snapshot.get("input_evidence_ref")
        cutoff = evidence_ref.get("decision_cutoff") if isinstance(evidence_ref, Mapping) else None
        for field, counts in evidence_hash_counts.items():
            digest = evidence_ref.get(field) if isinstance(evidence_ref, Mapping) else None
            if digest is None:
                counts["missing"] += 1
            elif isinstance(digest, str) and _SHA256_RE.fullmatch(digest):
                counts["well_formed"] += 1
            else:
                counts["malformed"] += 1
        cutoff_stamp = _utc_timestamp(cutoff)
        if cutoff is None:
            decision_cutoff_counts["missing"] += 1
        elif cutoff_stamp is None or generated_stamp is None:
            decision_cutoff_counts["invalid_timestamp"] += 1
        elif cutoff_stamp > generated_stamp:
            decision_cutoff_counts["after_generation"] += 1
        else:
            decision_cutoff_counts["at_or_before_generation"] += 1
        model_id = model_ref.get("model_id")
        # P3 snapshots use formula_version as their versioned model identity;
        # older in-process fixtures may still carry an explicit `version`.
        model_version = model_ref.get("version", model_ref.get("formula_version"))
        if not isinstance(model_id, str) or not model_id.strip() or not isinstance(model_version, str) or not model_version.strip():
            raise ArchiveEvaluationError("archive_model_identity_incomplete")
        model_id = model_id.strip()
        model_version = model_version.strip()
        group_key = _model_group_key(model_id, model_version)
        anchor = snapshot.get("anchor")
        anchor_date = anchor.get("date") if isinstance(anchor, Mapping) else None
        if not isinstance(anchor_date, str):
            raise ArchiveEvaluationError("archive_anchor_date_missing")
        try:
            if date.fromisoformat(anchor_date).isoformat() != anchor_date:
                raise ValueError
        except ValueError as exc:
            raise ArchiveEvaluationError("archive_anchor_date_invalid") from exc
        slot_key = (group_key, code.strip(), anchor_date)
        if requested_slots is not None:
            if group_key not in expected_by_group or (code.strip(), anchor_date) not in expected_by_group[group_key]:
                raise ArchiveEvaluationError("archive_forecast_outside_requested_slots")
            if not spool.add_observed_slot(*slot_key):
                raise ArchiveEvaluationError("archive_duplicate_requested_slot")
        group = groups.setdefault(group_key, {
            "model_id": model_id,
            "model_version": model_version,
            "model_label": f"{model_id} · {model_version}",
            "forecast_count": 0,
            "horizons": {str(h): _HorizonAccumulator() for h in _HORIZONS},
        })
        group["forecast_count"] += 1
        spool.add_security(group_key, code.strip())
        results = snapshot.get("horizon_results")
        if not isinstance(results, list):
            raise ArchiveEvaluationError("archive_horizon_results_missing")
        by_horizon = {
            row.get("horizon_sessions", row.get("target_horizon")): row
            for row in results if isinstance(row, Mapping)
        }
        if set(by_horizon) != set(_HORIZONS) or len(by_horizon) != len(results):
            raise ArchiveEvaluationError("archive_horizon_denominator_invalid")
        label_events = repository.read_label_events(forecast_id)
        status_events = repository.read_status_events(forecast_id)
        for horizon in _HORIZONS:
            state, predicted, actual = _score_state(snapshot, by_horizon[horizon], label_events,
                                                    status_events, horizon)
            group["horizons"][str(horizon)].add(state, predicted, actual)
            if state == "scored" and predicted is not None and actual is not None:
                spool.add_rank_row(
                    group_key, str(horizon), anchor_date, code.strip(), predicted, actual,
                    str(by_horizon[horizon].get("target_date",
                                               by_horizon[horizon].get("target_at"))),
                )

    spool.commit()
    _, after_inventory = _inventory(repository)
    after_digest = _archive_digest(repository, ids) if ids else hashlib.sha256(b"").hexdigest()
    if inventory != after_inventory or before_digest != after_digest:
        raise ArchiveEvaluationError("archive_changed_during_evaluation")
    outputs = []
    all_group_keys = set(groups) | set(expected_by_group)
    for key in sorted(all_group_keys):
        if key in groups:
            group = groups[key]
        else:
            model_id, model_version = _model_group_identity(key)
            group = {
                "model_id": model_id,
                "model_version": model_version,
                "model_label": f"{model_id} · {model_version}",
                "forecast_count": 0,
                "horizons": {str(h): _HorizonAccumulator() for h in _HORIZONS},
            }
        expected_count = len(expected_by_group[key]) if requested_slots is not None else group["forecast_count"]
        seen_count = spool.observed_slot_count(key) if requested_slots is not None else None
        missing_count = (len(expected_by_group[key]) - seen_count
                         if requested_slots is not None else None)
        expected_by_date: dict[str, int] = {}
        if requested_slots is not None:
            for _, anchor_date in expected_by_group[key]:
                expected_by_date[anchor_date] = expected_by_date.get(anchor_date, 0) + 1
        daily_rank_ic: dict[str, list[dict[str, Any]]] = {}
        daily_metric_values: dict[str, dict[str, float]] = {}
        for horizon in _HORIZONS:
            observed_dates = spool.rank_dates(key, str(horizon))
            dates = sorted(set(expected_by_date) | set(observed_dates))
            records: list[dict[str, Any]] = []
            daily_metric_values[str(horizon)] = {}
            for anchor_date in dates:
                rows = spool.rank_rows(key, str(horizon), anchor_date)
                requested_on_date = expected_by_date.get(anchor_date)
                complete = requested_on_date is not None and len(rows) == requested_on_date
                if requested_slots is None:
                    complete = False
                    state = "requested_slot_schedule_not_provided"
                    rank_ic = None
                elif not complete:
                    state = "daily_requested_denominator_incomplete"
                    rank_ic = None
                else:
                    rank_ic, state = _daily_rank_ic(rows)
                record = {
                    "anchor_date": anchor_date,
                    "requested_denominator": requested_on_date,
                    "scored_rows": len(rows),
                    "rank_ic": rank_ic,
                    "state": state,
                }
                records.append(record)
                if rank_ic is not None:
                    daily_metric_values[str(horizon)][anchor_date] = rank_ic
            daily_rank_ic[str(horizon)] = records
        confirmatory_statistics = None
        if requested_slots is not None:
            expected_dates = sorted(expected_by_date)
            confirmatory_statistics = evaluate_confirmatory_daily_rank_ic(
                expected_dates,
                {
                    horizon: {
                        "candidate": daily_metric_values[horizon],
                        # A zero score has no cross-sectional ordering. The
                        # pre-registered primary test is mean daily Rank IC > 0;
                        # zero values here encode that null reference per date.
                        "baseline": {day: 0.0 for day in expected_dates},
                    }
                    for horizon in ("1", "2", "3")
                },
                seed=20261103,
            )
        if missing_count:
            for accumulator in group["horizons"].values():
                for _ in range(missing_count):
                    accumulator.add("forecast_snapshot_missing", None, None)
        outputs.append({
            "model_id": group["model_id"],
            "model_version": group["model_version"],
            "model_label": group["model_label"],
            "forecast_count": group["forecast_count"],
            "requested_forecast_denominator": expected_count,
            "missing_forecast_count": missing_count,
            "sample_security_count": spool.security_count(key),
            "horizons": {h: group["horizons"][h].result() for h in ("1", "2", "3")},
            "daily_rank_ic": daily_rank_ic,
            "confirmatory_statistics": confirmatory_statistics,
        })
    requested_forecast_denominator = requested_slot_count if requested_slots is not None else len(ids)
    missing_forecast_count = (requested_slot_count - spool.observed_slot_count()
                              if requested_slots is not None else None)
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "exploratory_archive_metrics_only",
        "effect_status": "not_confirmed",
        "acceptance_status": "not_accepted",
        "claims_real_lumo_effect": False,
        "source_authenticity_verified": False,
        "confirmation_window_verified": False,
        "repository_root": str(root),
        "requested_forecast_denominator": requested_forecast_denominator,
        "provided_forecast_count": len(ids),
        "first_forecast_generated_at": first_generated_at_text,
        "invalid_forecast_generated_at_count": invalid_generated_at_count,
        "decision_cutoff_counts": dict(sorted(decision_cutoff_counts.items())),
        "evidence_hash_format_counts": evidence_hash_counts,
        "missing_forecast_count": missing_forecast_count,
        "requested_slot_contract_status": (
            "caller_declared" if requested_slots is not None else "not_provided"
        ),
        "requested_slots_sha256": requested_slots_sha256,
        "archive_sha256": before_digest,
        "models": outputs,
    }


def evaluate_archive_repository(
    repository: DailyForecastRepository,
    *, requested_slots: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate an archive using a disposable disk-backed evidence spool."""
    spool = _ArchiveEvaluationSpool()
    try:
        return _evaluate_archive_repository_with_spool(
            repository, requested_slots=requested_slots, spool=spool,
        )
    finally:
        spool.close()
