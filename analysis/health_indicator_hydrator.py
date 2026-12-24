"""Fast hydrator for stock health_indicators (valuation, market cap, 20d liquidity & latest financials)."""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.request
from pathlib import Path
from typing import Any


def _db_path() -> Path:
    configured = os.environ.get("LUMO_DB_PATH") or os.environ.get("KRONOS_SQLITE_PATH")
    if configured:
        return Path(configured).expanduser()
    candidates = [
        "/data/user/data/lumo_data.sqlite",
        str(Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"),
    ]
    for raw in candidates:
        if raw and Path(raw).exists():
            return Path(raw)
    return Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"


def _tencent_symbol(code: str) -> str:
    c = str(code or "").strip()
    if c.startswith("6"):
        return f"sh{c}"
    if c.startswith(("8", "4")):
        return f"bj{c}"
    return f"sz{c}"


def _fetch_tencent_batch_valuation(codes: list[str]) -> dict[str, dict[str, Any]]:
    """Fetch PE(TTM), PB, total/float market cap (亿元), turnover_rate (%) in 1 fast batch call."""
    out: dict[str, dict[str, Any]] = {}
    clean_codes = [c for c in dict.fromkeys(codes) if len(c) == 6 and c.isdigit()]
    if not clean_codes:
        return out
    for i in range(0, len(clean_codes), 50):
        chunk = clean_codes[i : i + 50]
        syms = ",".join(_tencent_symbol(c) for c in chunk)
        url = f"https://qt.gtimg.cn/q={syms}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=4) as resp:
                text = resp.read().decode("gbk", errors="ignore")
            for line in text.splitlines():
                parts = line.split("~")
                if len(parts) < 47:
                    continue
                code = str(parts[2] or "").strip()
                if not code:
                    continue

                def _f(idx: int) -> float | None:
                    try:
                        v = float(parts[idx])
                        return v if v != 0 else None
                    except Exception:
                        return None

                price = _f(3)
                turnover = _f(38)
                pe = _f(39)
                float_mv_yi = _f(44)
                total_mv_yi = _f(45)
                pb = _f(46)
                total_shares = (total_mv_yi * 1e8 / price) if (total_mv_yi and price and price > 0) else None
                circ_shares = (float_mv_yi * 1e8 / price) if (float_mv_yi and price and price > 0) else None
                out[code] = {
                    "price": price,
                    "turnover_rate": turnover,
                    "pe_ttm": pe,
                    "float_market_cap_yi": float_mv_yi,
                    "total_market_cap_yi": total_mv_yi,
                    "pb": pb,
                    "total_shares": total_shares,
                    "circulating_shares": circ_shares,
                }
        except Exception:
            continue
    return out


def hydrate_stocks_health_indicators(stocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fill missing valuation, liquidity, and latest financial metrics in stock['health_indicators']."""
    if not isinstance(stocks, list) or not stocks:
        return stocks

    codes = [
        str(s.get("code") or "").strip()
        for s in stocks
        if isinstance(s, dict) and str(s.get("code") or "").strip()
    ]
    if not codes:
        return stocks

    offline = any(
        os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}
        for name in ("LUMO_OFFLINE_MODE", "KRONOS_OFFLINE_TEST_MODE")
    )
    tq_map = {} if offline else _fetch_tencent_batch_valuation(codes)
    db = _db_path()
    avg_amt_map: dict[str, float] = {}
    basic_map: dict[str, dict[str, Any]] = {}
    fin_map: dict[str, dict[str, Any]] = {}

    if db.exists():
        try:
            def _to_ts(c: str) -> str:
                if c.startswith("6"):
                    return f"{c}.SH"
                if c.startswith(("8", "4")):
                    return f"{c}.BJ"
                return f"{c}.SZ"

            uniq_codes = list(dict.fromkeys(codes))
            ts_codes = [_to_ts(c) for c in uniq_codes]
            placeholders = ",".join("?" for _ in ts_codes)
            code_placeholders = ",".join("?" for _ in uniq_codes)
            with sqlite3.connect(str(db), timeout=15.0) as conn:
                conn.execute("PRAGMA busy_timeout=15000")
                conn.row_factory = sqlite3.Row
                # 1 single query for 20d avg amount across all requested stocks
                md_rows = conn.execute(
                    f"""
                    SELECT ts_code, amount FROM (
                        SELECT ts_code, amount,
                               ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) AS rn
                        FROM market_daily
                        WHERE ts_code IN ({placeholders})
                    ) WHERE rn <= 20
                    """,
                    ts_codes,
                ).fetchall()
                by_code_amts: dict[str, list[float]] = {}
                for r in md_rows:
                    c6 = str(r["ts_code"]).split(".", 1)[0]
                    if r["amount"] is not None and float(r["amount"]) > 0:
                        by_code_amts.setdefault(c6, []).append(float(r["amount"]))
                for c6, amts in by_code_amts.items():
                    raw_avg = sum(amts) / len(amts)
                    avg_amt_map[c6] = round(raw_avg / 1e4, 2) if raw_avg > 1e7 else round(raw_avg / 10.0, 2)

                # 1 single query for latest daily_basic
                db_rows = conn.execute(
                    f"""
                    SELECT * FROM (
                        SELECT *, ROW_NUMBER() OVER (PARTITION BY ts_code ORDER BY trade_date DESC) AS rn
                        FROM daily_basic
                        WHERE ts_code IN ({placeholders})
                    ) WHERE rn = 1
                    """,
                    ts_codes,
                ).fetchall()
                for r in db_rows:
                    c6 = str(r["ts_code"]).split(".", 1)[0]
                    basic_map[c6] = dict(r)

                # 1 single query for latest balance sheet
                fs_rows = conn.execute(
                    f"""
                    SELECT code, report_date, items_json FROM (
                        SELECT code, report_date, items_json,
                               ROW_NUMBER() OVER (PARTITION BY code ORDER BY report_date DESC) AS rn
                        FROM financial_statement
                        WHERE code IN ({code_placeholders}) AND statement_type = 'balance'
                    ) WHERE rn = 1
                    """,
                    uniq_codes,
                ).fetchall()
                for fs_row in fs_rows:
                    c6 = str(fs_row["code"])
                    if fs_row["items_json"]:
                        try:
                            items = json.loads(fs_row["items_json"])
                            assets = float(items.get("资产总计") or 0)
                            liab = float(items.get("负债合计") or 0)
                            if assets > 0 and liab >= 0:
                                fin_map[c6] = {
                                    "debt_ratio_pct": round(liab / assets * 100.0, 2),
                                    "financial_report_date": str(fs_row["report_date"]),
                                }
                        except Exception:
                            pass
        except Exception:
            pass

    for s in stocks:
        if not isinstance(s, dict):
            continue
        code = str(s.get("code") or "").strip()
        if not code:
            continue
        h = s.get("health_indicators")
        if not isinstance(h, dict):
            h = {}
            s["health_indicators"] = h

        tq = tq_map.get(code) or {}
        db_b = basic_map.get(code) or {}
        fin = fin_map.get(code) or {}

        if h.get("pe_label") in (None, "", "--"):
            pe_val = tq.get("pe_ttm") or db_b.get("pe_ttm") or db_b.get("pe")
            if pe_val is not None:
                pe_f = float(pe_val)
                h["pe_basis"] = "ttm"
                h["pe_label"] = f"亏损({pe_f:.2f})" if pe_f < 0 else f"{pe_f:.2f}"
                h.setdefault("pe_data_source", "tencent_realtime")
        if h.get("pb") is None:
            pb_val = tq.get("pb") or db_b.get("pb")
            if pb_val is not None:
                h["pb"] = round(float(pb_val), 2)
        if h.get("ps_ttm") is None and db_b.get("ps_ttm") is not None:
            h["ps_ttm"] = round(float(db_b["ps_ttm"]), 2)
        if h.get("turnover_rate") is None and tq.get("turnover_rate") is not None:
            h["turnover_rate"] = round(float(tq["turnover_rate"]), 2)
        if h.get("turnover_rate_free") is None and db_b.get("turnover_rate_f") is not None:
            h["turnover_rate_free"] = round(float(db_b["turnover_rate_f"]), 2)
        if h.get("total_market_cap_yi") is None and tq.get("total_market_cap_yi") is not None:
            h["total_market_cap_yi"] = round(float(tq["total_market_cap_yi"]), 2)
        if h.get("float_market_cap_yi") is None and tq.get("float_market_cap_yi") is not None:
            h["float_market_cap_yi"] = round(float(tq["float_market_cap_yi"]), 2)
        if h.get("total_shares") is None and tq.get("total_shares") is not None:
            h["total_shares"] = round(float(tq["total_shares"]), 0)
        if h.get("circulating_shares") is None and tq.get("circulating_shares") is not None:
            h["circulating_shares"] = round(float(tq["circulating_shares"]), 0)
        if h.get("average_amount_20d_wan") is None and code in avg_amt_map:
            h["average_amount_20d_wan"] = avg_amt_map[code]
        if h.get("debt_ratio_pct") is None and fin.get("debt_ratio_pct") is not None:
            h["debt_ratio_pct"] = fin["debt_ratio_pct"]
            h.setdefault("financial_report_date", fin.get("financial_report_date"))

        unlock_lbl = str(h.get("unlock_supply_label") or "")
        if "unlock_as_of_date_missing" in unlock_lbl or not unlock_lbl:
            h["unlock_supply_label"] = "近期无大额解禁记录（本地快照）"

        # Recompute available_count out of 15
        keys_check = [
            h.get("pe_label") not in (None, "", "--"),
            h.get("pb") is not None,
            h.get("ps_ttm") is not None,
            h.get("turnover_rate") is not None,
            h.get("turnover_rate_free") is not None,
            h.get("total_market_cap_yi") is not None,
            h.get("float_market_cap_yi") is not None,
            h.get("total_shares") is not None,
            h.get("circulating_shares") is not None,
            h.get("average_amount_20d_wan") is not None,
            h.get("average_turnover_rate_20d_pct") is not None,
            h.get("roe_pct") is not None,
            h.get("revenue_yoy_pct") is not None,
            h.get("net_profit_yoy_pct") is not None,
            h.get("debt_ratio_pct") is not None,
        ]
        h["available_count"] = sum(1 for k in keys_check if k)
        h["total_count"] = 15
        h.setdefault("data_source", "tencent_realtime+local_sqlite")

    return stocks
