"""Cross-source QFQ adapter for exact, matured five-session outcomes.

Tencent's multi-session QFQ response is restricted to current review. This
adapter admits it to a historical outcome only when the target close is
anchored, the full requested window agrees with an independent source, and the
decision-time TDX anchor close also matches. Eastmoney QFQ is preferred; Sina
raw OHLCV is the fallback and must match Tencent after one constant scale for
all six sessions. It never writes canonical OHLCV; the result is an immutable
research observation.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
from zoneinfo import ZoneInfo

import pandas as pd

from data_store.stock_universe import is_sh_sz_mainboard_code, normalize_stock_code

_PRICE_FIELDS = ("open", "high", "low", "close")
_CONSENSUS_SOURCE = "qfq_consensus"
_EASTMONEY_CONTRACT_VERSION = "tencent-eastmoney-qfq-outcome-consensus-v1"
_SINA_CONTRACT_VERSION = "tencent-sina-qfq-outcome-consensus-v1"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def collect_verified_qfq_outcome(
    code: str,
    expected_dates: list[str],
    *,
    expected_anchor_close: float,
    frozen_tdx_anchor_batch: dict | None = None,
    persist: bool = True,
) -> dict:
    """Acquire and optionally persist an exact, two-source QFQ outcome range.

    ``expected_dates`` must contain the decision anchor followed by exactly
    five official exchange sessions. The target must be the providers' latest
    completed session, so prices cannot be adjusted using data after the
    measured outcome window.
    """
    digits = normalize_stock_code(code)
    dates = [str(day)[:10] for day in expected_dates]
    if not digits or not is_sh_sz_mainboard_code(digits):
        return {"status": "outside_sh_sz_mainboard"}
    if (len(dates) != 6 or dates != sorted(set(dates))
            or any(not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) for day in dates)):
        return {"status": "invalid_six_session_range"}
    start_day, target_day = dates[0], dates[-1]
    now = datetime.now(_SHANGHAI)
    if target_day != now.date().isoformat():
        return {"status": "target_not_current_provider_latest"}

    try:
        anchor_close = float(expected_anchor_close)
    except (TypeError, ValueError, OverflowError):
        return {"status": "invalid_frozen_tdx_anchor_close"}
    if not math.isfinite(anchor_close) or anchor_close <= 0:
        return {"status": "invalid_frozen_tdx_anchor_close"}

    from data_store.source_rights_gate import require_source_rights

    # The composite adapter uses only the owner's explicitly confirmed
    # internal-research scopes for both underlying providers.
    require_source_rights("tencent", "ohlcv", "historical_research", frequency="1d")
    require_source_rights("eastmoney", "ohlcv", "historical_research", frequency="1d")

    from data_store.tencent_qfq_source import fetch_daily_tencent_range
    from data_store.ohlcv_fetch import (
        ProviderTransportError,
        fetch_daily_eastmoney,
        fetch_daily_sina,
    )

    tencent = fetch_daily_tencent_range(
        digits, start_day, target_day, purpose="current_review",
    )
    tencent_observation = dict(tencent.attrs.get("provider_observation") or {})
    tencent_contract = dict(tencent_observation.get("adjustment_contract") or {})
    if (tencent.empty
            or tencent_observation.get("status") != "verified_range_anchor_current_review_only"
            or tencent_contract.get("adjustment_mode") != "qfq"
            or tencent_contract.get("basis_reference_status") != "known"
            or tencent_contract.get("basis_reference") != f"front_adjusted_as_of_{target_day}"):
        return {"status": "tencent_qfq_anchor_unverified"}

    second_source_id = "eastmoney"
    try:
        second_source = fetch_daily_eastmoney(
            digits, start_day, target_day, purpose="current_review",
        )
    except ProviderTransportError:
        second_source = None
    second_observation = dict(
        second_source.attrs.get("provider_observation") or {}
    ) if second_source is not None else {}
    if second_source is None or second_source.empty or not second_observation:
        require_source_rights("sina", "ohlcv", "historical_research", frequency="1d")
        second_source = fetch_daily_sina(
            digits, start_day, target_day, purpose="current_review",
        )
        second_source_id = "sina"
    second_observation = dict(second_source.attrs.get("provider_observation") or {})
    if second_source.empty:
        return {"status": f"{second_source_id}_range_unavailable"}
    second_contract_version = str(
        second_observation.get("provider_contract_version") or ""
    )
    second_endpoint = str(second_observation.get("provider_endpoint") or "")
    second_hash = str(second_observation.get("provider_response_sha256") or "").lower()
    second_latest = str(second_observation.get("provider_latest_date") or "")
    if (not second_contract_version or not second_endpoint
            or not _SHA256.fullmatch(second_hash)):
        return {"status": f"{second_source_id}_provenance_missing"}
    verification = (
        _EASTMONEY_CONTRACT_VERSION if second_source_id == "eastmoney"
        else _SINA_CONTRACT_VERSION
    )

    def normalize_days(frame: pd.DataFrame) -> pd.DataFrame | None:
        if "timestamps" not in frame.columns:
            return None
        result = frame.copy()
        result["_day"] = pd.to_datetime(result["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")
        if result["_day"].isna().any() or result["_day"].duplicated().any():
            return None
        return result.sort_values("_day").reset_index(drop=True)

    t = normalize_days(tencent)
    e = normalize_days(second_source)
    if t is None or e is None or t["_day"].tolist() != dates or e["_day"].tolist() != dates:
        return {"status": "provider_session_set_mismatch"}
    if (str(tencent_observation.get("provider_latest_date") or "") != target_day
            or (second_latest or str(e["_day"].iloc[-1])) != target_day):
        return {"status": "provider_latest_date_mismatch"}

    comparisons = []
    max_price_difference = 0.0
    max_volume_difference = 0.0
    raw_scale = None
    if second_source_id == "sina":
        try:
            raw_scale = float(t.iloc[-1]["close"]) / float(e.iloc[-1]["close"])
        except (TypeError, ValueError, ZeroDivisionError, OverflowError):
            return {"status": "sina_raw_scale_invalid"}
        if not math.isfinite(raw_scale) or raw_scale <= 0:
            return {"status": "sina_raw_scale_invalid"}
    for index, day in enumerate(dates):
        trow, erow = t.iloc[index], e.iloc[index]
        diffs = {}
        for field in _PRICE_FIELDS:
            try:
                tv, ev = float(trow[field]), float(erow[field])
            except (TypeError, ValueError, OverflowError):
                return {"status": "provider_numeric_field_invalid", "trade_date": day, "field": field}
            if not math.isfinite(tv) or not math.isfinite(ev) or min(tv, ev) <= 0:
                return {"status": "provider_numeric_field_invalid", "trade_date": day, "field": field}
            if raw_scale is not None:
                ev *= raw_scale
            diffs[field] = round(abs(tv - ev), 8)
            max_price_difference = max(max_price_difference, diffs[field])
        try:
            tv, ev = float(trow["volume"]), float(erow["volume"])
        except (TypeError, ValueError, OverflowError):
            return {"status": "provider_volume_invalid", "trade_date": day}
        if not math.isfinite(tv) or not math.isfinite(ev) or min(tv, ev) < 0:
            return {"status": "provider_volume_invalid", "trade_date": day}
        volume_difference = round(abs(tv - ev), 4)
        max_volume_difference = max(max_volume_difference, volume_difference)
        comparisons.append({
            "trade_date": day,
            "absolute_ohlc_differences": diffs,
            "absolute_volume_difference_shares": volume_difference,
        })
    if max_price_difference > 0.011 or max_volume_difference > 100.01:
        return {
            "status": f"cross_source_qfq_conflict_{second_source_id}",
            "max_price_difference": max_price_difference,
            "max_volume_difference_shares": max_volume_difference,
            "comparisons": comparisons,
        }
    if (abs(float(t.iloc[0]["close"]) - anchor_close) > 0.00101
            or tencent_contract.get("parameters", {}).get("raw_anchor_price_match") is not True):
        return {"status": "frozen_tdx_or_raw_anchor_mismatch"}

    tencent_hash = str(tencent_observation.get("response_sha256") or "").lower()
    if not _SHA256.fullmatch(tencent_hash):
        return {"status": "provider_response_hash_missing"}

    frame = t.loc[:, ["timestamps", "open", "high", "low", "close", "volume"]].copy()
    frame["amount"] = None
    raw_parameters = tencent_contract.get("parameters") or {}
    received_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    contract = {
        "provider": (
            "tencent_eastmoney_qfq_consensus" if second_source_id == "eastmoney"
            else "tencent_sina_qfq_consensus"
        ),
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": f"front_adjusted_as_of_{target_day}",
        "parameters": {
            "frequency": "1d",
            "adjustment_anchor_date": target_day,
            "included_completed_session": target_day,
            "verification": verification,
            "research_outcome_only": True,
            "source_ids": ["tencent", second_source_id],
            "source_contract_versions": {
                "tencent": tencent_observation.get("provider_contract_version"),
                second_source_id: second_contract_version,
            },
            "provider_endpoints": {
                "tencent": tencent_observation.get("endpoint"),
                second_source_id: second_endpoint,
            },
            "provider_response_sha256": {
                "tencent": tencent_hash,
                second_source_id: second_hash,
            },
            "provider_latest_dates": {
                "tencent": tencent_observation.get("provider_latest_date"),
                second_source_id: second_latest or target_day,
            },
            "matched_session_dates": dates,
            "matched_session_count": len(dates),
            "cross_source_match": (
                "exact_ohlc_and_volume_within_tick_tolerance" if second_source_id == "eastmoney"
                else "tencent_qfq_matches_sina_raw_after_constant_scale"
            ),
            "cross_source_scale": raw_scale,
            "max_absolute_price_difference": round(max_price_difference, 8),
            "max_absolute_volume_difference_shares": round(max_volume_difference, 4),
            "frozen_tdx_anchor_close": anchor_close,
            "frozen_tdx_anchor_close_match": True,
            "frozen_tdx_anchor_batch_id": (frozen_tdx_anchor_batch or {}).get("batch_id"),
            "frozen_tdx_anchor_payload_sha256": (frozen_tdx_anchor_batch or {}).get("payload_sha256"),
            "raw_anchor_source_id": raw_parameters.get("raw_anchor_source_id"),
            "raw_anchor_batch_id": raw_parameters.get("raw_anchor_batch_id"),
            "raw_anchor_payload_sha256": raw_parameters.get("raw_anchor_payload_sha256"),
            "raw_anchor_trade_date": target_day,
            "raw_anchor_price_match": True,
            "turnover_status": "not_required_for_five_day_ohlc_outcome",
        },
    }
    comparisons_json = comparisons

    from data_store.data_coverage_repo import payload_sha256, record_observation_only
    from data_store.connection import get_conn

    current_payload_hash = payload_sha256(frame)
    conn = get_conn()
    existing = conn.execute(
        """SELECT batch_id,payload_sha256,adjustment_contract_json
           FROM ohlcv_observation_batch
           WHERE dataset='ohlcv' AND frequency='1d' AND source=? AND code=?
             AND fetch_status='success' AND observed_end>=?
             AND json_extract(adjustment_contract_json,'$.parameters.verification')=?
             AND json_extract(adjustment_contract_json,'$.parameters.adjustment_anchor_date')=?
           ORDER BY received_at DESC,batch_id DESC""",
        (_CONSENSUS_SOURCE, digits, f"{target_day} 00:00:00", verification, target_day),
    ).fetchall()
    if existing:
        if existing[0]["payload_sha256"] == current_payload_hash:
            return {
                "status": "reused", "batch_id": existing[0]["batch_id"],
                "rows": len(frame), "payload_sha256": current_payload_hash,
                "source_ids": ["tencent", second_source_id],
                "comparisons": comparisons_json,
            }
        return {
            "status": "conflicting_existing_consensus_preserved",
            "batch_id": existing[0]["batch_id"],
            "existing_payload_sha256": existing[0]["payload_sha256"],
            "new_payload_sha256": current_payload_hash,
        }
    if not persist:
        return {
            "status": "verified_dry_run", "rows": len(frame),
            "payload_sha256": current_payload_hash,
            "source_ids": ["tencent", second_source_id],
            "adjustment_contract": contract,
            "comparisons": comparisons_json,
        }
    batch_id = record_observation_only(
        code=digits, frequency="1d", source=_CONSENSUS_SOURCE,
        adjustment_contract=contract, requested_start=start_day,
        requested_end=target_day, received_at=received_at, frame=frame,
        provider_contract_version=verification,
        provider_payload=[{
            "verification": verification,
            "source_ids": ["tencent", second_source_id],
            "comparisons": comparisons_json,
        }],
    )
    return {
        "status": "written", "batch_id": batch_id, "rows": len(frame),
        "payload_sha256": current_payload_hash,
        "source_ids": ["tencent", second_source_id],
        "comparisons": comparisons_json,
        "adjustment_contract": contract,
    }
