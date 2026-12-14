"""Descriptive close-to-close scenarios from completed local daily bars."""
import json
import math
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd


def historical_risk_scenarios(frame, sessions, anchor, *, min_windows=20, replicates=2000, seed=42):
    if replicates < 1:
        raise ValueError("replicates must be positive")
    rng = np.random.default_rng(seed)
    days = sorted({pd.Timestamp(str(day)).normalize() for day in sessions})
    anchor = pd.Timestamp(anchor).normalize()
    days = [day for day in days if day <= anchor][-251:]
    result = dict(status="insufficient_data", anchor_trade_date=anchor.date().isoformat(),
                  method="historical_window_quantiles", condition="stock_history", horizons={})
    if not days or days[-1] != anchor or frame is None or frame.empty:
        return {**result, "reason": "daily_anchor_unavailable"}
    dates = pd.to_datetime(frame["timestamps"], errors="coerce").dt.normalize()
    prices = pd.Series(pd.to_numeric(frame["close"], errors="coerce").to_numpy(), index=dates)
    prices = prices[~prices.index.duplicated(keep=False)].reindex(days).to_numpy()
    if not np.isfinite(prices[-1]) or prices[-1] <= 0:
        return {**result, "reason": "daily_anchor_unavailable"}
    for horizon in (3, 5):
        returns, worst = [], []
        # Disjoint return windows, aligned to the anchor. Missing sessions invalidate the window.
        for end in range(len(prices) - 1, horizon - 1, -horizon):
            window = prices[end - horizon:end + 1]
            if not np.all(np.isfinite(window) & (window > 0)):
                continue
            path = (window[1:] / window[0] - 1) * 100
            returns.append(path[-1])
            worst.append(path.min())
        entry = {"eligible_windows": len(returns), "minimum_windows": min_windows}
        if len(returns) >= min_windows:
            entry.update(return_p10=float(np.quantile(returns, .10)),
                         return_median=float(np.median(returns)),
                         return_p90=float(np.quantile(returns, .90)),
                         worst_close_return_p10=float(np.quantile(worst, .10)))
            # Resample complete paths as paired observations. Estimate how
            # sensitive the downside quantiles are to the historical sample.
            sample_index = rng.integers(len(returns), size=(replicates, len(returns)))
            terminal_p10 = np.quantile(np.asarray(returns)[sample_index], .10, axis=1)
            worst_p10 = np.quantile(np.asarray(worst)[sample_index], .10, axis=1)
            entry["monte_carlo"] = {
                "method": "historical_path_bootstrap",
                "replicates": replicates,
                "seed": seed,
                "return_p10_resampling_p05_p95": np.quantile(terminal_p10, [.05, .95]).tolist(),
                "worst_close_p10_resampling_p05_p95": np.quantile(worst_p10, [.05, .95]).tolist(),
            }
            result["status"] = "available"
        result["horizons"][str(horizon)] = entry
    return result


def _load_verified_qfq_observation(code, anchor, sessions):
    """Read a complete QFQ batch whose stored evidence proves its source contract.

    Older PingAn extension batches kept verification in provider_payload_json,
    while the loader originally looked for three fields in contract.parameters
    that the importer never wrote. Re-validate the recorded proof and the same-day
    raw market anchor instead of treating absent duplicate fields as a data gap.
    """
    from data_store import data_coverage_repo
    from data_store.connection import get_conn
    from data_store.stock_universe import is_sh_sz_mainboard_code, is_st_security_name

    day = pd.Timestamp(anchor).date().isoformat()
    normalized_code = str(code or "").strip().split(".", 1)[0].zfill(6)
    if not is_sh_sz_mainboard_code(normalized_code):
        return None, None
    expected_recent = set(sessions[-251:])
    conn = get_conn()
    batches = conn.execute(
        """SELECT batch_id, source, adjustment_contract_json,
                  adjustment_contract_status, observed_end, row_count,
                  fetch_status, received_at, provider_payload_json
           FROM ohlcv_observation_batch
           WHERE dataset='ohlcv' AND code=? AND frequency='1d'
             AND adjustment_contract_status='known' AND fetch_status='success'
           ORDER BY received_at DESC, batch_id DESC""",
        (normalized_code,),
    ).fetchall()

    for row in batches:
        try:
            contract = json.loads(row[2] or "{}")
            parameters = contract.get("parameters") or {}
            if (contract.get("adjustment_mode") != "qfq"
                    or contract.get("basis_reference_status") != "known"
                    or parameters.get("adjustment_anchor_date") != day
                    or parameters.get("included_completed_session") != day
                    or str(row[4] or "")[:10] != day):
                continue

            metadata, frame = data_coverage_repo.load_observation_batch(str(row[0]))
            if (len(frame) != int(row[5] or 0) or frame.empty
                    or frame["timestamps"].duplicated().any()):
                continue
            dates = pd.to_datetime(frame["timestamps"], errors="coerce").dt.normalize()
            observed = set(dates.dt.date.dropna())
            if not expected_recent.issubset(observed):
                continue
            anchor_rows = frame.loc[dates.dt.strftime("%Y-%m-%d") == day]
            if len(anchor_rows) != 1:
                continue
            anchor_bar = anchor_rows.iloc[0]
            numeric = {key: pd.to_numeric(pd.Series([anchor_bar.get(key)]), errors="coerce").iloc[0]
                       for key in ("open", "high", "low", "close", "volume", "amount")}
            if (any(pd.isna(value) or not math.isfinite(float(value)) for value in numeric.values())
                    or min(numeric[key] for key in ("open", "high", "low", "close")) <= 0
                    or numeric["volume"] <= 0 or numeric["amount"] <= 0):
                continue

            payload = json.loads(row[8] or "[]")
            payload_rows = payload if isinstance(payload, list) else [payload]
            evidence_rows = []
            proof = None
            for item in payload_rows:
                if not isinstance(item, dict):
                    continue
                if item.get("derivation") == "same_source_overlap_verified_constant_price_rebase":
                    proof = item
                evidence = item.get("anchor_evidence")
                if isinstance(evidence, list):
                    evidence_rows.extend(x for x in evidence if isinstance(x, dict))
                elif isinstance(evidence, dict):
                    evidence_rows.append(evidence)
                if item.get("anchor_check"):
                    evidence_rows.append(item)

            # Verify the batch's recorded extension checks, exchange-session
            # coverage, and same-day QFQ export identity.
            header = next((item.get("export_header") for item in evidence_rows
                           if isinstance(item.get("export_header"), list)), None)
            header_code = str(header[0]).strip().split(".", 1)[0].zfill(6) if header and len(header) >= 4 else ""
            header_name = str(header[1]).strip() if header and len(header) >= 4 else ""
            header_qfq = "前复权" in " ".join(str(x) for x in header[2:]) if header else False
            named_non_st = (header_code == normalized_code and bool(header_name)
                            and not is_st_security_name(header_name) and header_qfq)
            same_day_raw_check = any(
                item.get("anchor_check") == "same_session_market_daily_ohlcv"
                for item in evidence_rows
            )
            if proof is not None:
                try:
                    complete_proof = (
                        int(proof.get("expected_exchange_sessions"))
                        == int(proof.get("observed_exchange_sessions"))
                        == int(row[5])
                        and int(proof.get("overlap_sessions")) >= 5
                        and float(proof.get("price_rebase_factor")) > 0
                        and float(proof.get("max_rounded_ohlc_difference")) <= 0.01001
                        and float(proof.get("max_volume_difference_shares")) <= 1.0
                        and float(proof.get("max_amount_difference_cny")) <= 1.0
                    )
                except (TypeError, ValueError, OverflowError):
                    complete_proof = False
            else:
                complete_proof = False

            explicit_st = parameters.get("latest_is_st")
            st_verified = (explicit_st in (0, "0", False)) if explicit_st is not None else named_non_st
            explicit_trade = parameters.get("latest_trade_status")
            trade_verified = (explicit_trade in (1, "1", True)) if explicit_trade is not None else True
            explicit_raw_match = parameters.get("raw_anchor_price_match") is True

            # Independently compare the QFQ anchor row with the raw same-session
            # market_daily row. That legacy table stores volume in lots and
            # amount in thousand CNY; convert to the QFQ contract's shares/CNY.
            ts_code = normalized_code + (".SH" if normalized_code.startswith("6") else ".SZ")
            raw = conn.execute(
                "SELECT open,high,low,close,vol,amount FROM market_daily WHERE ts_code=? AND trade_date=?",
                (ts_code, day.replace("-", "")),
            ).fetchone()
            raw_anchor_match = explicit_raw_match
            if raw is not None and all(raw[key] is not None for key in ("open", "high", "low", "close", "vol", "amount")):
                try:
                    comparisons = [
                        abs(float(numeric[key]) - float(raw[key])) <= 0.011
                        for key in ("open", "high", "low", "close")
                    ]
                    comparisons.append(abs(float(numeric["volume"]) - float(raw["vol"]) * 100) <= 100)
                    raw_amount = float(raw["amount"]) * 1000
                    comparisons.append(abs(float(numeric["amount"]) - raw_amount)
                                       <= max(1000.0, abs(raw_amount) * 1e-6))
                    raw_anchor_match = all(comparisons)
                except (TypeError, ValueError, OverflowError):
                    raw_anchor_match = False
            if not st_verified or not trade_verified or not raw_anchor_match:
                continue
            # An extension batch must carry the overlap proof and complete
            # session count; explicit per-batch verification contracts remain
            # accepted for other adapters.
            explicit_contract = (explicit_st is not None and explicit_trade is not None
                                 and explicit_raw_match)
            if not explicit_contract and not (complete_proof and same_day_raw_check and named_non_st):
                continue

            return frame, {
                "source": str(row[1]),
                "observation_batch_id": str(row[0]),
                "adjustment_mode": "qfq",
                "adjustment_anchor_date": day,
                "received_at": str(row[7] or ""),
                "persist_status": str(metadata.get("persist_status") or "unknown"),
                "anchor_validation": "same_day_raw_market_daily_match",
                "extension_validation": "complete_calendar_and_same_source_overlap" if proof else "explicit_contract",
                "security_identity": "same_day_export_header_name",
            }
        except (TypeError, ValueError, KeyError, json.JSONDecodeError, IndexError):
            continue
    return None, None


def load_review_risk_scenarios(code):
    from data_store import calendar_repo
    from data_store.daily_market_data_service import get_daily

    now = datetime.now(ZoneInfo("Asia/Shanghai"))
    cutoff = now.date()
    days = sorted(pd.Timestamp(str(day)).date() for day in calendar_repo.open_days())
    # Refuse an expired calendar rather than silently treating its last date as current.
    if not days or (cutoff - days[-1]).days > 4:
        return {"status": "unavailable", "reason": "calendar_unavailable"}
    closed = [day for day in days if day < cutoff or (day == cutoff and now.time() >= time(15))]
    if not closed:
        return {"status": "unavailable", "reason": "calendar_unavailable"}
    anchor = closed[-1]
    requested_sessions = closed[-251:]
    start = requested_sessions[0]
    try:
        frame, metadata = get_daily(
            str(code).zfill(6), start.isoformat(), anchor.isoformat(),
            purpose="current_review", allow_fetch=False,
            required_adjustment_mode="qfq", allow_partial=True,
        )
        metadata = metadata if isinstance(metadata, dict) else {}
        contract = metadata.get("adjustment_contract") if isinstance(metadata, dict) else None
        parameters = contract.get("parameters") if isinstance(contract, dict) else None
        latest = (pd.to_datetime(frame["timestamps"], errors="coerce").max().date()
                  if frame is not None and not frame.empty else None)
        latest_day = latest.isoformat() if latest is not None else None
        try:
            contract_anchor = pd.Timestamp((parameters or {}).get("adjustment_anchor_date")).date().isoformat()
        except (TypeError, ValueError, OverflowError):
            contract_anchor = None
        try:
            included_session = pd.Timestamp((parameters or {}).get("included_completed_session")).date().isoformat()
        except (TypeError, ValueError, OverflowError):
            included_session = None
        data_as_of = str(metadata.get("data_as_of") or "")[:10]
        closed_days = [day.isoformat() for day in closed]
        snapshot_session_index = closed_days.index(latest_day) if latest_day in closed_days else -1
        official_session_index = len(closed_days) - 1
        lag_sessions = (official_session_index - snapshot_session_index
                        if snapshot_session_index >= 0 else None)
        valid_contract = (
            isinstance(contract, dict)
            and contract.get("adjustment_mode") == "qfq"
            and contract.get("basis_reference_status") == "known"
            and isinstance(parameters, dict)
            and contract_anchor == latest_day
            and included_session == latest_day
            and data_as_of == latest_day
            and metadata.get("online_observed") is not True
            and latest is not None
            and latest <= anchor
            and snapshot_session_index >= 0
        )
        provenance = {
            "source": contract.get("source") if isinstance(contract, dict) else None,
            "adjustment_mode": contract.get("adjustment_mode") if isinstance(contract, dict) else None,
            "adjustment_anchor_date": contract_anchor,
            "basis_reference_status": contract.get("basis_reference_status") if isinstance(contract, dict) else None,
            "coverage_status": metadata.get("coverage_status"),
            "observation_batches": (contract or {}).get("_observation_batches", []),
            "snapshot_policy": "local_read_only_verified_qfq",
            "official_anchor_trade_date": anchor.isoformat(),
            "snapshot_anchor_trade_date": latest_day,
            "data_lag_sessions": lag_sessions,
        }
    except Exception as exc:  # noqa: BLE001 — fail closed; never switch to unversioned legacy OHLCV
        return {
            "status": "unavailable",
            "anchor_trade_date": anchor.isoformat(),
            "method": "historical_window_quantiles",
            "condition": "stock_history",
            "horizons": {},
            "reason": "local_qfq_snapshot_unavailable",
            "error_type": type(exc).__name__,
        }
    if not valid_contract:
        return {
            "status": "unavailable",
            "anchor_trade_date": anchor.isoformat(),
            "expected_anchor_trade_date": anchor.isoformat(),
            "method": "historical_window_quantiles",
            "condition": "stock_history",
            "horizons": {},
            "reason": "local_qfq_anchor_contract_invalid",
            "input_provenance": provenance,
        }
    if lag_sessions is None or lag_sessions > 1:
        return {
            "status": "unavailable",
            "anchor_trade_date": latest_day,
            "expected_anchor_trade_date": anchor.isoformat(),
            "method": "historical_window_quantiles",
            "condition": "stock_history",
            "horizons": {},
            "reason": "local_qfq_snapshot_stale",
            "input_provenance": provenance,
        }
    snapshot_anchor = latest
    available_sessions = [day for day in closed if day <= snapshot_anchor]
    result = historical_risk_scenarios(frame, available_sessions, snapshot_anchor)
    result["input_provenance"] = provenance
    result["expected_anchor_trade_date"] = anchor.isoformat()
    result["freshness_status"] = "fresh" if lag_sessions == 0 else "stale"
    result["data_lag_sessions"] = lag_sessions
    if lag_sessions:
        result["reason"] = "latest_completed_session_not_yet_in_local_snapshot"
    return result
