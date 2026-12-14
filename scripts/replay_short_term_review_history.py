#!/usr/bin/env python3
"""Create an isolated, explicitly retrospective 1-5 day research replay.

This script never writes to canonical OHLCV or forecast/sample-ledger tables.
It reads one known-basis source batch, verifies it against the stored exchange
calendar, and writes a JSON artifact below ``$KRONOS_USER_DIR/research``.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

import pandas as pd


DEFAULT_BATCH = "8072b4d6-eca9-4339-b225-05e18927eb27"
INDEX_NAMES = {
    "000001.SH": "上证指数",
    "000300.SH": "沪深300",
    "000852.SH": "中证1000",
    "399303.SZ": "国证2000",
}


def _clean_number(value: Any) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if pd.notna(number) and abs(number) != float("inf") else None


def _load_batch(conn: sqlite3.Connection, batch_id: str, code: str) -> tuple[dict, dict, pd.DataFrame]:
    row = conn.execute(
        "SELECT * FROM ohlcv_observation_batch WHERE batch_id=? AND code=? AND frequency='1d'",
        (batch_id, code),
    ).fetchone()
    if row is None:
        raise SystemExit(f"source batch not found: {batch_id} / {code}")
    batch = dict(row)
    contract = json.loads(batch.get("adjustment_contract_json") or "{}")
    parameters = contract.get("parameters") if isinstance(contract.get("parameters"), dict) else {}
    source = str(batch.get("source") or "")
    adjustment_anchor = str(parameters.get("adjustment_anchor_date") or "")
    basis_reference = str(contract.get("basis_reference") or "")
    if not (
        source in {"pingan_terminal", "baostock"}
        and batch.get("adjustment_contract_status") == "known"
        and contract.get("adjustment_mode") == "qfq"
        and contract.get("basis_reference_status") == "known"
        and adjustment_anchor
        and basis_reference == f"front_adjusted_as_of_{adjustment_anchor}"
        and batch.get("fetch_status") == "success"
    ):
        raise SystemExit("source batch does not meet a known-basis PingAn/BaoStock QFQ contract")

    bars = pd.read_sql_query(
        "SELECT ts,open,high,low,close,volume,amount FROM ohlcv_observation_bar "
        "WHERE batch_id=? ORDER BY ts",
        conn,
        params=(batch_id,),
    )
    if bars.empty or len(bars) != int(batch.get("row_count") or 0):
        raise SystemExit("source batch row count does not match its stored manifest")
    bars["date"] = pd.to_datetime(bars["ts"], errors="coerce").dt.strftime("%Y-%m-%d")
    if bars["date"].isna().any() or bars["date"].duplicated().any():
        raise SystemExit("source batch has invalid or duplicate dates")
    numeric_cols = ["open", "high", "low", "close", "volume"]
    bars[numeric_cols] = bars[numeric_cols].apply(pd.to_numeric, errors="coerce")
    values = bars[numeric_cols].to_numpy(dtype=float)
    if not pd.notna(values).all():
        raise SystemExit("source batch contains null/non-numeric required OHLCV")
    if (
        (bars[["open", "high", "low", "close"]] <= 0).any().any()
        or (bars["volume"] < 0).any()
        or (bars["high"] < bars[["open", "close", "low"]].max(axis=1)).any()
        or (bars["low"] > bars[["open", "close", "high"]].min(axis=1)).any()
    ):
        raise SystemExit("source batch failed OHLCV validity checks")
    return batch, contract, bars.reset_index(drop=True)


def _calendar_dates(conn: sqlite3.Connection, month: str) -> list[str]:
    year, month_number = month.split("-")
    start, end = f"{year}{month_number}01", f"{year}{month_number}31"
    rows = conn.execute(
        "SELECT cal_date FROM trade_calendar WHERE is_open=1 AND cal_date BETWEEN ? AND ? ORDER BY cal_date",
        (start, end),
    ).fetchall()
    return [f"{value[:4]}-{value[4:6]}-{value[6:8]}" for (value,) in rows]


def _index_context(conn: sqlite3.Connection, as_of: str) -> tuple[str, dict[str, list[str]]]:
    from analysis.market_regime import classify_style_regime, trailing_changes

    compact = as_of.replace("-", "")
    metrics: dict[str, dict[str, float | None]] = {}
    observed_sources: dict[str, list[str]] = {}
    for code, name in INDEX_NAMES.items():
        rows = conn.execute(
            "SELECT trade_date,close FROM market_daily WHERE ts_code=? AND trade_date<=? "
            "ORDER BY trade_date DESC LIMIT 40",
            (code, compact),
        ).fetchall()
        rows.reverse()
        closes = [_clean_number(close) for _day, close in rows]
        changes = trailing_changes(closes, (5, 20)) if rows else {"chg_5d": None, "chg_20d": None}
        metrics[name] = changes

        source_rows = conn.execute(
            "SELECT DISTINCT source_id FROM market_data_observation "
            "WHERE dataset='market_index_daily' AND instrument=? AND event_at<=? "
            "AND event_at>=? ORDER BY source_id",
            (code, f"{as_of} 23:59:59", f"{as_of[:4]}-10-01"),
        ).fetchall()
        observed_sources[name] = [str(source) for (source,) in source_rows if source]

    regime = classify_style_regime(metrics).get("style_regime", "unknown")
    return str(regime), observed_sources


def build_replay(conn: sqlite3.Connection, code: str, month: str, batch_id: str) -> dict:
    from analysis.short_term_data_driven_engine import build_short_term_data_driven_review

    batch, contract, bars = _load_batch(conn, batch_id, code)
    expected_days = _calendar_dates(conn, month)
    month_bars = bars[bars["date"].str.startswith(month + "-")]
    actual_days = month_bars["date"].tolist()
    if not expected_days:
        raise SystemExit(f"official trade calendar is unavailable for {month}")
    if actual_days != expected_days:
        missing = sorted(set(expected_days) - set(actual_days))
        unexpected = sorted(set(actual_days) - set(expected_days))
        raise SystemExit(f"month coverage mismatch; missing={missing}, unexpected={unexpected}")

    output_rows = []
    for position, as_of in enumerate(actual_days):
        history = bars.loc[bars["date"] <= as_of, ["date", "open", "high", "low", "close", "volume"]].copy()
        regime, regime_sources = _index_context(conn, as_of)
        review = build_short_term_data_driven_review(
            stock_code=code,
            stock_name="士兰微" if code == "600460" else code,
            historical_data=history,
            historical_source=f"{batch['source']}_qfq_raw_only_retrospective_replay",
            score_data={},
            market_pulse={"regime": regime},
        )
        calibration = review.get("calibration") if isinstance(review.get("calibration"), dict) else {}
        horizon = str(calibration.get("primary_horizon") or "5d")
        primary = calibration.get(horizon) if isinstance(calibration.get(horizon), dict) else {}
        date_range = primary.get("date_range") if isinstance(primary.get("date_range"), dict) else {}
        oos = primary.get("walk_forward_oos") if isinstance(primary.get("walk_forward_oos"), dict) else {}
        factors = primary.get("factors") if isinstance(primary.get("factors"), list) else []
        source_position = int(bars.index[bars["date"] == as_of][0])
        future_position = source_position + 5
        forward_return = None
        forward_as_of = None
        if future_position < len(bars):
            anchor_close = float(bars.iloc[source_position]["close"])
            future_close = float(bars.iloc[future_position]["close"])
            forward_return = round((future_close / anchor_close - 1.0) * 100.0, 4)
            forward_as_of = str(bars.iloc[future_position]["date"])
        action = review.get("action_summary") if isinstance(review.get("action_summary"), dict) else {}
        output_rows.append({
            "as_of": as_of,
            "input_bar_count": len(history),
            "primary_horizon": horizon,
            "training_samples": date_range.get("realized_samples"),
            "training_start": date_range.get("train_start"),
            "training_end": date_range.get("train_end"),
            "active_factor_count": primary.get("active_factor_count"),
            "active_factors": [str(factor.get("label")) for factor in factors
                               if isinstance(factor, dict) and factor.get("status") == "active"],
            "historical_percentile": primary.get("composite_percentile"),
            "oos_days": oos.get("oos_days"),
            "oos_rank_ic": oos.get("oos_rank_ic"),
            "oos_spread_pct": oos.get("spread_pct"),
            "oos_validation_status": oos.get("validation_status"),
            "market_regime": regime,
            "market_index_sources": regime_sources,
            "action_code": action.get("code"),
            "action_label": action.get("label"),
            "forward_5d_as_of": forward_as_of,
            "forward_5d_return_pct": forward_return,
            "forward_5d_label_basis": "anchor_close_to_fifth_following_exchange_close",
        })

    return {
        "schema_version": "retrospective-short-term-replay-v1",
        "origin": "retrospective_replay",
        "code": code,
        "name": "士兰微" if code == "600460" else code,
        "month": month,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "source": batch.get("source"),
        "source_batch_id": batch.get("batch_id"),
        "source_contract_status": batch.get("adjustment_contract_status"),
        "source_persist_status": batch.get("persist_status"),
        "adjustment_mode": contract.get("adjustment_mode"),
        "adjustment_anchor": (contract.get("parameters") or {}).get("adjustment_anchor_date"),
        "observed_start": batch.get("observed_start"),
        "observed_end": batch.get("observed_end"),
        "source_row_count": batch.get("row_count"),
        "expected_trading_days": len(expected_days),
        "replayed_days": len(output_rows),
        "display_note": (
            f"{batch.get('source')} 已知合同前复权批次（锚定 {contract.get('parameters', {}).get('adjustment_anchor_date')}），"
            "逐日截断输入生成研究回放；原始批次保持原存储状态，不写入实盘成熟样本或推荐准入。"
            "复权锚点晚于回放时点，结果仅作历史研究，不视为严格的当日冻结 PIT 预测。"
        ),
        "rows": output_rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--code", default="600460")
    parser.add_argument("--month", default="2026-11")
    parser.add_argument("--batch-id", default=DEFAULT_BATCH)
    args = parser.parse_args()
    if len(args.code) != 6 or not args.code.isdigit():
        raise SystemExit("--code must be a 6-digit stock code")
    if len(args.month) != 7 or args.month[4] != "-":
        raise SystemExit("--month must use YYYY-MM")

    db_path = Path(os.environ.get("KRONOS_SQLITE_PATH", "/data/user/data/lumo_data.sqlite"))
    user_root = Path(os.environ.get("KRONOS_USER_DIR", "/data/user"))
    uri = f"file:{db_path.as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        artifact = build_replay(conn, args.code, args.month, args.batch_id)
    finally:
        conn.close()

    output_dir = user_root / "research" / "retrospective_replays"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{args.code}_{args.month}.json"
    output_path.write_text(json.dumps(artifact, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    realized = sum(row.get("forward_5d_return_pct") is not None for row in artifact["rows"])
    print(json.dumps({
        "artifact": str(output_path),
        "code": artifact["code"],
        "month": artifact["month"],
        "replayed_days": artifact["replayed_days"],
        "completed_5d_outcomes": realized,
        "pending_5d_outcomes": artifact["replayed_days"] - realized,
        "source_batch_id": artifact["source_batch_id"],
        "source_persist_status": artifact["source_persist_status"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
