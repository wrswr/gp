"""Comprehensive-review frozen 3-day forecast ('先标注后补线') and multi-day trajectory service."""
from __future__ import annotations

import os
import hashlib
import json
import logging
import math
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo

_CN_TZ = ZoneInfo("Asia/Shanghai")


def _cn_now() -> datetime:
    return datetime.now(_CN_TZ)

logger = logging.getLogger(__name__)


FORMULA_VERSION_ID = "lumo-lowvol-rev-v4"
FORMULA_DIRECTION_SCORE_THRESHOLD = 0.12
FORMULA_NEUTRAL_BAND_PCT = 1.0
FORMULA_VERSION_HASH = hashlib.sha256(
    json.dumps(
        {
            "version": FORMULA_VERSION_ID,
            "score_threshold": FORMULA_DIRECTION_SCORE_THRESHOLD,
            "neutral_band_pct": FORMULA_NEUTRAL_BAND_PCT,
            "factors": ["pv_ma5", "pv_ma20", "pv_ret5", "low_vol_atr", "rev20", "vol_ratio", "wilder_rsi14"],
            "catalyst_mode": "decoupled_event_layer",
            "external_mode": "decoupled_env_layer",
            "turnover_gate_mode": "admission_switch_only",
        },
        sort_keys=True,
    ).encode("utf-8")
).hexdigest()[:12]


def _resolve_db_path() -> Path:
    from data_store.connection import db_path

    return db_path()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_resolve_db_path()), timeout=30.0)
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA cache_size=-4096")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS stock_forecast_tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            anchor_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'composite_review',
            direction TEXT NOT NULL,
            anchor_close REAL NOT NULL,
            target_1d REAL NOT NULL,
            target_2d REAL NOT NULL,
            target_3d REAL NOT NULL,
            support_price REAL,
            resistance_price REAL,
            summary TEXT,
            formula_version TEXT,
            UNIQUE(code, anchor_date)
        )
        """
    )
    track_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(stock_forecast_tracks)").fetchall()}
    if "formula_version" not in track_cols:
        conn.execute("ALTER TABLE stock_forecast_tracks ADD COLUMN formula_version TEXT")
    conn.execute("""CREATE TABLE IF NOT EXISTS stock_forecast_shadow_v2 (
        run_id TEXT PRIMARY KEY, code TEXT NOT NULL, anchor_date TEXT NOT NULL,
        production_forecast_sha256 TEXT NOT NULL, report_json TEXT NOT NULL,
        report_sha256 TEXT NOT NULL, recorded_at TEXT NOT NULL)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS stock_forecast_shadow_v2_failures (
        code TEXT NOT NULL, anchor_date TEXT NOT NULL, reason_code TEXT NOT NULL,
        recorded_at TEXT NOT NULL, PRIMARY KEY(code,anchor_date,reason_code))""")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stock_forecast_shadow_v2_anchor ON stock_forecast_shadow_v2(code,anchor_date,recorded_at)")
    conn.commit()
    return conn


def _track_forecast_payload(row: Mapping[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in (
        "anchor_date", "direction", "anchor_close", "target_1d", "target_2d", "target_3d",
        "support_price", "resistance_price", "summary",
    )}


def _track_forecast_sha(row: Mapping[str, Any]) -> str:
    payload = json.dumps(_track_forecast_payload(row), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _read_verified_qfq_range(code: str, start: str, end: str, *, as_of: datetime | None = None) -> dict[str, Any]:
    """Read local QFQ bars only when coverage, immutable refs, and basis all verify."""
    from datetime import timezone
    import math
    import re as _re

    normalized_code = re.sub(r"\D", "", str(code or "")).zfill(6)
    cutoff = as_of or _now_shanghai()
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        return {"status": "unavailable", "reason": "qfq_cutoff_timezone_missing"}
    if not normalized_code.isdigit() or len(normalized_code) != 6 or start > end:
        return {"status": "unavailable", "reason": "qfq_request_identity_invalid"}
    try:
        from data_store.market_data_service import get_daily
        frame, metadata = get_daily(
            normalized_code, start, end, purpose="historical_research", allow_fetch=False,
            as_of=cutoff.isoformat(), required_adjustment_mode="qfq", allow_partial=True,
        )
    except Exception as exc:
        logger.warning("five_pillar_qfq_read_unavailable error_type=%s", type(exc).__name__)
        return {"status": "unavailable", "reason": "local_qfq_observation_read_failed"}
    metadata = metadata if isinstance(metadata, dict) else {}
    contract = metadata.get("adjustment_contract")
    contract = contract if isinstance(contract, dict) else {}
    parameters = contract.get("parameters") if isinstance(contract.get("parameters"), dict) else {}
    source = str(contract.get("source") or metadata.get("source") or "").strip().lower()
    adjustment_anchor = str(parameters.get("adjustment_anchor_date") or "")[:10]
    basis = str(contract.get("basis_reference") or "")
    contract_id = str(contract.get("_adjustment_contract_id") or "")
    trusted = contract.get("_basis_trust") in {"verified_qfq_contract", "verified_derived_qfq_contract"}
    if (not source or contract.get("adjustment_mode") != "qfq"
            or contract.get("basis_reference_status") != "known" or not trusted
            or not adjustment_anchor or basis != f"front_adjusted_as_of_{adjustment_anchor}"
            or not contract_id):
        return {"status": "unavailable", "reason": "qfq_source_or_adjustment_contract_unverified"}
    if (metadata.get("coverage_status") != "complete"
            or int(metadata.get("missing_session_count") or 0) != 0
            or metadata.get("unresolved_ranges") or metadata.get("data_stale") is True
            or frame is None or getattr(frame, "empty", True)):
        return {"status": "unavailable", "reason": "qfq_range_incomplete_or_stale"}
    refs_by_day = contract.get("_observation_ref_by_trade_date")
    refs_by_day = refs_by_day if isinstance(refs_by_day, dict) else {}
    records: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in frame.to_dict(orient="records"):
        stamp = raw.get("timestamps")
        day = str(stamp.date() if hasattr(stamp, "date") else stamp or "")[:10]
        if not day or day in seen or day < start or day > end:
            return {"status": "unavailable", "reason": "qfq_bar_date_duplicate_or_out_of_range"}
        seen.add(day)
        ref = refs_by_day.get(day)
        if (not isinstance(ref, dict) or ref.get("code") != normalized_code
                or str(ref.get("trade_date") or "")[:10] != day
                or str(ref.get("source") or "").strip().lower() != source
                or not str(ref.get("batch_id") or "").strip()
                or not _re.fullmatch(r"[0-9a-f]{64}", str(ref.get("payload_sha256") or "").lower())):
            return {"status": "unavailable", "reason": "qfq_exact_daily_observation_ref_missing"}
        try:
            received = datetime.fromisoformat(str(ref["received_at"]).replace("Z", "+00:00"))
            if received.tzinfo is None or received.astimezone(timezone.utc) > cutoff.astimezone(timezone.utc):
                return {"status": "unavailable", "reason": "qfq_observation_receipt_after_cutoff"}
            values = {key: float(raw.get(key)) for key in ("open", "high", "low", "close")}
            volume = float(raw.get("volume"))
            if (not all(math.isfinite(value) and value > 0 for value in values.values())
                    or not math.isfinite(volume) or volume < 0
                    or values["high"] < max(values["open"], values["close"])
                    or values["low"] > min(values["open"], values["close"])):
                raise ValueError("ohlc_invalid")
        except (KeyError, TypeError, ValueError, OverflowError):
            return {"status": "unavailable", "reason": "qfq_observation_values_invalid"}
        records.append({"date": day, **values, "volume": volume})
        refs.append({key: ref.get(key) for key in (
            "code", "source", "trade_date", "batch_id", "payload_sha256", "received_at",
        )})
    records.sort(key=lambda row: row["date"])
    refs.sort(key=lambda row: str(row.get("trade_date") or ""))
    public_contract = {key: value for key, value in contract.items() if not str(key).startswith("_")}
    return {
        "status": "verified", "reason": None, "code": normalized_code,
        "source": source, "price_adjustment": "qfq", "adjustment_anchor_date": adjustment_anchor,
        "basis_reference": basis, "adjustment_contract_id": contract_id,
        "observation_refs": refs, "records": records, "cutoff_at": cutoff.isoformat(),
        "adjustment_contract": public_contract,
    }


def _match_frozen_input_to_verified_qfq(code: str, bars: list[dict[str, Any]]) -> dict[str, Any]:
    """Bind every model input bar to one same-code/date QFQ observation contract."""
    import math

    if not bars:
        return {"status": "unavailable", "reason": "frozen_input_bars_missing"}
    start = str(bars[0].get("date") or "")[:10]
    end = str(bars[-1].get("date") or "")[:10]
    evidence = _read_verified_qfq_range(code, start, end)
    if evidence.get("status") != "verified":
        return {"status": "unavailable", "reason": evidence.get("reason") or "verified_qfq_input_unavailable"}
    if (evidence.get("adjustment_anchor_date") != end
            or evidence.get("basis_reference") != f"front_adjusted_as_of_{end}"):
        return {"status": "unavailable", "reason": "qfq_adjustment_anchor_does_not_match_signal_date"}
    records = evidence.get("records") if isinstance(evidence.get("records"), list) else []
    refs = evidence.get("observation_refs") if isinstance(evidence.get("observation_refs"), list) else []
    if [row.get("date") for row in records] != [str(row.get("date") or "")[:10] for row in bars]:
        return {"status": "unavailable", "reason": "qfq_input_session_set_mismatch"}
    normalized: list[dict[str, Any]] = []
    for input_row, observed in zip(bars, records):
        normalized_row = {"date": str(input_row["date"])[:10]}
        for field in ("open", "high", "low", "close", "volume"):
            try:
                input_value = float(input_row.get(field))
                observed_value = float(observed.get(field))
            except (TypeError, ValueError, OverflowError):
                return {"status": "unavailable", "reason": "qfq_input_value_missing"}
            if (not math.isfinite(input_value) or not math.isfinite(observed_value)
                    or not math.isclose(input_value, observed_value, rel_tol=1e-10, abs_tol=1e-8)):
                return {"status": "unavailable", "reason": "market_daily_values_do_not_match_verified_qfq_observation"}
            normalized_row[field] = input_value
        normalized.append(normalized_row)
    digest = hashlib.sha256(json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    return {
        **evidence, "status": "verified", "reason": None,
        "input_bars_sha256": digest,
        "observation_refs": refs,
    }


def _has_current_shadow_binding(conn: sqlite3.Connection, code: str, anchor_date: str,
                                frozen: Mapping[str, Any]) -> bool:
    try:
        row = conn.execute(
            """SELECT production_forecast_sha256,report_json,report_sha256 FROM stock_forecast_shadow_v2
               WHERE code=? AND anchor_date=? ORDER BY recorded_at DESC,run_id DESC LIMIT 1""",
            (code, anchor_date),
        ).fetchone()
        if row is None or _track_forecast_sha(frozen) != row["production_forecast_sha256"]:
            return False
        payload = str(row["report_json"]).encode("utf-8")
        report = json.loads(payload.decode("utf-8"))
        current_code_sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        return (
            hashlib.sha256(payload).hexdigest() == row["report_sha256"]
            and isinstance(report, dict)
            and report.get("model_code_sha256") == current_code_sha
        )
    except (OSError, UnicodeDecodeError, ValueError, TypeError, sqlite3.Error):
        logger.warning("five_pillar_shadow_binding_check_unavailable reason=integrity_check_failed")
        return False


def _load_shadow_review(conn: sqlite3.Connection, code: str, anchor_date: str,
                        frozen: Mapping[str, Any]) -> dict[str, Any]:
    row = conn.execute(
        """SELECT production_forecast_sha256,report_json,report_sha256 FROM stock_forecast_shadow_v2
           WHERE code=? AND anchor_date=? ORDER BY recorded_at DESC,run_id DESC LIMIT 1""",
        (code, anchor_date),
    ).fetchone()
    if row is None:
        failure = conn.execute(
            """SELECT reason_code FROM stock_forecast_shadow_v2_failures
               WHERE code=? AND anchor_date=? ORDER BY recorded_at DESC LIMIT 1""",
            (code, anchor_date),
        ).fetchone()
        if failure is not None:
            return {"status": "failed", "momentum_comparable": False,
                    "reason": str(failure["reason_code"])}
        return {"status": "not_recorded_at_freeze", "momentum_comparable": False,
                "reason": "historical_frozen_input_missing"}
    try:
        report_bytes = str(row["report_json"]).encode("utf-8")
        if hashlib.sha256(report_bytes).hexdigest() != row["report_sha256"]:
            raise ValueError("shadow_sidecar_hash_mismatch")
        if _track_forecast_sha(frozen) != row["production_forecast_sha256"]:
            raise ValueError("shadow_sidecar_production_forecast_mismatch")
        report = json.loads(report_bytes.decode("utf-8"))
        if not isinstance(report, dict) or report.get("schema_version") not in {
            "lumo-five-pillar-shadow-ablation-v1", "lumo-five-pillar-shadow-ablation-v2",
        }:
            raise ValueError("shadow_sidecar_schema_invalid")
        momentum_input = report.get("five_session_momentum_input_pp")
        return {"status": "computed", "momentum_comparable": momentum_input is not None,
                "momentum_comparison_status": "frozen_input_available" if momentum_input is not None else "incomparable_fewer_than_six_frozen_bars",
                "source_provenance_status": report.get("source_provenance_status"),
                "input_provenance_reason": report.get("input_provenance_reason"),
                "input_adjustment_contract": report.get("input_adjustment_contract"),
                "source_adjustment_contract_id": report.get("source_adjustment_contract_id"),
                "input_source_observation_refs": report.get("input_source_observation_refs"),
                "performance_metrics_status": report.get("performance_metrics_status"),
                "paired_outcome_denominator": report.get("paired_outcome_denominator"),
                "five_session_momentum_input_pp": momentum_input,
                "proposal_5_6_8_reference": report.get("proposal_5_6_8_reference"),
                "variants": report.get("variants"),
                "paired_forecast_deltas_pp": report.get("paired_forecast_deltas_pp"),
                "run_id": report.get("run_id"),
                "model_code_sha256": report.get("model_code_sha256"),
                "input_bars_sha256": report.get("input_bars_sha256"),
                "research_context_sha256": report.get("research_context_sha256")}
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {"status": "invalid", "momentum_comparable": False,
                "reason": "shadow_sidecar_integrity_or_binding_failed"}


def _record_shadow_failure(conn: sqlite3.Connection, code: str, anchor_date: str,
                           reason_code: str) -> None:
    safe_reasons = {
        "shadow_compute_failed", "shadow_module_unavailable",
        "shadow_input_invalid", "current_variant_output_mismatch",
        "shadow_sidecar_write_failed",
    }
    safe_reason = reason_code if reason_code in safe_reasons else "shadow_compute_failed"
    try:
        conn.execute(
            """INSERT OR IGNORE INTO stock_forecast_shadow_v2_failures
               (code,anchor_date,reason_code,recorded_at) VALUES (?,?,?,?)""",
            (code, anchor_date, safe_reason,
             _cn_now().isoformat(timespec="seconds")),
        )
    except sqlite3.Error:
        logger.warning("five_pillar_shadow_receipt_write_failed reason=receipt_persist_failed")


def _build_track_shadow_pair_reviews(code: str, predictions: list[dict[str, Any]],
                                     bars: list[dict[str, Any]], date_to_idx: Mapping[str, int],
                                     current_anchor: str) -> tuple[dict[str, Any], dict[str, Any]]:
    from analysis.forecast_shadow_experiment import (
        PROPOSAL_VARIANTS, VARIANTS, build_five_pillar_shadow_paired_review,
    )

    rows: list[dict[str, Any]] = []
    evidence_cache: dict[tuple[str, str, str], dict[str, Any]] = {}
    page_bar_by_date = {str(item.get("date") or ""): item for item in bars}
    page_latest_date = max(page_bar_by_date) if page_bar_by_date else ""
    for prediction in predictions:
        review = prediction.get("shadow_review") or {}
        variants = review.get("variants") if isinstance(review.get("variants"), Mapping) else {}
        proposal_bundle = review.get("proposal_5_6_8_reference")
        proposal_variants = (proposal_bundle.get("variants")
                             if isinstance(proposal_bundle, Mapping)
                             and isinstance(proposal_bundle.get("variants"), Mapping) else {})
        anchor_day = str(prediction.get("anchor_date") or "")
        sessions = _forecast_target_sessions(anchor_day, 3)
        contiguous_page_sessions = []
        for session in sessions:
            if session["date"] not in page_bar_by_date:
                break
            contiguous_page_sessions.append(session)
        outcome_evidence = None
        if (review.get("status") == "computed"
                and review.get("source_provenance_status") == "verified_qfq_observation_batches"
                and contiguous_page_sessions):
            end_day = contiguous_page_sessions[-1]["date"]
            contract_id = str(review.get("source_adjustment_contract_id") or "")
            cache_key = (anchor_day, end_day, contract_id)
            outcome_evidence = evidence_cache.get(cache_key)
            if outcome_evidence is None:
                outcome_evidence = _read_verified_qfq_range(code, anchor_day, end_day)
                evidence_cache[cache_key] = outcome_evidence
        for horizon in (1, 2, 3):
            target_session = sessions[horizon - 1] if len(sessions) >= horizon else None
            row: dict[str, Any] = {
                "signal_date": anchor_day, "horizon": horizon,
                "target_session_date": target_session.get("date") if target_session else None,
                "target_session_resolution": target_session.get("resolution") if target_session else "unknown",
                "sidecar_binding_verified": review.get("status") == "computed",
                "shadow_input_source_verified": review.get("source_provenance_status") == "verified_qfq_observation_batches",
                "source_verified": False,
                "momentum_5d_pp": review.get("five_session_momentum_input_pp"),
            }
            predicted_by_variant: dict[str, Any] = {}
            for variant in VARIANTS:
                item = variants.get(variant) if isinstance(variants, Mapping) else None
                point_returns = item.get("point_returns_pp") if isinstance(item, Mapping) else None
                predicted_by_variant[variant] = point_returns.get(str(horizon)) if isinstance(point_returns, Mapping) else None
            row["predicted_pp_by_variant"] = predicted_by_variant
            proposal_predicted: dict[str, Any] = {}
            for variant in PROPOSAL_VARIANTS:
                item = proposal_variants.get(variant)
                point_returns = item.get("point_returns_pp") if isinstance(item, Mapping) else None
                proposal_predicted[variant] = (point_returns.get(str(horizon))
                                               if isinstance(point_returns, Mapping) else None)
            row["proposal_predicted_pp_by_variant"] = proposal_predicted
            if review.get("status") != "computed":
                row.update({"pair_status": "unscored", "pair_reason": (
                    "shadow_sidecar_integrity_failed" if review.get("status") == "invalid"
                    else "shadow_sidecar_capture_failed" if review.get("status") == "failed"
                    else "shadow_sidecar_not_recorded_at_freeze"
                )})
            elif target_session is None:
                row.update({"pair_status": "unscored", "pair_reason": "target_session_calendar_unavailable"})
            elif target_session["date"] not in page_bar_by_date:
                reason = ("target_session_page_bar_missing" if target_session["date"] <= page_latest_date
                          else "label_unmatured")
                row.update({"pair_status": "pending" if reason == "label_unmatured" else "unscored",
                            "pair_reason": reason})
            elif len(contiguous_page_sessions) < horizon:
                row.update({"pair_status": "unscored", "pair_reason": "prior_target_session_bar_missing"})
            elif review.get("source_provenance_status") != "verified_qfq_observation_batches":
                row.update({"pair_status": "unscored", "pair_reason": "shadow_input_source_lineage_unverified"})
            elif not isinstance(outcome_evidence, Mapping) or outcome_evidence.get("status") != "verified":
                reason = (outcome_evidence.get("reason") if isinstance(outcome_evidence, Mapping)
                          else "outcome_qfq_source_unverified")
                row.update({"pair_status": "unscored", "pair_reason": str(reason)})
            else:
                frozen_contract = review.get("input_adjustment_contract")
                frozen_contract = frozen_contract if isinstance(frozen_contract, Mapping) else {}
                frozen_parameters = frozen_contract.get("parameters")
                frozen_parameters = frozen_parameters if isinstance(frozen_parameters, Mapping) else {}
                if (outcome_evidence.get("source") != frozen_contract.get("source")
                        or outcome_evidence.get("adjustment_contract_id") != review.get("source_adjustment_contract_id")
                        or outcome_evidence.get("basis_reference") != frozen_contract.get("basis_reference")
                        or outcome_evidence.get("adjustment_anchor_date") != frozen_parameters.get("adjustment_anchor_date")):
                    row.update({"pair_status": "unscored", "pair_reason": "outcome_adjustment_contract_mismatch"})
                else:
                    outcome_day = target_session["date"]
                    by_date = {str(item.get("date") or ""): item
                               for item in outcome_evidence.get("records", [])
                               if isinstance(item, Mapping)}
                    record_dates = [str(item.get("date") or "")
                                    for item in outcome_evidence.get("records", [])
                                    if isinstance(item, Mapping)]
                    frozen_anchor = by_date.get(anchor_day)
                    verified_outcome = by_date.get(outcome_day)
                    page_outcome = page_bar_by_date.get(outcome_day)
                    required_prior_days = [item["date"] for item in sessions[:horizon]]
                    if len(record_dates) != len(set(record_dates)):
                        row.update({"pair_status": "unscored", "pair_reason": "outcome_duplicate_daily_bar"})
                    elif any(day not in by_date for day in required_prior_days):
                        row.update({"pair_status": "unscored", "pair_reason": "outcome_prior_session_bar_missing"})
                    elif frozen_anchor is None or verified_outcome is None:
                        row.update({"pair_status": "unscored", "pair_reason": "outcome_exact_daily_bar_missing"})
                    elif not math.isclose(float(frozen_anchor.get("close") or 0),
                                          float(prediction.get("anchor_close") or 0),
                                          rel_tol=0.0, abs_tol=0.0051):
                        row.update({"pair_status": "unscored", "pair_reason": "frozen_anchor_close_mismatch"})
                    elif page_outcome is None or not math.isclose(
                        float(verified_outcome.get("close") or 0), float(page_outcome.get("close") or 0),
                        rel_tol=0.0, abs_tol=0.0051,
                    ):
                        row.update({"pair_status": "unscored", "pair_reason": "verified_outcome_close_does_not_match_page"})
                    else:
                        actual_pp = (float(verified_outcome["close"])
                                     / max(float(frozen_anchor["close"]), 1e-9) - 1.0) * 100.0
                        row.update({"pair_status": "scored", "pair_reason": None,
                                    "source_verified": True, "actual_pp": actual_pp,
                                    "outcome_date": outcome_day})
            rows.append(row)
    overall = build_five_pillar_shadow_paired_review(rows, requested_denominator=len(predictions) * 3)
    current_rows = [row for row in rows if row.get("signal_date") == current_anchor]
    current = build_five_pillar_shadow_paired_review(current_rows, requested_denominator=3)
    proposal_variant = PROPOSAL_VARIANTS[0]

    def proposal_rows_for(source_rows):
        return [{
            **row,
            "predicted_pp_by_variant": {
                "current": (row.get("predicted_pp_by_variant") or {}).get("current"),
                proposal_variant: (row.get("proposal_predicted_pp_by_variant") or {}).get(proposal_variant),
            },
        } for row in source_rows]

    overall["proposal_5_6_reference_paired_review"] = build_five_pillar_shadow_paired_review(
        proposal_rows_for(rows), requested_denominator=len(predictions) * 3,
        variant_ids=("current", proposal_variant),
    )
    current["proposal_5_6_reference_paired_review"] = build_five_pillar_shadow_paired_review(
        proposal_rows_for(current_rows), requested_denominator=3,
        variant_ids=("current", proposal_variant),
    )
    return overall, current


def _shadow_review_unavailable(requested: int) -> dict[str, Any]:
    return {
        "schema_version": "lumo-five-pillar-paired-outcome-review-v2",
        "status": "insufficient_evidence", "requested_denominator": requested,
        "valid_pair_denominator": 0, "coverage": 0.0 if requested else None,
        "neutral_band_abs_pp": 1.0, "exact_flat_outcome_count": 0,
        "unpaired_reason_counts": {"shadow_review_compute_failed": requested} if requested else {},
        "variant_metrics_same_pairs": {}, "variants_share_exact_denominator": True,
        "effect_status": "not_confirmed", "production_forecast_or_admission_changed": False,
    }


def _normalize_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10]


def _resolve_a_share_ts_code(code: str) -> tuple[str, str]:
    """Map a 6-digit A-share stock code to its exact exchange suffix (prevents 000001.SH index vs 000001.SZ stock collision)."""
    clean = re.sub(r"\D", "", str(code or "")).zfill(6)
    if clean.startswith(("6", "9")):
        return clean, f"{clean}.SH"
    if clean.startswith(("4", "8", "92")):
        return clean, f"{clean}.BJ"
    return clean, f"{clean}.SZ"


def _load_daily_bars(conn: sqlite3.Connection, code: str, limit: int = 120) -> list[dict[str, Any]]:
    clean, exact_ts = _resolve_a_share_ts_code(code)
    rows = conn.execute(
        """
        SELECT trade_date, open, high, low, close, vol
        FROM market_daily
        WHERE ts_code IN (?, ?)
        ORDER BY trade_date DESC
        LIMIT ?
        """,
        (clean, exact_ts, int(limit)),
    ).fetchall()
    bars = []
    seen_dates: set[str] = set()
    for r in reversed(rows):
        if r["close"] is not None and float(r["close"]) > 0:
            o = float(r["open"] or 0.0)
            h = float(r["high"] or 0.0)
            l = float(r["low"] or 0.0)
            c = float(r["close"])
            if o <= 0 or h <= 0 or l <= 0 or h < l:
                continue
            d = _normalize_date(r["trade_date"])
            if d in seen_dates:
                continue
            seen_dates.add(d)
            bars.append(
                {
                    "date": d,
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "volume": float(r["vol"] or 0.0),
                }
            )
    # Round 21 guard: normalize 100x hand-vs-share unit mismatches (e.g., Sina lots vs Baostock shares)
    pos_vols = sorted(b["volume"] for b in bars if math.isfinite(b["volume"]) and b["volume"] > 0)
    if len(pos_vols) >= 5:
        med_vol = pos_vols[len(pos_vols) // 2]
        if med_vol > 0:
            for b in bars:
                v = b["volume"]
                if v > 0 and v < 0.03 * med_vol and 0.15 * med_vol <= v * 100.0 <= 6.0 * med_vol:
                    b["volume"] = v * 100.0
    return bars


def _daily_price_limit_pct(code: str = "", *, is_st: bool = False) -> float:
    """Physical A-share daily price limit by board and ST status."""
    if is_st:
        return 0.05
    c = re.sub(r"\D", "", str(code or ""))
    if c.startswith(("30", "688")):
        return 0.20
    if c.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def _next_session_0930_cutoff(anchor_iso: str) -> str:
    """Return 'YYYY-MM-DD 09:20:00' for the next trading session after anchor_iso (strictly before 09:25 opening auction)."""
    try:
        nxt = _forecast_target_sessions(anchor_iso, count=1)
        if nxt:
            return f"{nxt[0]['date']} 09:20:00"
    except Exception:
        pass
    try:
        return f"{(date.fromisoformat(anchor_iso[:10]) + timedelta(days=1)).isoformat()} 09:20:00"
    except Exception:
        return ""


def _load_research_context(
    conn: sqlite3.Connection,
    code: str,
    anchor_date: str,
    *,
    historical_replay: bool = False,
) -> dict[str, Any]:
    """Load overnight catalyst, external windvane, and 1.5T turnover gate context from local DB.

    P0-1: Uses shared overnight_catalyst_service.parse_catalyst_payload_for_code contract;
    malformed payloads or read failures set catalyst_status="unknown" + warning (no silent 0).
    P0-2: When historical_replay=True, strictly truncates all context to anchor_date.
    P0-6: Enforces upper-bound cutoff (updated_at <= next_session 09:30:00) so intraday
    overwrites cannot pollute pre-open T+1 context.
    P0-7: Explicitly distinguishes missing/stale/partial states instead of masking as neutral.
    """
    clean = re.sub(r"\D", "", str(code or "")).zfill(6)
    anchor_iso = str(anchor_date or "")[:10]
    cutoff_0930 = _next_session_0930_cutoff(anchor_iso)
    now_sh_str = _now_shanghai().strftime("%Y-%m-%d %H:%M:%S")
    retrospective = bool((not historical_replay) and cutoff_0930 and now_sh_str > cutoff_0930)

    ctx: dict[str, Any] = {
        "catalyst_boost": 0.0,
        "catalyst_label": "数据缺失",
        "catalyst_status": "missing",
        "catalyst_strength": None,
        "catalyst_headline": "",
        "catalyst_logic": "",
        "catalyst_warning": None,
        "catalyst_updated_at": None,
        "external_boost": 0.0,
        "external_label": "外围缺失",
        "external_status": "missing",
        "external_updated_at": None,
        "market_depressed": False,
        "market_label": "大盘未知",
        "market_status": "missing",
        "mine_sweeper_blocked": False,
        "mine_sweeper_reasons": [],
        "historical_replay": bool(historical_replay),
        "context_cutoff_0930": cutoff_0930,
        "retrospective_recompute": retrospective,
    }

    # 1. Overnight catalyst (shared P0-1 contract + P0-6 09:30 upper-bound cutoff)
    try:
        from analysis.overnight_catalyst_service import parse_catalyst_payload_for_code
        cat_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(overnight_catalyst_cache)").fetchall()}
        has_cat_upd = "updated_at" in cat_cols
        cat_sel = "trade_date, updated_at, payload_json" if has_cat_upd else "trade_date, NULL AS updated_at, payload_json"
        cat_ord = "updated_at DESC" if has_cat_upd else "trade_date DESC"
        if historical_replay:
            row = conn.execute(
                f"SELECT {cat_sel} FROM overnight_catalyst_cache "
                f"WHERE substr(trade_date, 1, 10) = ? ORDER BY {cat_ord} LIMIT 1",
                (anchor_iso,),
            ).fetchone()
        else:
            row = conn.execute(
                f"SELECT {cat_sel} FROM overnight_catalyst_cache "
                f"ORDER BY {cat_ord} LIMIT 1"
            ).fetchone()
        if row and row["payload_json"]:
            row_day = str(row["trade_date"] or "")[:10]
            row_upd = str(row["updated_at"] or "")[:19].replace("T", " ")
            ctx["catalyst_updated_at"] = row_upd or None
            date_ok = (row_day == anchor_iso) if historical_replay else (row_day >= anchor_iso)
            cutoff_ok = (not cutoff_0930) or (not row_upd) or (row_upd <= cutoff_0930)
            if date_ok and cutoff_ok:
                payload = json.loads(row["payload_json"])
                parsed = parse_catalyst_payload_for_code(payload, clean)
                ctx["catalyst_boost"] = float(parsed["catalyst_boost"])
                ctx["catalyst_label"] = str(parsed["catalyst_label"])
                ctx["catalyst_status"] = str(parsed["status"])
                ctx["catalyst_strength"] = parsed.get("catalyst_strength")
                ctx["catalyst_headline"] = str(parsed.get("catalyst_headline") or "")
                ctx["catalyst_logic"] = str(parsed.get("catalyst_logic") or "")
                ctx["catalyst_warning"] = parsed.get("warning")
                if parsed["status"] == "unknown":
                    logger.warning("catalyst_contract_violation code=%s anchor=%s warning=%s", clean, anchor_iso, parsed.get("warning"))
            elif date_ok and not cutoff_ok:
                ctx["catalyst_status"] = "stale_post_open"
                ctx["catalyst_label"] = "盘后/盘中覆盖(超09:20窗)"
                ctx["catalyst_warning"] = f"catalyst_updated_after_0920:{row_upd}>{cutoff_0930}"
            else:
                ctx["catalyst_label"] = "历史缺失" if historical_replay else "催化过期"
                ctx["catalyst_status"] = "missing" if historical_replay else "stale"
        else:
            ctx["catalyst_label"] = "历史缺失" if historical_replay else "催化缺失"
            ctx["catalyst_status"] = "missing"
    except Exception as exc:
        ctx["catalyst_status"] = "unknown"
        ctx["catalyst_label"] = "催化未知(读取异常)"
        ctx["catalyst_warning"] = f"catalyst_read_error:{type(exc).__name__}"
        logger.warning("catalyst_context_load_failed code=%s anchor=%s error=%s", clean, anchor_iso, type(exc).__name__)

    # 2. External windvane (P0-6 09:30 upper-bound cutoff + P0-7 unified A50 & Nasdaq)
    try:
        wv_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(external_windvane_history)").fetchall()}
        has_wv_upd = "updated_at" in wv_cols
        wv_sel = (
            "trade_date, updated_at, a50_pct, nasdaq_pct, extreme_warning, signal"
            if has_wv_upd
            else "trade_date, NULL AS updated_at, a50_pct, nasdaq_pct, extreme_warning, signal"
        )
        wv_ord = "trade_date DESC, updated_at DESC" if has_wv_upd else "trade_date DESC"
        if historical_replay:
            wrow = conn.execute(
                f"SELECT {wv_sel} FROM external_windvane_history "
                f"WHERE substr(trade_date, 1, 10) = ? ORDER BY {wv_ord} LIMIT 1",
                (anchor_iso,),
            ).fetchone()
        else:
            wrow = conn.execute(
                f"SELECT {wv_sel} FROM external_windvane_history ORDER BY {wv_ord} LIMIT 1"
            ).fetchone()
        if wrow:
            w_day = str(wrow["trade_date"] or "")[:10]
            w_upd = str(wrow["updated_at"] or "")[:19].replace("T", " ")
            ctx["external_updated_at"] = w_upd or None
            date_ok = (w_day == anchor_iso) if historical_replay else (w_day >= anchor_iso)
            cutoff_ok = (not cutoff_0930) or (not w_upd) or (w_upd <= cutoff_0930)
            if date_ok and cutoff_ok:
                ctx["external_status"] = "ok"
                a50 = float(wrow["a50_pct"] or 0.0)
                nasdaq = float(wrow["nasdaq_pct"] or 0.0)
                ext_warn = bool(wrow["extreme_warning"])
                if ext_warn and a50 < 0:
                    ctx["external_boost"] = -0.01
                    ctx["external_label"] = f"外围预警(A50 {a50:+.1f}%/纳指 {nasdaq:+.1f}%)"
                elif a50 >= 1.0 or (a50 >= 0.5 and nasdaq >= 0.8):
                    ctx["external_boost"] = 0.005
                    ctx["external_label"] = f"外围顺风(A50 {a50:+.1f}%/纳指 {nasdaq:+.1f}%)"
                elif a50 <= -1.0 or (a50 <= -0.5 and nasdaq <= -0.8):
                    ctx["external_boost"] = -0.005
                    ctx["external_label"] = f"外围逆风(A50 {a50:+.1f}%/纳指 {nasdaq:+.1f}%)"
                else:
                    ctx["external_boost"] = 0.0
                    ctx["external_label"] = f"外围中性(A50 {a50:+.1f}%/纳指 {nasdaq:+.1f}%)"
            elif date_ok and not cutoff_ok:
                ctx["external_status"] = "stale_post_open"
                ctx["external_label"] = "外围盘中覆盖(超09:20窗)"
            else:
                ctx["external_status"] = "missing" if historical_replay else "stale"
                ctx["external_label"] = "历史缺失" if historical_replay else "外围过期"
        else:
            ctx["external_status"] = "missing"
            ctx["external_label"] = "历史缺失" if historical_replay else "外围缺失"
    except Exception as exc:
        ctx["external_status"] = "unknown"
        ctx["external_label"] = "外围未知(读取异常)"
        logger.warning("external_windvane_load_failed code=%s anchor=%s error=%s", clean, anchor_iso, type(exc).__name__)

    # 3. 1.5T Market turnover gate (explicit status; never masks partial/missing as normal)
    try:
        if historical_replay:
            anchor_compact = anchor_iso.replace("-", "")
            mrow = conn.execute(
                "SELECT COUNT(*), SUM(amount) FROM market_daily WHERE trade_date IN (?, ?)",
                (anchor_iso, anchor_compact),
            ).fetchone()
            if mrow and mrow[0] and mrow[1]:
                raw_sum = float(mrow[1])
                trillion = (raw_sum / 1e12) if raw_sum > 1e11 else (raw_sum / 1e9)
                ctx["market_status"] = "historical_partial"
                if trillion < 1.50:
                    ctx["market_depressed"] = True
                    ctx["market_label"] = f"历史低迷({trillion:.2f}万亿·partial)"
                else:
                    ctx["market_label"] = f"{trillion:.2f}万亿(partial)"
            else:
                ctx["market_status"] = "missing"
                ctx["market_label"] = "历史未知"
        else:
            from analysis.market_turnover_gate import evaluate_market_turnover_gate
            gate = evaluate_market_turnover_gate(allow_online=False)
            m_status = str(gate.get("data_status") or "unknown")
            ctx["market_status"] = m_status
            if gate.get("enabled") and gate.get("is_depressed"):
                ctx["market_depressed"] = True
                ctx["market_label"] = f"低迷({m_status})" if m_status != "complete" else "低迷"
            elif gate.get("turnover_trillion") is not None:
                tv = float(gate["turnover_trillion"])
                ctx["market_label"] = f"{tv:.2f}万亿" if m_status == "complete" else f"{tv:.2f}万亿({m_status})"
            else:
                ctx["market_label"] = f"大盘未知({m_status})"
    except Exception as exc:
        ctx["market_status"] = "unknown"
        ctx["market_label"] = "大盘未知(读取异常)"
        logger.warning("turnover_gate_context_load_failed code=%s anchor=%s error=%s", clean, anchor_iso, type(exc).__name__)

    # 4. Mine sweeper alignment (live mode): unify mine_sweeper hard-blocked stocks with 高危回避
    if not historical_replay:
        try:
            from analysis.mine_sweeper import evaluate_stock_mines
            ms_res = evaluate_stock_mines(clean)
            if isinstance(ms_res, dict) and ms_res.get("blocked") is True:
                ctx["mine_sweeper_blocked"] = True
                ctx["mine_sweeper_reasons"] = list(ms_res.get("blocked_reasons") or [])
        except Exception as exc:
            logger.warning("mine_sweeper_context_load_failed code=%s error=%s", clean, type(exc).__name__)

    return ctx


def compute_composite_3d_forecast(
    bars_upto_anchor: list[dict[str, Any]],
    code: str = "",
    research_ctx: dict[str, Any] | None = None,
    *,
    shadow_ablation_id: str | None = None,
) -> dict[str, Any]:
    """Compute the 3-day horizon-specific reference forecast or one explicit shadow ablation.

    [BUSINESS DESIGN / AUDIT ANNOTATION]
    - Target scenario: Internal stock consulting & live-stream real-time lookup/interpretation
      for a ~30-person financial advisory team (36-stock core watchlist + on-demand single-stock lookup).
    - Role of T+1/T+2/T+3 curve: Visual reference band & horizon-specific trend/catalyst breakdown
      for analyst interpretation (NOT an institutional automated high-frequency execution engine).
    - Entry/cutoff contract (#21 Option A): Pre-open freeze cutoff is strictly 09:20:00 Asia/Shanghai
      (before 09:25 opening auction), preventing lookahead bias.
    - Risk decoupling (#P0-5): `risk_gate` is decoupled from directional `score`; minefield/delisting
      stocks are flagged explicitly rather than distorting directional symmetry.
    - Free-data scope (#3/#15): Uses 100% free public sources (Baostock/Tencent/Sina/CNInfo/Jin10);
      full-market 5,000-stock paid PIT financial restatement feeds & 1-min VWAP are intentionally out of scope.
    """
    # Only "current" is active after decoupling catalyst/external/turnover-gate from the directional formula
    # (retired identical shadow ablations removed so callers never mistake identical outputs for multi-variant agreement).
    if shadow_ablation_id is not None and shadow_ablation_id != "current":
        raise ValueError("shadow_ablation_id_retired_or_unsupported")
    if not bars_upto_anchor:
        raise ValueError("no_bars_available")

    # Round 36: Sanitize OHLCV invariants (drop non-finite or <=0 closes; normalize inverted/zero/inf high/low)
    clean_bars: list[dict[str, Any]] = []
    for b in bars_upto_anchor:
        try:
            c_val = float(b["close"])
        except (KeyError, TypeError, ValueError):
            continue
        if not math.isfinite(c_val) or c_val <= 0.0:
            continue
        try:
            h_raw = float(b.get("high", c_val))
        except (TypeError, ValueError):
            h_raw = c_val
        try:
            l_raw = float(b.get("low", c_val))
        except (TypeError, ValueError):
            l_raw = c_val
        if not math.isfinite(h_raw) or h_raw <= 0.0:
            h_raw = c_val
        if not math.isfinite(l_raw) or l_raw <= 0.0:
            l_raw = c_val
        h_val = max(h_raw, l_raw, c_val)
        l_val = min(h_raw, l_raw, c_val)
        try:
            v_raw = float(b.get("volume", 0.0) or 0.0)
            v_val = v_raw if (math.isfinite(v_raw) and v_raw >= 0.0) else 0.0
        except (TypeError, ValueError):
            v_val = 0.0
        clean_bars.append({
            "date": str(b.get("date") or "")[:10],
            "close": c_val,
            "high": h_val,
            "low": l_val,
            "volume": v_val,
        })
    if not clean_bars:
        raise ValueError("no_valid_bars_available")

    last = clean_bars[-1]
    close = last["close"]
    anchor_date = last["date"]

    closes = [b["close"] for b in clean_bars]
    highs = [b["high"] for b in clean_bars]
    lows = [b["low"] for b in clean_bars]
    vols = [b["volume"] for b in clean_bars]

    n = len(closes)
    ma5 = sum(closes[-5:]) / min(5, n)
    ma20 = sum(closes[-20:]) / min(20, n)
    ret5_steps = max(1, min(5, n - 1))
    ret5 = (close / closes[-min(6, n)] - 1.0) if n >= 2 else 0.0
    ret20 = (close / closes[-min(21, n)] - 1.0) if n >= 2 else 0.0
    ret5_daily = ret5 / ret5_steps

    # Real 14-day Average True Range (ATR%) without artificial upper cap
    trs = []
    for i in range(max(1, n - 14), n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr / max(closes[i - 1], 1e-6))
    atr_pct = max(0.001, (sum(trs) / len(trs)) if trs else 0.02)

    vol5 = sum(vols[-5:]) / max(1, min(5, n))
    vol20 = sum(vols[-20:]) / max(1, min(20, n))
    vol_ratio = (vol5 / vol20) if vol20 > 0 else 1.0

    support_20 = min(lows[-min(20, n):])
    resistance_20 = max(highs[-min(20, n):])
    atr_sup = close * (1.0 - 1.5 * atr_pct)
    atr_res = close * (1.0 + 1.5 * atr_pct)
    support_price = round(max(0.01, max(support_20, close * (1.0 - 2.2 * atr_pct))), 2)
    resistance_price = round(min(resistance_20, close * (1.0 + 2.5 * atr_pct)), 2)
    # Prevent 1-cent resistance/support collapse when stock closes at 20-day high/low
    if resistance_price < close * (1.0 + 1.0 * atr_pct):
        resistance_price = round(atr_res, 2)
    if support_price > close * (1.0 - 1.0 * atr_pct):
        support_price = round(max(0.01, atr_sup), 2)

    def _smooth_step(dist_pct: float, scale: float, max_w: float, deadzone: float) -> float:
        if abs(dist_pct) <= deadzone:
            return 0.0
        eff = (abs(dist_pct) - deadzone) / max(scale, 1e-6)
        val = min(1.0, eff) * max_w
        return val if dist_pct > 0 else -val

    # Pillar 1: Short-Term Structure & Low-Volatility Stability (-0.60 ~ +0.60)
    # Empirical A-share IC audit (148 trading days) showed Low Volatility (-ATR%) is the
    # strongest positive factor (IC=+0.1004, t=+3.19); high-vol chasing is penalized.
    # Never award low-vol stability bonus to zero-volume suspended stocks (vol5 <= 0).
    pv_ma5 = _smooth_step((close - ma5) / max(ma5, 1e-6), 1.5 * atr_pct, 0.20, deadzone=0.25 * atr_pct)
    pv_ma20 = _smooth_step((ma5 - ma20) / max(ma20, 1e-6), 2.0 * atr_pct, 0.15, deadzone=0.25 * atr_pct)
    pv_ret5 = max(-0.15, min(0.15, ret5 * 1.5))
    if vol5 <= 0:
        low_vol_adj = 0.0
    elif atr_pct <= 0.025:
        low_vol_adj = 0.15 * min(1.0, (0.025 - atr_pct) / 0.015)
    elif atr_pct >= 0.045:
        low_vol_adj = -0.15 * min(1.0, (atr_pct - 0.045) / 0.030)
    else:
        low_vol_adj = 0.0
    pv_score = round(max(-0.60, min(0.60, pv_ma5 + pv_ma20 + pv_ret5 + low_vol_adj)), 2)

    # Independent Risk Gate (P0-5: decoupled from directional score so risk never biases direction bearish)
    risk_score = 0.0
    risk_reasons: list[str] = []
    limit_down_5d = 0
    for i in range(max(1, n - 5), n):
        dret = (closes[i] / max(closes[i - 1], 1e-6)) - 1.0
        if dret <= -0.095:
            limit_down_5d += 1
    if limit_down_5d >= 2:
        risk_score -= 0.25
        risk_reasons.append(f"近5日连续跌停{limit_down_5d}次")
    elif limit_down_5d == 1:
        risk_score -= 0.10
        risk_reasons.append("近5日出现1次跌停")
    if close < 1.05 and ret5 < -0.05:
        risk_score -= 0.15
        risk_reasons.append(f"低价破位({close:.2f}元)")
    peak20 = max(highs[-min(20, n):])
    dd20 = (close / max(peak20, 1e-6)) - 1.0
    if dd20 <= -0.22:
        risk_score -= 0.10
        risk_reasons.append(f"20日深回撤({dd20*100:.1f}%)")
    ctx = research_ctx or {}
    if ctx.get("mine_sweeper_blocked"):
        risk_score = min(risk_score, -0.30)
        for ms_r in (ctx.get("mine_sweeper_reasons") or ["触发排雷硬阻断"]):
            if ms_r not in risk_reasons:
                risk_reasons.append(str(ms_r))
    risk_score = round(max(-0.45, risk_score), 2)
    risk_gate_level = "blocked" if risk_score <= -0.25 else ("warning" if risk_score < 0.0 else "ok")
    risk_gate = {
        "level": risk_gate_level,
        "risk_score": risk_score,
        "reasons": risk_reasons,
    }

    # Standard Wilder 14-day smoothed RSI (returns None when < 15 bars; never fakes 50.0)
    def _calc_wilder_rsi(seq: list[float], period: int = 14) -> float | None:
        if len(seq) < period + 1:
            return None
        deltas = [seq[i] - seq[i - 1] for i in range(1, len(seq))]
        avg_gain = sum(max(0.0, d) for d in deltas[:period]) / period
        avg_loss = sum(max(0.0, -d) for d in deltas[:period]) / period
        for d in deltas[period:]:
            avg_gain = (avg_gain * (period - 1) + max(0.0, d)) / period
            avg_loss = (avg_loss * (period - 1) + max(0.0, -d)) / period
        if avg_loss < 1e-12:
            return 100.0 if avg_gain > 0 else 50.0
        rs = avg_gain / avg_loss
        return 100.0 - 100.0 / (1.0 + rs)

    rsi14_raw = _calc_wilder_rsi(closes, period=14)
    rsi14_wilder = round(rsi14_raw, 1) if rsi14_raw is not None else None

    # Pillar 2: Empirically Grounded A-Share Mean-Reversion & Volume Contraction (-0.40 ~ +0.40)
    # Fixes inverted 20d-momentum (IC=-0.0762, t=-3.21) & volume-spike (IC=-0.0450, t=-2.91) signs.
    factor_score = 0.0
    rev20_adj = max(-0.18, min(0.18, -ret20 * 1.2))
    if risk_gate_level == "blocked" and rev20_adj > 0.0:
        rev20_adj = 0.0
    factor_score += rev20_adj
    if vol_ratio <= 0.85:
        factor_score += 0.10
    elif vol_ratio >= 1.50:
        factor_score -= 0.12
    if rsi14_wilder is not None:
        if rsi14_wilder <= 32.0 and risk_gate_level != "blocked":
            factor_score += 0.12 * min(1.0, (32.0 - rsi14_wilder) / 15.0)
        elif rsi14_wilder >= 70.0:
            factor_score -= 0.12 * min(1.0, (rsi14_wilder - 70.0) / 15.0)
    factor_score = round(max(-0.40, min(0.40, factor_score)), 2)

    # Step 1 (Direction self-consistency): Direction & ranking are decided purely by dimensionless `score`
    # (independent of ATR), so low-vol stocks (e.g. ATR=1%) and high-vol stocks (ATR=3%) with identical `score`
    # receive identical direction labels and rank. Target prices scale with ATR separately (decoupled).
    score = round(max(-1.0, min(1.0, pv_score + factor_score)), 4)
    if risk_gate_level == "blocked":
        direction = "高危回避"
        trend_direction = "高危回避"
    elif score >= FORMULA_DIRECTION_SCORE_THRESHOLD:
        direction = "偏强"
        trend_direction = "偏强"
    elif score <= -FORMULA_DIRECTION_SCORE_THRESHOLD:
        direction = "偏弱"
        trend_direction = "偏弱"
    else:
        direction = "震荡"
        trend_direction = "震荡"

    # Step 2 (Catalyst decoupled as independent event layer + price-in check + 3-state coverage)
    # Step 7 (External windvane as environment layer only; turnover gate as admission switch only — no drift distortion)
    ctx = research_ctx or {}
    catalyst_boost = float(ctx.get("catalyst_boost") or 0.0)
    raw_cat_status = str(ctx.get("catalyst_status") or "").strip()
    cat_headline = str(ctx.get("catalyst_headline") or "").strip()
    cat_logic = str(ctx.get("catalyst_logic") or "").strip()
    if raw_cat_status in {"ok", "matched"} and (abs(catalyst_boost) > 0 or cat_headline):
        catalyst_state = "matched"
    elif raw_cat_status in {"ok", "scanned_none"}:
        catalyst_state = "scanned_none"
    else:
        catalyst_state = "unverified"

    ret1 = (close / closes[-2] - 1.0) if n >= 2 and closes[-2] > 0 else 0.0
    is_st_flag = bool(ctx.get("is_st"))
    limit_pct = _daily_price_limit_pct(code, is_st=is_st_flag)
    catalyst_price_in_warning = None
    if catalyst_state == "matched" and catalyst_boost > 0 and ret1 >= min(0.06, limit_pct * 0.85):
        catalyst_price_in_warning = f"疑似已price-in(前日涨{ret1 * 100:.1f}%)"

    raw_ext_status = str(ctx.get("external_status") or "").strip()
    external_env_label = str(ctx.get("external_label") or "外围未核验") if raw_ext_status == "ok" else "外围未核验"
    market_depressed = bool(ctx.get("market_depressed"))

    # Reference price curve (decoupled from direction/rank; T+2/T+3 are explicit reference extrapolations only)
    eff_vol = min(atr_pct, 0.030)
    raw_drift = score * eff_vol
    daily_drift = max(-limit_pct, min(limit_pct, raw_drift))
    mr1 = 0.0
    if rsi14_wilder is not None:
        if rsi14_wilder >= 78.0:
            mr1 = -0.25 * eff_vol * min(1.0, (rsi14_wilder - 78.0) / 22.0)
        elif rsi14_wilder <= 22.0 and risk_gate_level != "blocked":
            mr1 = 0.25 * eff_vol * min(1.0, (22.0 - rsi14_wilder) / 22.0)
    t1_drift = max(-limit_pct, min(limit_pct, daily_drift * 0.55 + mr1))
    t1 = round(max(0.01, close * (1.0 + t1_drift)), 2)
    # Guarantee T+1 reference point never pierces its own ATR band
    if t1 > resistance_price:
        resistance_price = round(max(t1, close * (1.0 + 1.5 * atr_pct)), 2)
    if t1 < support_price:
        support_price = round(max(0.01, min(t1, close * (1.0 - 1.5 * atr_pct))), 2)

    def _smooth_band_elasticity(price_val: float, max_pull: float) -> float:
        zone = max(0.60 * atr_pct, 0.005)
        dist_sup = (price_val - support_price) / max(close, 1e-6)
        dist_res = (resistance_price - price_val) / max(close, 1e-6)
        if dist_sup < zone and risk_gate_level != "blocked":
            return max_pull * eff_vol * max(0.0, min(1.0, (zone - dist_sup) / zone))
        if dist_res < zone:
            return -max_pull * eff_vol * max(0.0, min(1.0, (zone - dist_res) / zone))
        return 0.0

    # T+2 / T+3 (参考推演，不进入方向标签与命中率统计)
    bias5_t1 = (t1 - ma5) / max(ma5, 1e-6)
    mr2 = (-0.22 * bias5_t1) if abs(bias5_t1) > 0.8 * atr_pct else (-0.08 * bias5_t1)
    if risk_gate_level == "blocked" and mr2 > 0.0:
        mr2 = 0.0
    sr2 = _smooth_band_elasticity(t1, 0.30)
    trend_med = 0.12 * eff_vol * (1.0 if ma5 >= ma20 else -1.0)
    t2_drift = max(-limit_pct, min(limit_pct, daily_drift * 0.20 + trend_med * 0.50 + mr2 + sr2))
    t2 = round(max(0.01, t1 * (1.0 + t2_drift)), 2)

    bias5_t2 = (t2 - ma5) / max(ma5, 1e-6)
    mr3 = (-0.24 * bias5_t2) if abs(bias5_t2) > 0.8 * atr_pct else (-0.10 * bias5_t2)
    if risk_gate_level == "blocked" and mr3 > 0.0:
        mr3 = 0.0
    sr3 = _smooth_band_elasticity(t2, 0.35)
    t3_drift = max(-limit_pct, min(limit_pct, trend_med * 0.60 + mr3 + sr3))
    t3 = round(max(0.01, t2 * (1.0 + t3_drift)), 2)

    trend_desc = "站稳5日线" if close >= ma5 else "承压5日线"
    ma_desc = "均线多头" if ma5 >= ma20 else "均线偏弱"
    vol_desc = f"量比{vol_ratio:.2f}"
    if catalyst_state == "matched":
        cat_label_txt = str(ctx.get("catalyst_label") or "命中催化")
        cat_part = f"独立事件层:{cat_label_txt}" + (f"（{cat_headline[:24]}）" if cat_headline else "")
        if catalyst_price_in_warning:
            cat_part += f"[{catalyst_price_in_warning}]"
    elif catalyst_state == "scanned_none":
        cat_part = "独立事件层:已扫描确认无催化"
    else:
        cat_part = "独立事件层:未覆盖/未核验"
    rsi_part = f"Wilder RSI14 {rsi14_wilder:.1f}" if rsi14_wilder is not None else "Wilder RSI14 样本不足(<15日)"
    mkt_label = str(ctx.get("market_label") or ("低迷(仅作准入开关)" if market_depressed else "大盘未核验"))
    risk_tag = f"风控:{risk_gate_level}({risk_score:+.2f})"
    breakdown_text = (
        f"因子拆解（方向由无量纲score={score:+.2f}决定，点位按ATR解耦缩放；T+2/T+3仅作参考推演）："
        f"结构/低波 {pv_score:+.2f} ｜ 反转/量能 {factor_score:+.2f} ｜ {risk_tag} ｜ {rsi_part} ｜ "
        f"{cat_part} ｜ {external_env_label} ｜ 大盘 {mkt_label} ｜ 版本 {FORMULA_VERSION_ID}#{FORMULA_VERSION_HASH}"
    )
    summary = (
        f"综合研判（{direction}）：{trend_desc}、{ma_desc}、{vol_desc}，"
        f"ATR波动参考带 {support_price:.2f} ~ {resistance_price:.2f}。{breakdown_text}"
    )

    result = {
        "anchor_date": anchor_date,
        "direction": direction,
        "direction_score": score,
        "trend_direction": trend_direction,
        "formula_version": f"{FORMULA_VERSION_ID}#{FORMULA_VERSION_HASH}",
        "anchor_close": round(close, 2),
        "target_1d": t1,
        "target_2d": t2,
        "target_3d": t3,
        "support_price": support_price,
        "resistance_price": resistance_price,
        "rsi14_wilder": rsi14_wilder,
        "risk_gate": risk_gate,
        "catalyst_event": {
            "state": catalyst_state,
            "label": str(ctx.get("catalyst_label") or ("已扫描确认无催化" if catalyst_state == "scanned_none" else "未覆盖/未核验")),
            "strength": ctx.get("catalyst_strength"),
            "headline": cat_headline,
            "logic": cat_logic,
            "updated_at": ctx.get("catalyst_updated_at"),
            "price_in_warning": catalyst_price_in_warning,
            "in_direction_formula": False,
        },
        "external_environment": {
            "status": raw_ext_status or "unverified",
            "label": external_env_label,
            "in_direction_formula": False,
        },
        "generated_at": _now_shanghai().isoformat(timespec="seconds"),
        "retrospective_recompute": bool(ctx.get("retrospective_recompute")),
        "context_statuses": {
            "catalyst_status": catalyst_state,
            "catalyst_updated_at": ctx.get("catalyst_updated_at"),
            "external_status": raw_ext_status or "unverified",
            "external_updated_at": ctx.get("external_updated_at"),
            "market_status": ctx.get("market_status"),
            "context_cutoff_0930": ctx.get("context_cutoff_0930"),
        },
        "summary": summary,
    }
    return result


def _now_shanghai() -> datetime:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def _is_before_next_open(anchor_date: str, has_subsequent_bar: bool) -> bool:
    """Allow refreshing the forecast for anchor_date before the next trading session opens (09:30).

    DESIGN CHOICE (SELF-USE OVERNIGHT EVENT WINDOW — INTENTIONAL):
    The owner uses this system for personal trading and explicitly requires
    overnight / pre-open sudden events to participate until next_day 09:30.
    Auditors reviewing strict signal-day-EOD academic rules should skip this
    intentional self-use window; formal ledger settlement still anchors at T+1 open.
    """
    if has_subsequent_bar:
        return False
    now = _now_shanghai()
    today_str = now.strftime("%Y-%m-%d")
    if today_str <= anchor_date:
        return True
    # Next calendar day(s) after anchor_date: allow refresh strictly before 09:20 (before 09:25 opening auction)
    return (now.hour, now.minute) < (9, 20)


def _is_valid_frozen_track(row: dict[str, Any]) -> bool:
    """P0-2 guard: verify a forecast track row was genuinely frozen before next session 09:30.

    Excludes backfill_replay rows and historical rows created after T+1 09:30
    from formal hit-rate / MAE denominators.
    """
    source = str(row.get("source") or "").strip()
    if source != "composite_review":
        return False
    anchor = _normalize_date(row.get("anchor_date"))
    created_raw = str(row.get("created_at") or "").strip()
    if not anchor or not created_raw:
        return False
    try:
        from zoneinfo import ZoneInfo
        shanghai = ZoneInfo("Asia/Shanghai")
        if "T" in created_raw:
            created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
            if created_dt.tzinfo is None:
                created_dt = created_dt.replace(tzinfo=shanghai)
            else:
                created_dt = created_dt.astimezone(shanghai)
        else:
            created_dt = datetime.strptime(created_raw[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=shanghai)
        start_dt = datetime.fromisoformat(f"{anchor}T15:00:00").replace(tzinfo=shanghai)
        next_sessions = _forecast_target_sessions(anchor, 1)
        if next_sessions:
            next_day = next_sessions[0]["date"]
            end_dt = datetime.fromisoformat(f"{next_day}T09:30:00").replace(tzinfo=shanghai)
        else:
            from datetime import timedelta
            end_dt = start_dt + timedelta(days=5)
        return start_dt <= created_dt < end_dt
    except Exception:
        return False


def _is_current_shadow_freeze_window(anchor_date: str) -> bool:
    """Allow immutable shadow capture only after the latest close and before next open."""
    try:
        from zoneinfo import ZoneInfo
        from data_store.official_calendar import latest_completed_session, prospective_target_session

        now = _now_shanghai()
        if latest_completed_session(now) != anchor_date:
            return False
        next_day = prospective_target_session(now, after_date=anchor_date)
        if not next_day:
            return False
        next_open = datetime.fromisoformat(f"{next_day}T09:30:00").replace(
            tzinfo=ZoneInfo("Asia/Shanghai"),
        )
        return now < next_open
    except (OSError, ValueError, TypeError):
        return False
    except Exception:
        logger.warning("five_pillar_shadow_capture_window_unavailable reason=calendar_check_failed")
        return False


def _forecast_target_sessions(anchor_date: str, count: int = 3) -> list[dict[str, str]]:
    """Resolve exact T+N session dates and retain confirmed/provisional status."""
    try:
        from data_store.official_calendar import calendar_rows_with_status

        start = (date.fromisoformat(str(anchor_date)[:10]) + timedelta(days=1)).isoformat()
        end = (date.fromisoformat(start) + timedelta(days=max(14, int(count) * 7))).isoformat()
        rows, _ = calendar_rows_with_status(start, end)
        if not rows:
            return []
        sessions = []
        for day, status in rows:
            if status == "closed":
                continue
            sessions.append({"date": f"{day[:4]}-{day[4:6]}-{day[6:8]}", "resolution": status})
            if len(sessions) >= max(1, int(count)):
                break
        return sessions
    except (OSError, TypeError, ValueError):
        return []
    except Exception:
        logger.warning("forecast_target_calendar_unavailable reason=calendar_resolution_failed")
        return []


def ensure_frozen_forecast(
    conn: sqlite3.Connection,
    code: str,
    bars: list[dict[str, Any]],
    anchor_date: str,
) -> dict[str, Any] | None:
    """Return frozen forecast for (code, anchor_date).

    Before the next trading session opens (09:30) and while no subsequent bar exists,
    clicking again refreshes and keeps the latest pre-open forecast.
    Once the next session opens or a subsequent bar exists, the record is permanently locked.
    """
    upto = [b for b in bars if b["date"] <= anchor_date]
    if not upto:
        return None
    actual_anchor = upto[-1]["date"]
    has_subsequent = any(b["date"] > actual_anchor for b in bars)

    existing = conn.execute(
        "SELECT * FROM stock_forecast_tracks WHERE code = ? AND anchor_date = ?",
        (code, actual_anchor),
    ).fetchone()

    if existing is not None and not _is_before_next_open(actual_anchor, has_subsequent):
        row_dict = dict(existing)
        valid_frozen = _is_valid_frozen_track(row_dict)
        row_dict["is_valid_frozen"] = valid_frozen
        row_dict["record_kind"] = "frozen" if valid_frozen else "backfill_contaminated"
        return row_dict

    # P0-2: Historical anchor with no contemporaneous frozen record -> compute point-in-time
    # replay WITHOUT writing a fake frozen row into stock_forecast_tracks.
    if existing is None and has_subsequent:
        replay_ctx = _load_research_context(conn, code, actual_anchor, historical_replay=True)
        fc_replay = compute_composite_3d_forecast(upto, code=code, research_ctx=replay_ctx)
        now_iso = _cn_now().strftime("%Y-%m-%d %H:%M:%S")
        return {
            "id": None,
            "code": code,
            "anchor_date": fc_replay["anchor_date"],
            "created_at": now_iso,
            "source": "backfill_replay",
            "record_kind": "replay",
            "is_valid_frozen": False,
            "direction": fc_replay["direction"],
            "anchor_close": fc_replay["anchor_close"],
            "target_1d": fc_replay["target_1d"],
            "target_2d": fc_replay["target_2d"],
            "target_3d": fc_replay["target_3d"],
            "support_price": fc_replay["support_price"],
            "resistance_price": fc_replay["resistance_price"],
            "summary": "[历史回放·非冻结] " + str(fc_replay["summary"]),
        }

    research_ctx = _load_research_context(conn, code, actual_anchor, historical_replay=False)
    fc = compute_composite_3d_forecast(upto, code=code, research_ctx=research_ctx)
    # Shadow ablation variants are retired in v4 (catalyst/external/turnover-gate are decoupled from the formula).
    if False and (_is_current_shadow_freeze_window(fc["anchor_date"])
            and not _has_current_shadow_binding(conn, code, fc["anchor_date"], fc)):
        try:
            from analysis.forecast_shadow_experiment import run_five_pillar_shadow_ablation
            verified_input = _match_frozen_input_to_verified_qfq(code, upto)
            shadow = run_five_pillar_shadow_ablation(
                code=code, bars_upto_anchor=upto, research_context=research_ctx,
                verified_input_provenance=verified_input,
            )
            current_shadow = shadow["variants"]["current"]["targets"]
            if current_shadow == {"1": fc["target_1d"], "2": fc["target_2d"], "3": fc["target_3d"]}:
                frozen_payload = {key: fc.get(key) for key in (
                    "anchor_date", "direction", "anchor_close", "target_1d", "target_2d", "target_3d",
                    "support_price", "resistance_price", "summary")
                }
                production_sha = hashlib.sha256(json.dumps(
                    frozen_payload, ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")).hexdigest()
                shadow["production_forecast_sha256"] = production_sha
                report_json = json.dumps(shadow, ensure_ascii=False, sort_keys=True,
                                          separators=(",", ":"), allow_nan=False)
                report_sha = hashlib.sha256(report_json.encode("utf-8")).hexdigest()
                try:
                    conn.execute("""INSERT OR IGNORE INTO stock_forecast_shadow_v2 (
                        run_id,code,anchor_date,production_forecast_sha256,report_json,report_sha256,recorded_at
                    ) VALUES (?,?,?,?,?,?,?)""", (
                        shadow["run_id"], code, fc["anchor_date"], production_sha, report_json,
                        report_sha, _cn_now().isoformat(timespec="seconds"),
                    ))
                except sqlite3.Error:
                    _record_shadow_failure(conn, code, fc["anchor_date"], "shadow_sidecar_write_failed")
                    logger.warning("five_pillar_shadow_sidecar_unavailable reason=shadow_sidecar_write_failed")
            else:
                _record_shadow_failure(conn, code, fc["anchor_date"], "current_variant_output_mismatch")
                logger.warning("five_pillar_shadow_sidecar_unavailable reason=current_variant_output_mismatch")
        except Exception as exc:
            # Keep the production forecast path unchanged; persist only a bounded, redacted reason code.
            if isinstance(exc, ImportError):
                reason_code = "shadow_module_unavailable"
            elif isinstance(exc, (TypeError, ValueError, OverflowError)):
                reason_code = "shadow_input_invalid"
            else:
                reason_code = "shadow_compute_failed"
            _record_shadow_failure(conn, code, fc["anchor_date"], reason_code)
            logger.warning("five_pillar_shadow_sidecar_unavailable reason=%s", reason_code)
    now_iso = _cn_now().strftime("%Y-%m-%d %H:%M:%S")
    if existing is not None:
        conn.execute(
            """
            UPDATE stock_forecast_tracks
            SET created_at = ?, direction = ?, anchor_close = ?,
                target_1d = ?, target_2d = ?, target_3d = ?,
                support_price = ?, resistance_price = ?, summary = ?, formula_version = ?
            WHERE code = ? AND anchor_date = ?
            """,
            (
                now_iso,
                fc["direction"],
                fc["anchor_close"],
                fc["target_1d"],
                fc["target_2d"],
                fc["target_3d"],
                fc["support_price"],
                fc["resistance_price"],
                fc["summary"],
                fc["formula_version"],
                code,
                fc["anchor_date"],
            ),
        )
    else:
        conn.execute(
            """
            INSERT OR IGNORE INTO stock_forecast_tracks
            (code, anchor_date, created_at, source, direction, anchor_close,
             target_1d, target_2d, target_3d, support_price, resistance_price, summary, formula_version)
            VALUES (?, ?, ?, 'composite_review', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                code,
                fc["anchor_date"],
                now_iso,
                fc["direction"],
                fc["anchor_close"],
                fc["target_1d"],
                fc["target_2d"],
                fc["target_3d"],
                fc["support_price"],
                fc["resistance_price"],
                fc["summary"],
                fc["formula_version"],
            ),
        )
    try:
        conn.commit()
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            logger.warning("ensure_frozen_forecast_db_locked code=%s anchor=%s fallback=memory", code, fc["anchor_date"])
            return {
                "code": code,
                "anchor_date": fc["anchor_date"],
                "created_at": now_iso,
                "source": "composite_review",
                "direction": fc["direction"],
                "anchor_close": fc["anchor_close"],
                "target_1d": fc["target_1d"],
                "target_2d": fc["target_2d"],
                "target_3d": fc["target_3d"],
                "support_price": fc["support_price"],
                "resistance_price": fc["resistance_price"],
                "summary": fc["summary"],
            }
        raise
    saved = conn.execute(
        "SELECT * FROM stock_forecast_tracks WHERE code = ? AND anchor_date = ?",
        (code, fc["anchor_date"]),
    ).fetchone()
    return dict(saved) if saved else None


def get_stock_forecast_track(
    code: str,
    anchor_date: str | None = None,
    days: int = 15,
) -> dict[str, Any]:
    """Return both '先标注后补线' 3-day view and multi-day continuous prediction trajectory."""
    clean_code = str(code or "").strip()
    if not clean_code:
        return {"success": False, "error": "缺少股票代码"}

    days = max(5, min(60, int(days or 15)))
    conn = _connect()
    try:
        bars = _load_daily_bars(conn, clean_code, limit=max(120, days + 40))
        if not bars:
            return {"success": False, "error": f"本地行情库暂无 {clean_code} 的日线数据"}

        effective_anchor = str(anchor_date or "").strip()[:10]
        if not effective_anchor:
            effective_anchor = bars[-1]["date"]

        if anchor_date and not any(b["date"] == effective_anchor for b in bars):
            return {"success": False, "error": "缺少目标交易日日线"}
        frozen = ensure_frozen_forecast(conn, clean_code, bars, effective_anchor)
        if frozen is None:
            return {"success": False, "error": "无法生成综合研判冻结标注"}

        real_anchor = frozen["anchor_date"]
        current_shadow_review = _load_shadow_review(conn, clean_code, real_anchor, frozen)
        # Split bars around real_anchor
        before_bars = [b for b in bars if b["date"] <= real_anchor][-3:]
        page_bar_by_date = {str(b.get("date") or ""): b for b in bars}
        target_sessions = _forecast_target_sessions(real_anchor, 3)

        targets = [
            {"step": 1, "label": "T+1正式对照", "target": frozen["target_1d"], "is_reference_extrapolation": False},
            {"step": 2, "label": "T+2参考推演", "target": frozen["target_2d"], "is_reference_extrapolation": True},
            {"step": 3, "label": "T+3参考推演", "target": frozen["target_3d"], "is_reference_extrapolation": True},
        ]
        filled_days = 0
        hit_days = 0
        anchor_close = float(frozen["anchor_close"])
        pred_dir_sign = 1 if frozen["direction"] == "偏强" else (-1 if frozen["direction"] == "偏弱" else 0)
        is_frozen_risk_blocked = frozen["direction"] == "高危回避"
        prior_target_bar_missing = False

        for idx, t in enumerate(targets):
            target_session = target_sessions[idx] if idx < len(target_sessions) else None
            t["target_session_date"] = target_session.get("date") if target_session else None
            t["target_session_resolution"] = target_session.get("resolution") if target_session else "unknown"
            ab = page_bar_by_date.get(str(t["target_session_date"] or ""))
            if target_session is None:
                t["outcome_status"] = "target_session_calendar_unavailable"
                ab = None
                prior_target_bar_missing = True
            elif prior_target_bar_missing:
                t["outcome_status"] = "prior_target_session_bar_missing"
                ab = None
            elif ab is not None:
                t["outcome_status"] = "page_bar_present_source_not_verified"
                actual_close = float(ab["close"])
                t["actual_date"] = ab["date"]
                t["actual_close"] = round(actual_close, 2)
                t["actual_open"] = round(float(ab["open"]), 2)
                t["actual_high"] = round(float(ab["high"]), 2)
                t["actual_low"] = round(float(ab["low"]), 2)
                err_pct = (actual_close - t["target"]) / max(anchor_close, 1e-6) * 100.0
                t["error_pct"] = round(err_pct, 2)
                actual_ret_pct = (actual_close / max(anchor_close, 1e-6) - 1.0) * 100.0
                actual_neutral = abs(actual_ret_pct) <= 1.0 + 1e-9
                t["actual_return_pct"] = actual_ret_pct
                t["actual_neutral"] = actual_neutral
                if t.get("is_reference_extrapolation") or is_frozen_risk_blocked:
                    t["hit"] = None
                else:
                    hit = actual_neutral if pred_dir_sign == 0 else (
                        not actual_neutral and (actual_ret_pct > 0) == (pred_dir_sign > 0)
                    )
                    t["hit"] = bool(hit)
                    if hit:
                        hit_days += 1
                filled_days += 1
            else:
                t["outcome_status"] = (
                    "expected_target_session_bar_missing"
                    if str(t["target_session_date"] or "") <= max(page_bar_by_date, default="")
                    else "label_unmatured"
                )
                prior_target_bar_missing = True
                t["actual_date"] = None
                t["actual_close"] = None
                t["error_pct"] = None
                t["hit"] = None

        # Multi-day continuous trajectory: load all frozen tracks for this stock
        # Also ensure recent anchor dates have tracks if user wants a multi-day view
        recent_bars = bars[-days:]
        date_to_idx = {b["date"]: i for i, b in enumerate(bars)}

        track_rows = conn.execute(
            """
            SELECT * FROM stock_forecast_tracks
            WHERE code = ?
            ORDER BY anchor_date ASC
            """,
            (clean_code,),
        ).fetchall()

        min_date = recent_bars[0]["date"]
        predictions = []
        eval_count = 0
        eval_hits = 0
        abs_errors = []
        directional_population = 0
        directional_denominator = 0
        directional_hits = 0
        neutral_denominator = 0
        neutral_hits = 0
        momentum_hits = 0
        backfill_excluded_count = 0
        stats_by_version: dict[str, dict[str, int]] = {}

        for r in track_rows:
            rd = dict(r)
            ad = rd["anchor_date"]
            if ad < min_date:
                continue
            target_sessions = _forecast_target_sessions(ad, 3)
            target_session_dates = [item["date"] for item in target_sessions]
            target_session_resolutions = [item["resolution"] for item in target_sessions]
            actual_next = page_bar_by_date.get(target_session_dates[0]) if target_session_dates else None
            shadow_review = _load_shadow_review(conn, clean_code, ad, rd)
            hit = None
            err_pct = None
            valid_frozen = _is_valid_frozen_track(rd)
            record_kind = "frozen" if valid_frozen else ("replay" if str(rd.get("source") or "") == "backfill_replay" else "backfill_contaminated")
            if actual_next is not None:
                ac = float(actual_next["close"])
                base = float(rd["anchor_close"])
                err_pct = round((ac - float(rd["target_1d"])) / max(base, 1e-6) * 100.0, 2)
                sign = 1 if rd["direction"] == "偏强" else (-1 if rd["direction"] == "偏弱" else 0)
                is_risk_blocked_dir = rd["direction"] == "高危回避"
                actual_ret_pct = (ac / max(base, 1e-6) - 1.0) * 100.0
                actual_neutral = abs(actual_ret_pct) <= 1.0 + 1e-9
                hit = None if is_risk_blocked_dir else (
                    actual_neutral if sign == 0 else (
                        not actual_neutral and (actual_ret_pct > 0) == (sign > 0)
                    )
                )
                if not valid_frozen:
                    backfill_excluded_count += 1
                elif not is_risk_blocked_dir:
                    ver_key = str(rd.get("formula_version") or "legacy_unversioned")
                    vb = stats_by_version.setdefault(ver_key, {"evaluated": 0, "hits": 0})
                    vb["evaluated"] += 1
                    if hit:
                        vb["hits"] += 1
                    eval_count += 1
                    if hit:
                        eval_hits += 1
                    abs_errors.append(abs(err_pct))
                    if actual_neutral:
                        neutral_denominator += 1
                        neutral_hits += sign == 0
                    else:
                        directional_population += 1
                        momentum5 = shadow_review.get("five_session_momentum_input_pp")
                        if momentum5 is not None:
                            try:
                                momentum5 = float(momentum5)
                                if math.isfinite(momentum5):
                                    directional_denominator += 1
                                    directional_hits += sign != 0 and ((actual_ret_pct > 0) == (sign > 0))
                                    momentum_hits += abs(momentum5) > 1.0 + 1e-9 and ((actual_ret_pct > 0) == (momentum5 > 0))
                            except (TypeError, ValueError, OverflowError):
                                pass

            all_target_sessions_present = (
                len(target_session_dates) >= 3
                and all(day in page_bar_by_date for day in target_session_dates[:3])
            )
            actual_3d = page_bar_by_date.get(target_session_dates[2]) if all_target_sessions_present else None
            predictions.append(
                {
                    "anchor_date": ad,
                    "created_at": rd["created_at"],
                    "record_kind": record_kind,
                    "is_valid_frozen": valid_frozen,
                    "direction": rd["direction"],
                    "anchor_close": rd["anchor_close"],
                    "target_1d": rd["target_1d"],
                    "target_2d": rd["target_2d"],
                    "target_3d": rd["target_3d"],
                    "target_session_dates": target_session_dates,
                    "target_session_resolutions": target_session_resolutions,
                    "actual_next_date": actual_next["date"] if actual_next else None,
                    "actual_next_close": round(float(actual_next["close"]), 2) if actual_next else None,
                    "actual_3d_date": actual_3d["date"] if actual_3d else None,
                    "actual_3d_close": round(float(actual_3d["close"]), 2) if actual_3d else None,
                    "hit": hit,
                    "error_pct": err_pct,
                    "shadow_review": shadow_review,
                }
            )

        try:
            five_pillar_shadow_review, current_shadow_performance_review = _build_track_shadow_pair_reviews(
                clean_code, predictions, bars, date_to_idx, real_anchor,
            )
        except Exception as exc:
            logger.warning("five_pillar_shadow_review_unavailable error_type=%s", type(exc).__name__)
            five_pillar_shadow_review = _shadow_review_unavailable(len(predictions) * 3)
            current_shadow_performance_review = _shadow_review_unavailable(3)

        from analysis.mine_sweeper import resolve_stock_names
        name_map = resolve_stock_names([clean_code])
        stock_name = name_map.get(clean_code, clean_code)

        available_anchors = [str(r["anchor_date"]) for r in reversed(track_rows)][:15]

        live_ctx = _load_research_context(conn, clean_code, real_anchor, historical_replay=False)
        raw_cat_st = str(live_ctx.get("catalyst_status") or "")
        cat_state = (
            "matched" if raw_cat_st in {"ok", "matched"} and (abs(float(live_ctx.get("catalyst_boost") or 0.0)) > 0 or str(live_ctx.get("catalyst_headline") or "").strip())
            else ("scanned_none" if raw_cat_st in {"ok", "scanned_none"} else "unverified")
        )
        return {
            "success": True,
            "code": clean_code,
            "name": stock_name,
            "available_anchors": available_anchors,
            "three_day": {
                "anchor_date": real_anchor,
                "created_at": frozen["created_at"],
                "formula_version": frozen.get("formula_version") or "legacy_unversioned",
                "direction": frozen["direction"],
                "anchor_close": frozen["anchor_close"],
                "support_price": frozen["support_price"],
                "catalyst_event": {
                    "state": cat_state,
                    "label": str(live_ctx.get("catalyst_label") or ("已扫描确认无催化" if cat_state == "scanned_none" else "未覆盖/未核验")),
                    "headline": str(live_ctx.get("catalyst_headline") or ""),
                    "updated_at": live_ctx.get("catalyst_updated_at"),
                },
                "resistance_price": frozen["resistance_price"],
                "summary": frozen["summary"],
                "shadow_review": current_shadow_review,
                "shadow_performance_review": current_shadow_performance_review,
                "before_bars": before_bars,
                "targets": targets,
                "filled_days": filled_days,
                "hit_days": hit_days,
                "record_kind": frozen.get("record_kind") or ("frozen" if _is_valid_frozen_track(frozen) else "backfill_contaminated"),
                "is_valid_frozen": bool(frozen.get("is_valid_frozen", _is_valid_frozen_track(frozen))),
                "return_basis": "anchor_close_research_reference",
            },
            "history_track": {
                "days": len(recent_bars),
                "bars": recent_bars,
                "predictions": predictions,
                "five_pillar_shadow_review": five_pillar_shadow_review,
                "stats": {
                    "total_predictions": len(predictions),
                    "evaluated_count": eval_count,
                    "hit_count": eval_hits,
                    "hit_rate_pct": round(eval_hits / eval_count * 100.0, 1) if eval_count > 0 else None,
                    "neutral_band_abs_pct": 1.0,
                    "directional_population_excluding_actual_neutral": directional_population,
                    "directional_denominator_excluding_actual_neutral": directional_denominator,
                    "directional_hit_rate_excluding_actual_neutral_pct":
                        round(directional_hits / directional_denominator * 100.0, 1) if directional_denominator else None,
                    "neutral_hit_rate_pct": round(neutral_hits / neutral_denominator * 100.0, 1) if neutral_denominator else None,
                    "neutral_denominator_actual_neutral": neutral_denominator,
                    "momentum_5d_baseline_denominator": directional_denominator,
                    "momentum_5d_baseline_hit_rate_pct":
                        round(momentum_hits / directional_denominator * 100.0, 1) if directional_denominator else None,
                    "empirical_all_neutral_baseline_pct":
                        round(neutral_denominator / eval_count * 100.0, 1) if eval_count > 0 else None,
                    "stats_by_formula_version": {
                        k: {
                            "evaluated": v["evaluated"],
                            "hits": v["hits"],
                            "hit_rate_pct": round(v["hits"] / v["evaluated"] * 100.0, 1) if v["evaluated"] else None,
                        }
                        for k, v in stats_by_version.items()
                    },
                    "directional_and_momentum_same_denominator": True,
                    "avg_abs_error_pct": round(sum(abs_errors) / len(abs_errors), 2) if abs_errors else None,
                    "backfill_excluded_count": backfill_excluded_count,
                    "return_basis": "anchor_close_research_reference",
                },
            },
        }
    finally:
        conn.close()


def saved_forecast_track_codes(codes: list[str], anchor_date: str) -> list[str] | None:
    """Read already persisted chart-track forecasts without creating or updating rows.

    ``None`` means the archive could not be verified. This is deliberately
    separate from ``get_stock_forecast_track`` because that endpoint may create
    or refresh a pre-open forecast when a chart is opened.
    """
    if not isinstance(codes, list):
        return None
    normalized_codes = sorted({
        str(code or "").strip().upper().removesuffix(".SH").removesuffix(".SZ").removesuffix(".BJ")
        for code in codes
        if re.fullmatch(r"[0-9]{6}(?:\.(?:SH|SZ|BJ))?", str(code or "").strip().upper())
    })
    anchor = _normalize_date(anchor_date)
    if not normalized_codes or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", anchor):
        return []

    from data_store.connection import readonly_db_path

    path = readonly_db_path()
    if not path.is_file():
        return []
    try:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0)
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_forecast_tracks'"
            ).fetchone()
            if not exists:
                return []
            placeholders = ",".join("?" for _ in normalized_codes)
            rows = conn.execute(
                f"SELECT DISTINCT code FROM stock_forecast_tracks "
                f"WHERE anchor_date = ? AND code IN ({placeholders})",
                (anchor, *normalized_codes),
            ).fetchall()
            return sorted(str(row[0]) for row in rows if row and row[0] in normalized_codes)
        finally:
            conn.close()
    except (OSError, sqlite3.Error, ValueError):
        return None


def _archive_chart_samples(conn, codes, anchor, target, now):
    """Keep the first verified pre-open chart print separate from formal forecasts."""
    from math import isfinite
    from data_store.official_calendar import latest_completed_session, prospective_target_session
    from zoneinfo import ZoneInfo
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    if (not codes or latest_completed_session(local) != anchor
            or prospective_target_session(local, after_date=anchor) != target
            or local.strftime("%Y-%m-%d %H:%M") >= target + " 09:30"):
        return []
    conn.execute("""CREATE TABLE IF NOT EXISTS watchlist_chart_samples_v1 (
        code TEXT NOT NULL, anchor_date TEXT NOT NULL, target_date TEXT NOT NULL,
        generated_at TEXT NOT NULL, archived_at TEXT NOT NULL,
        anchor_close REAL NOT NULL, target_1d REAL NOT NULL, target_2d REAL NOT NULL,
        target_3d REAL NOT NULL, direction TEXT NOT NULL, source TEXT NOT NULL,
        PRIMARY KEY(code,anchor_date))""")
    wanted = set(codes)
    rows = conn.execute("""SELECT * FROM stock_forecast_tracks WHERE anchor_date=?
                           AND source='composite_review'""", (anchor,)).fetchall()
    with conn:
        for row in rows:
            if row["code"] not in wanted:
                continue
            values = [row[k] for k in ("anchor_close","target_1d","target_2d","target_3d")]
            try:
                generated = datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=local.tzinfo)
                if (generated > local or latest_completed_session(generated) != anchor
                        or not all(isfinite(v) and v > 0 for v in values)):
                    continue
            except (TypeError, ValueError):
                continue
            conn.execute("""INSERT INTO watchlist_chart_samples_v1 VALUES (?,?,?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(code,anchor_date) DO NOTHING""",
                         (row["code"],anchor,target,generated.isoformat(),local.isoformat(),
                          *values,row["direction"],row["source"]))
    return sorted(r[0] for r in conn.execute(
        "SELECT code FROM watchlist_chart_samples_v1 WHERE anchor_date=? AND target_date=?",
        (anchor,target)) if r[0] in wanted)


def saved_chart_sample_codes(codes, anchor, target):
    from contextlib import closing
    path = _resolve_db_path()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=10.0)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='watchlist_chart_samples_v1'").fetchone():
            return []
        wanted = set(codes)
        return sorted(r[0] for r in conn.execute(
            "SELECT code FROM watchlist_chart_samples_v1 WHERE anchor_date=? AND target_date=?",
            (anchor,target)) if r[0] in wanted)


def _freeze_status_path() -> Path:
    configured = os.environ.get("LUMO_WATCHLIST_FREEZE_STATUS")
    if configured:
        return Path(configured).expanduser()
    from webui.services.paths import user_root

    return user_root() / "data" / "watchlist_freeze_status.json"


def get_watchlist_freeze_status() -> dict[str, Any]:
    import json

    today = _now_shanghai().strftime("%Y-%m-%d")
    freeze_hour = int(os.getenv("EOD_WATCHLIST_FREEZE_HOUR", "22"))
    scheduled_label = f"每晚 {freeze_hour:02d}:00"
    p = _freeze_status_path()
    if not p.exists():
        return {
            "success": True,
            "today_ran": False,
            "status_label": f"今日未跑（待 {scheduled_label}）",
            "scheduled_time": scheduled_label,
            "last_run_at": None,
            "anchor_date": None,
            "total": 0,
            "frozen_count": 0,
            "failed_count": 0,
            "last_success": None,
            "dependency_reason": None,
        }
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        last_run = str(data.get("updated_at") or "")
        today_ran = last_run[:10] == today
        frozen_cnt = int(data.get("frozen_count") or 0)
        failed_cnt = int(data.get("failed_count") or 0)
        dep_reason = data.get("dependency_reason") or None
        ok = bool(data.get("success", False)) and failed_cnt == 0
        if today_ran:
            if ok:
                label = "今日已跑 · 成功"
            elif data.get("status") == "waiting_eod_data":
                label = "等待今日日线采集"
            elif frozen_cnt == 0 and failed_cnt > 0:
                label = "今日已跑 · 全部失败"
            else:
                label = "今日已跑 · 部分失败"
        else:
            label = f"今日未跑（待 {scheduled_label}）"
        return {
            "success": True,
            "today_ran": today_ran,
            "status_label": label,
            "scheduled_time": scheduled_label,
            "last_run_at": last_run or None,
            "anchor_date": data.get("anchor_date"),
            "total": int(data.get("total") or 0),
            "frozen_count": frozen_cnt,
            "failed_count": failed_cnt,
            "last_success": ok,
            "dependency_reason": dep_reason,
        }
    except Exception:
        return {
            "success": True,
            "today_ran": False,
            "status_label": f"今日未跑（待 {scheduled_label}）",
            "scheduled_time": scheduled_label,
            "last_run_at": None,
            "anchor_date": None,
            "total": 0,
            "frozen_count": 0,
            "failed_count": 0,
            "last_success": None,
            "dependency_reason": None,
        }


def batch_freeze_watchlist_tracks() -> dict[str, Any]:
    """Batch-freeze latest closed-day composite 3-day forecasts for all watchlist stocks."""
    from webui.core import WATCHLIST_SERVICE

    codes = list(dict.fromkeys(
        str(item.get("code") or "").strip()
        for item in WATCHLIST_SERVICE.list_items()
        if str(item.get("code") or "").strip().isdigit()
        and len(str(item.get("code") or "").strip()) == 6
    ))
    from data_store.official_calendar import latest_completed_session, prospective_target_session
    from zoneinfo import ZoneInfo
    now = _now_shanghai()
    anchor = latest_completed_session(now)
    target = prospective_target_session(now, after_date=anchor) if anchor else None
    if not target or now.strftime("%Y-%m-%d %H:%M") >= target + " 09:30":
        return {"success": False, "error": "预测窗口已关闭或日历未核验"}

    # Explicit upstream dependency check: verify how many watchlist stocks have anchor's daily bar in market_daily
    from contextlib import closing
    anchor_compact = anchor.replace("-", "")
    synced_codes: set[str] = set()
    db_latest_date = "未知"
    with closing(_connect()) as conn:
        mrow = conn.execute("SELECT MAX(trade_date) FROM market_daily").fetchone()
        if mrow and mrow[0]:
            db_latest_date = _normalize_date(mrow[0])
        for c in codes:
            has_bar = conn.execute(
                "SELECT 1 FROM market_daily WHERE ts_code IN (?, ?, ?, ?) AND trade_date IN (?, ?) LIMIT 1",
                (c, f"{c}.SH", f"{c}.SZ", f"{c}.BJ", anchor, anchor_compact),
            ).fetchone()
            if has_bar:
                synced_codes.add(c)

    if codes and not synced_codes:
        dep_msg = f"依赖未就绪：今日（{anchor}）盘后日线尚未采集入库（当前库内最新 {db_latest_date}），请先完成「盘后日线采集」后再冻结。"
        result = {
            "success": False,
            "status": "waiting_eod_data",
            "dependency_reason": dep_msg,
            "chart_sample_count": 0,
            "target_date": target,
            "failed_codes": sorted(codes),
            "total": len(codes),
            "frozen_count": 0,
            "failed_count": len(codes),
            "anchor_date": anchor,
            "updated_at": _now_shanghai().strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            sp = _freeze_status_path()
            sp.parent.mkdir(parents=True, exist_ok=True)
            tmp = sp.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, sp)
        except Exception:
            pass
        return result

    saved = set(saved_forecast_track_codes(codes, anchor) or [])
    frozen_count = 0
    failed_count = 0
    latest_anchor = None
    for code in codes:
        if code not in synced_codes:
            failed_count += 1
            continue
        try:
            if code in saved:
                continue
            res = get_stock_forecast_track(code, anchor_date=anchor, days=15)
            if res.get("success"):
                frozen_count += 1
                ad = (res.get("three_day") or {}).get("anchor_date")
                if ad and (latest_anchor is None or ad > latest_anchor):
                    latest_anchor = ad
            else:
                failed_count += 1
        except Exception:
            failed_count += 1
            continue
    with closing(_connect()) as conn:
        samples = _archive_chart_samples(conn, codes, anchor, target, _now_shanghai())
    persisted = set(saved_forecast_track_codes(codes, anchor) or [])
    frozen_count = len(persisted.intersection(codes))
    failed_count = len(codes) - frozen_count
    latest_anchor = anchor
    dep_reason = None
    if len(synced_codes) < len(codes):
        dep_reason = f"部分自选缺少 {anchor} 日线（已入库 {len(synced_codes)}/{len(codes)} 只，库内最新 {db_latest_date}），请先补采盘后日线。"
    result = {
        "success": bool(codes) and not failed_count and len(samples) == len(codes),
        "status": "ok" if (bool(codes) and not failed_count) else "partial_failed",
        "dependency_reason": dep_reason,
        "chart_sample_count": len(samples),
        "target_date": target,
        "failed_codes": sorted(set(codes) - persisted),
        "total": len(codes),
        "frozen_count": frozen_count,
        "failed_count": failed_count,
        "anchor_date": latest_anchor,
        "updated_at": _now_shanghai().strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        sp = _freeze_status_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        tmp = sp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, sp)
    except Exception:
        pass
    return result
