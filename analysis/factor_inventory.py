"""Read-only inventory for development research and forecast inputs.

The inventory is deliberately separate from scoring and prediction.  It makes
the first implementation step in the multifactor plan executable: enumerate
what the current code reads, where the value is expected to come from, and
which point-in-time/permission/coverage facts are still unknown.

No provider, database, clock, or model is accessed here. Development use of
locally available data is separate from historical point-in-time verification:
an unknown PIT field is not a permission denial and does not block development
research. Callers may attach audited evidence from a separate source, but
missing evidence never turns into a fabricated value or verified replay status.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from typing import Any, Iterable, Mapping


INVENTORY_SCHEMA_VERSION = "lumo-factor-source-inventory-v3"


def _binding(
    factor_id: str,
    *,
    family: str,
    role: str,
    target: str,
    horizon: str,
    runtime_entry: str,
    raw_fields: Iterable[str],
    transform: str,
    artifact_role: str = "candidate_feature_input",
    source_id: str = "unknown",
    dataset: str = "unknown",
    overlap: Iterable[str] = (),
    prerequisites: Iterable[str] = (),
    status: str = "data_unverified",
) -> dict[str, Any]:
    return {
        "factor_id": factor_id,
        "family": family,
        "production_role": role,
        "target": target,
        "horizon": horizon,
        "runtime_entry": runtime_entry,
        "artifact_role": artifact_role,
        "raw_fields": list(raw_fields),
        "transform": transform,
        "source_id": source_id,
        "dataset": dataset,
        "event_time_semantics": "unknown",
        "provider_first_seen_at": None,
        "ingested_at": None,
        "usable_at": None,
        "history_start": None,
        "history_end": None,
        "coverage_rows": None,
        "coverage_status": "unknown",
        "permission_status": "unknown",
        "pit_status": "unknown",
        "development_use_status": "usable_when_present",
        "historical_replay_status": "history_asof_pending",
        "status": status,
        "missing_reasons": list(prerequisites),
        "overlap": list(overlap),
    }


DEFAULT_FACTOR_BINDINGS: tuple[dict[str, Any], ...] = (
    _binding(
        "daily_p0_ohlcv",
        family="price_volume",
        role="formal_daily_input",
        target="three_day_direction_and_reference_return",
        horizon="1d/3d",
        runtime_entry="analysis.factors.daily.compute_daily_factors",
        raw_fields=("date", "open", "high", "low", "close", "volume", "amount"),
        transform="daily-p0-v1 registry: return_3d/5d/20d, MA20 deviation, ATR14 ratio, log volatility20",
        dataset="ohlcv",
        overlap=("B1 daily baseline", "five-minute OHLCV-derived features"),
        prerequisites=("source_contract", "adjustment_basis", "row-level availability time", "history coverage"),
    ),
    _binding(
        "daily_b1_baseline",
        family="price_volume",
        role="formal_three_day_baseline",
        target="next_three_valid_stock_bars_v1",
        horizon="3 valid stock bars",
        runtime_entry="analysis.daily_forecast_service",
        raw_fields=("close", "high", "low", "volume", "amount", "trade_date"),
        transform="existing B1 baseline/drift path; this inventory does not alter its formula",
        dataset="ohlcv",
        overlap=("daily_p0_ohlcv", "daily factor registry"),
        prerequisites=("mature label", "calendar", "adjustment metadata", "point-in-time input"),
    ),
    _binding(
        "intraday_5m_model_inputs",
        family="intraday_price_volume",
        role="formal_five_minute_input",
        target="same_session_five_minute_direction/price/interval",
        horizon="5m",
        runtime_entry="analysis.intraday_calibrated_model",
        raw_fields=("bar timestamp", "open", "high", "low", "close", "volume", "amount"),
        transform="existing calibrated 5-minute feature path; no new factor is added here",
        dataset="intraday_ohlcv",
        overlap=("daily_p0_ohlcv", "intraday technical features"),
        prerequisites=("bar clock", "same-session eligibility", "source receipt cutoff", "mature intraday label"),
    ),
    _binding(
        "moneyflow_v25",
        family="capital_flow",
        role="legacy_scoring_sidecar",
        target="capital_flow_state_and_risk_context",
        horizon="1d/3d",
        runtime_entry="analysis.factor_history.load_moneyflow_factors",
        raw_fields=("trade_date", "ts_code", "net_amount", "net_amount_rate", "top_n"),
        transform="main_net_rate, main_net_amount, main_in_days3",
        source_id="moneyflow_dc",
        dataset="moneyflow",
        overlap=("sentiment", "volume/amount-derived signals"),
        prerequisites=("provider first-seen time", "historical permissions", "coverage by code/date"),
    ),
    _binding(
        "futures_rank_v25",
        family="market_risk",
        role="legacy_scoring_sidecar",
        target="market_risk_context",
        horizon="1d/3d",
        runtime_entry="analysis.factor_history.load_futures_regime",
        raw_fields=("variety", "report_date", "aggregate.summary.net", "aggregate.summary.net_chg"),
        transform="IF/IH/IC/IM net change and rolling three published days",
        source_id="futures_rank",
        dataset="kv_cache",
        overlap=("market_cycle", "capital-flow context"),
        prerequisites=("published-at semantics", "variety completeness", "historical source rights"),
    ),
    _binding(
        "review_information_sentiment_70",
        family="information_sentiment",
        role="formal_research_ranking",
        target="research_ranking_context",
        horizon="current anchor/1d",
        runtime_entry="analysis.decision_framework.build_decision_assessment",
        raw_fields=("scores.events", "scores.sentiment", "scores.sector", "scores.fundamental", "scores.dragon_tiger", "review_evidence"),
        transform="INFO_WEIGHTS grouped score; final composite retains the existing 70% allocation",
        dataset="review_evidence_and_score_data",
        overlap=("news/events", "sector", "fundamental", "sentiment"),
        prerequisites=("original evidence", "public_at", "provider_first_seen_at", "dedup/version chain"),
    ),
    _binding(
        "review_technical_20",
        family="technical_and_momentum",
        role="formal_research_ranking",
        target="research_ranking_context",
        horizon="1d/3d",
        runtime_entry="analysis.decision_framework.build_decision_assessment",
        raw_fields=("scores.technical", "scores.quantitative", "scores.momentum", "scores.volume_health", "scores.liquidity", "details.price_changes", "details.technical"),
        transform="TECH_WEIGHTS grouped score; final composite retains the existing 20% allocation",
        dataset="score_data_and_ohlcv",
        overlap=("daily_p0_ohlcv", "intraday_5m_model_inputs"),
        prerequisites=("adjustment basis", "bar completeness", "feature version"),
    ),
    _binding(
        "review_market_cycle_10",
        family="market_cycle",
        role="formal_research_ranking",
        target="research_ranking_context",
        horizon="current anchor/3d",
        runtime_entry="analysis.decision_framework.build_decision_assessment",
        raw_fields=("market_pulse.level", "market_pulse.as_of", "calendar_effect.score", "calendar_effect.available"),
        transform="regime score with optional evidence-gated seasonality; final composite retains the existing 10% allocation",
        dataset="market_pulse_and_index_history",
        overlap=("futures_rank_v25", "sector breadth candidate"),
        prerequisites=("index source", "calendar version", "same-month history", "point-in-time availability"),
    ),
    _binding(
        "h05_industry_breadth_3d",
        family="industry_participation",
        role="research_candidate_shadow_only",
        target="next_3_valid_stock_bars_v1_nonflat_condition_direction_increment_over_return_3d_only",
        horizon="3 valid stock bars",
        runtime_entry="analysis.research.industry_breadth_observation.build_industry_breadth_observation",
        artifact_role="pit_feature_observation",
        raw_fields=("point_in_time_membership", "member_close", "member_trade_date", "member_adjustment_basis"),
        transform="exclude target; compute comparable member past-return up/flat/down breadth as an immutable PIT feature observation",
        dataset="industry_membership_and_ohlcv",
        overlap=("review_market_cycle_10", "sector score"),
        prerequisites=("PIT membership", "full member set", "comparable quotes", "calendar", "mature labels", "preregistered trial"),
        status="implemented_shadow_probe",
    ),
)

_H05_BINDING = next(row for row in DEFAULT_FACTOR_BINDINGS if row["factor_id"] == "h05_industry_breadth_3d")
_H05_BINDING["outcome_diagnostic_entry"] = "analysis.industry_breadth_diagnostics.build_industry_breadth_diagnostic"

_EVIDENCE_FIELDS = {
    "source_id", "dataset", "event_time_semantics", "provider_first_seen_at",
    "ingested_at", "usable_at", "history_start", "history_end", "coverage_rows",
    "coverage_status", "permission_status", "pit_status", "status", "missing_reasons",
}


def _normalise_evidence(evidence: Mapping[str, Any] | None) -> dict[str, Any]:
    if evidence is None:
        return {}
    if not isinstance(evidence, Mapping):
        raise TypeError("evidence must be a mapping keyed by factor_id")
    return dict(evidence)


def _derive_status(row: dict[str, Any]) -> str:
    if row["production_role"] == "research_candidate_shadow_only" and row.get("status") == "not_started":
        return "not_started"
    if row.get("permission_status") != "verified":
        return "unknown"
    if row.get("pit_status") != "verified":
        return "unknown"
    if row.get("coverage_status") != "verified":
        return "data_unverified"
    return "data_verified"


def _canonical_without_hash(payload: dict[str, Any]) -> bytes:
    body = deepcopy(payload)
    body.pop("content_sha256", None)
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def build_factor_inventory(
    *,
    evidence: Mapping[str, Mapping[str, Any]] | None = None,
    inventory_as_of: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic, read-only inventory with separate use and replay states.

    ``evidence`` is intentionally an optional external input.  It may contain
    audited source/coverage/PIT fields for a factor, but cannot add arbitrary
    factor rows or silently fill missing values.  The default result therefore
    describes code-declared inputs. Locally available data are usable for
    development research by project policy; source-contract and historical
    point-in-time evidence remain separate fields and are never fabricated.
    """
    if inventory_as_of is not None:
        try:
            parsed = datetime.fromisoformat(inventory_as_of.replace("Z", "+00:00"))
        except (TypeError, ValueError) as exc:
            raise ValueError("inventory_as_of must be an ISO timestamp") from exc
        if parsed.tzinfo is None:
            raise ValueError("inventory_as_of must include a timezone")
        inventory_as_of = parsed.astimezone(timezone.utc).isoformat(timespec="seconds")

    evidence_by_id = _normalise_evidence(evidence)
    rows: list[dict[str, Any]] = []
    for template in DEFAULT_FACTOR_BINDINGS:
        row = deepcopy(template)
        supplied = evidence_by_id.get(row["factor_id"])
        if supplied is not None:
            if not isinstance(supplied, Mapping):
                raise TypeError(f"evidence[{row['factor_id']}] must be an object")
            for key, value in supplied.items():
                if key in _EVIDENCE_FIELDS:
                    row[key] = deepcopy(value)
            if supplied.get("status") == "data_verified" and not all(
                row.get(field) == "verified" for field in ("permission_status", "pit_status", "coverage_status")
            ):
                row["status"] = "unknown"
        row["status"] = _derive_status(row)
        row["development_use_status"] = "usable_when_present"
        row["raw_ingested_status"] = (
            "observed" if isinstance(row.get("coverage_rows"), int) and row["coverage_rows"] > 0
            else "unknown"
        )
        row["feature_computability_status"] = (
            "computable" if row.get("coverage_status") == "verified" else "unknown"
        )
        row["confirmatory_eligibility_status"] = row["status"]
        row["historical_replay_status"] = (
            "verified" if row.get("pit_status") == "verified" else "history_asof_pending"
        )
        if row["status"] == "data_verified":
            row["missing_reasons"] = []
        elif not isinstance(row.get("missing_reasons"), list):
            row["missing_reasons"] = ["evidence_incomplete"]
        row["missing_reasons"] = sorted({str(item) for item in row["missing_reasons"] if str(item).strip()})
        rows.append(row)

    rows.sort(key=lambda item: item["factor_id"])
    summary = {
        "total": len(rows),
        "development_usable_when_present": len(rows),
        "historical_replay_verified": sum(row["historical_replay_status"] == "verified" for row in rows),
        "data_verified": sum(row["status"] == "data_verified" for row in rows),
        "data_unverified": sum(row["status"] == "data_unverified" for row in rows),
        "unknown": sum(row["status"] == "unknown" for row in rows),
        "not_started": sum(row["status"] == "not_started" for row in rows),
        "formal_inputs": sum(row["production_role"].startswith("formal_") for row in rows),
        "research_only": sum(not row["production_role"].startswith("formal_") for row in rows),
    }
    result = {
        "schema_version": INVENTORY_SCHEMA_VERSION,
        "inventory_as_of": inventory_as_of,
        "scope": "read_only_code_and_attached_evidence; no_scoring_change",
        "development_data_policy": {
            "status": "usable_when_present",
            "basis": "project_owner_development_policy",
            "meaning": "本地已有的真实数据可用于开发环境研判与研究；未购买证券接口本身不会把数据判为不可用。",
            "pit_is_authorization": False,
            "historical_replay_meaning": "PIT 只表示历史锚点当时是否已能取得该数据；未核验只限制历史回放结论，不代表数据被拒绝。",
        },
        "status_semantics": {
            "data_verified": "source and historical replay evidence are verified for the declared scope",
            "data_unverified": "code path exists but declared coverage or evidence is incomplete",
            "unknown": "verification evidence is incomplete; this is not a denial of development use. Do not claim historical point-in-time replay.",
            "not_started": "candidate is only registered and has no implementation/evidence",
        },
        "field_semantics": {
            "permission_status": "第三方使用范围核验字段；与项目负责人确认的本地开发使用分开。",
            "pit_status": "历史锚点可用时间核验字段；不是授权状态。",
            "development_use_status": "本地已取得的数据在开发环境中的使用状态。",
        },
        "factors": rows,
        "summary": summary,
    }
    result["content_sha256"] = hashlib.sha256(_canonical_without_hash(result)).hexdigest()
    return result


__all__ = ["DEFAULT_FACTOR_BINDINGS", "INVENTORY_SCHEMA_VERSION", "build_factor_inventory"]
