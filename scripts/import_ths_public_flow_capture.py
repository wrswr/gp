#!/usr/bin/env python3
"""Validate and append a paged THS public flow capture to its own table.

The public page's aggregate flow estimate is intentionally not merged into
market_flow_daily, whose existing rows use EastMoney/PingAn method contracts.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import html
import json
import math
from pathlib import Path
import re
import sqlite3


SOURCE_ID = "tonghuashun_public"
TRADE_DATE = "2026-11-20"
SOURCE_URL = "https://data.10jqka.com.cn/funds/ggzjl/"
FLOW_METHOD = "vendor_aggregate_flow_estimate"
DETAIL_LEVEL = "total_inflow_outflow_net; no order-size buckets; no investor-identity evidence"
TRADE_DATE_BASIS = (
    "latest completed exchange session 2026-11-20; page has no explicit row date; "
    "all accepted quotes cross-checked against TDX QFQ anchor 2026-11-20"
)
_SCOPE_PREFIXES = ("600", "601", "603", "605", "000", "001", "002", "003")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _extract_table(raw: bytes) -> list[list[str]]:
    page = raw.decode("gbk", errors="strict")
    tables = re.findall(r"<table\b[^>]*>(.*?)</table>", page, re.I | re.S)
    for table in tables:
        if "股票代码" not in table:
            continue
        table = re.sub(r"<!--.*?-->", " ", table, flags=re.S)
        rows: list[list[str]] = []
        for row in re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.I | re.S):
            cells = []
            for cell in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row, re.I | re.S):
                text = html.unescape(re.sub(r"<[^>]+>", " ", cell))
                cells.append(" ".join(text.split()))
            if cells:
                rows.append(cells)
        if rows:
            return rows
    raise ValueError("flow_table_missing")


def _number_with_unit(value: str) -> float:
    text = value.replace(",", "").strip()
    match = re.fullmatch(r"(-?\d+(?:\.\d+)?)\s*(亿|万|元)?", text)
    if not match:
        raise ValueError(f"invalid_amount:{value!r}")
    scale = {"亿": 100_000_000.0, "万": 10_000.0, "元": 1.0, None: 1.0}
    return float(match.group(1)) * scale[match.group(2)]


def _percent(value: str) -> float:
    text = value.strip()
    if text.endswith("%"):
        text = text[:-1].strip()
    number = float(text)
    if not math.isfinite(number):
        raise ValueError(f"invalid_percent:{value!r}")
    return number


def _parse_record(page_no: int, cells: list[str]) -> dict:
    if len(cells) != 10:
        raise ValueError(f"row_width:{page_no}:{len(cells)}")
    if not cells[0].isdigit() or not re.fullmatch(r"\d{6}", cells[1]):
        raise ValueError(f"invalid_rank_or_code:{page_no}:{cells[:2]!r}")
    return {
        "page": page_no,
        "rank": int(cells[0]),
        "code": cells[1],
        "name": cells[2],
        "close": float(cells[3]),
        "pct_change": _percent(cells[4]),
        "turnover_rate": _percent(cells[5]),
        "inflow_amount_cny": _number_with_unit(cells[6]),
        "outflow_amount_cny": _number_with_unit(cells[7]),
        "net_amount_cny": _number_with_unit(cells[8]),
        "turnover_amount_cny": _number_with_unit(cells[9]),
        "raw_cells": cells,
    }


def _load_capture(capture_dir: Path) -> tuple[dict, dict[str, list[dict]], dict[str, dict]]:
    manifest_path = capture_dir / "capture_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("schema") != "ths-public-moneyflow-capture-v1":
        raise ValueError("capture_manifest_schema_invalid")
    if manifest.get("pages_ok") != 105 or manifest.get("pages_error"):
        raise ValueError("capture_not_complete")
    records: dict[str, list[dict]] = defaultdict(list)
    page_hashes: dict[str, dict] = {}
    for item in manifest["pages"]:
        page_no = int(item["page"])
        raw = (capture_dir / f"page{page_no:03}.html").read_bytes()
        digest = _sha256(raw)
        if digest != item.get("sha256") or item.get("status") != "ok" or item.get("http") != "200":
            raise ValueError(f"page_integrity_mismatch:{page_no}")
        rows = _extract_table(raw)
        header = rows[0]
        required = ["序号", "股票代码", "股票简称", "最新价", "涨跌幅", "换手率",
                    "流入资金(元)", "流出资金(元)", "净额(元)", "成交额(元)"]
        if header != required:
            raise ValueError(f"page_header_mismatch:{page_no}:{header!r}")
        data_rows = rows[1:]
        expected_count = 16 if page_no == 105 else 50
        if len(data_rows) != expected_count:
            raise ValueError(f"page_row_count_mismatch:{page_no}:{len(data_rows)}")
        page_hashes[str(page_no)] = {"sha256": digest, "row_count": len(data_rows), "url": item["url"]}
        for cells in data_rows:
            record = _parse_record(page_no, cells)
            records[record["code"]].append(record)
    return manifest, records, page_hashes


def _target_universe(path: Path) -> dict[str, str]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or len(rows) != 3052 or len(rows) != len(set(rows)):
        raise ValueError("target_universe_invalid")
    target = {}
    for symbol in rows:
        if not isinstance(symbol, str) or len(symbol) != 8 or symbol[:2] not in {"SH", "SZ"}:
            raise ValueError(f"target_symbol_invalid:{symbol!r}")
        code = symbol[2:]
        if not code.startswith(_SCOPE_PREFIXES):
            raise ValueError(f"target_out_of_scope:{symbol}")
        target[code] = symbol[:2]
    return target


def _tdx_quotes(conn: sqlite3.Connection) -> tuple[dict[str, float], dict[str, float]]:
    query = """
        SELECT b.code, o.ts, o.close
        FROM ohlcv_observation_batch b
        JOIN ohlcv_observation_bar o USING (batch_id)
        WHERE b.source='tongdaxin_terminal'
          AND b.frequency='1d'
          AND b.fetch_status='success'
          AND b.adjustment_contract_status='known'
          AND json_extract(b.adjustment_contract_json,'$.adjustment_mode')='qfq'
          AND json_extract(b.adjustment_contract_json,'$.parameters.adjustment_anchor_date')=?
          AND o.ts IN (?, ?)
    """
    by_code: dict[str, dict[str, float]] = defaultdict(dict)
    for code, ts, close in conn.execute(query, (TRADE_DATE, f"{TRADE_DATE} 00:00:00", "2026-11-19 00:00:00")):
        if close is not None:
            if ts in by_code[code]:
                raise ValueError(f"duplicate_tdx_anchor_quote:{code}:{ts}")
            by_code[code][ts] = float(close)
    latest = {code: values[f"{TRADE_DATE} 00:00:00"] for code, values in by_code.items()
              if f"{TRADE_DATE} 00:00:00" in values}
    previous = {code: values["2026-11-19 00:00:00"] for code, values in by_code.items()
                if "2026-11-19 00:00:00" in values}
    return latest, previous


def _select_target_rows(
    universe: dict[str, str],
    records: dict[str, list[dict]],
    page_hashes: dict[str, dict],
    latest: dict[str, float],
    previous: dict[str, float],
) -> tuple[list[dict], list[dict], dict]:
    accepted: list[dict] = []
    gaps: list[dict] = []
    duplicates_total = 0
    duplicate_codes = 0
    quote_close_diffs: list[float] = []
    quote_pct_diffs: list[float] = []
    max_flow_residual = 0.0
    for code, exchange in sorted(universe.items()):
        occurrences = records.get(code, [])
        if not occurrences:
            gaps.append({"ts_code": f"{code}.{exchange}", "reason": "not_returned_by_ths_public_pagination"})
            continue
        semantic = {json.dumps(item["raw_cells"][1:], ensure_ascii=False, separators=(",", ":"))
                    for item in occurrences}
        if len(semantic) != 1:
            gaps.append({"ts_code": f"{code}.{exchange}", "reason": "duplicate_source_rows_conflict",
                         "pages": sorted(item["page"] for item in occurrences)})
            continue
        chosen = min(occurrences, key=lambda item: (item["rank"], item["page"]))
        duplicate_ranks = sorted(item["rank"] for item in occurrences)
        if len(occurrences) > 1:
            duplicates_total += len(occurrences) - 1
            duplicate_codes += 1
        if re.match(r"^\*?ST", chosen["name"], re.I):
            gaps.append({"ts_code": f"{code}.{exchange}", "reason": "source_name_indicates_st"})
            continue
        required = ("close", "pct_change", "turnover_rate", "inflow_amount_cny", "outflow_amount_cny",
                    "net_amount_cny", "turnover_amount_cny")
        if any(chosen.get(field) is None for field in required) or chosen["close"] <= 0:
            gaps.append({"ts_code": f"{code}.{exchange}", "reason": "invalid_or_missing_numeric_field"})
            continue
        residual = chosen["inflow_amount_cny"] - chosen["outflow_amount_cny"] - chosen["net_amount_cny"]
        max_flow_residual = max(max_flow_residual, abs(residual))
        if abs(residual) > 1_500_000:
            gaps.append({"ts_code": f"{code}.{exchange}", "reason": "flow_amount_arithmetic_mismatch",
                         "residual_cny": residual})
            continue
        if code not in latest:
            gaps.append({"ts_code": f"{code}.{exchange}", "reason": "no_valid_tdx_qfq_bar_on_2026_11_20"})
            continue
        close_diff = abs(chosen["close"] - latest[code])
        quote_close_diffs.append(close_diff)
        if close_diff > 0.011:
            gaps.append({"ts_code": f"{code}.{exchange}", "reason": "close_crosscheck_failed",
                         "ths_close": chosen["close"], "tdx_qfq_close": latest[code], "abs_diff": close_diff})
            continue
        pct_diff = None
        if code in previous and previous[code] > 0:
            expected_pct = (latest[code] / previous[code] - 1.0) * 100.0
            pct_diff = abs(chosen["pct_change"] - expected_pct)
            quote_pct_diffs.append(pct_diff)
            if pct_diff > 0.03:
                gaps.append({"ts_code": f"{code}.{exchange}", "reason": "pct_change_crosscheck_failed",
                             "ths_pct": chosen["pct_change"], "tdx_pct": expected_pct, "abs_diff_pp": pct_diff})
                continue

        raw_values = {
            "headers": ["序号", "股票代码", "股票简称", "最新价", "涨跌幅", "换手率",
                        "流入资金(元)", "流出资金(元)", "净额(元)", "成交额(元)"],
            "cells": chosen["raw_cells"],
            "duplicate_ranks_same_values": duplicate_ranks,
        }
        row_hash = _sha256(json.dumps(
            {"source_id": SOURCE_ID, "trade_date": TRADE_DATE, "ts_code": f"{code}.{exchange}",
             "raw_values": raw_values}, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8"))
        quality = {
            "status": "accepted_for_source_archive_only",
            "not_consumed_by_market_flow_daily": True,
            "arithmetic_residual_cny": residual,
            "tdx_qfq_close_abs_diff": close_diff,
            "tdx_qfq_pct_abs_diff_pp": pct_diff,
            "duplicate_occurrence_count": len(occurrences),
            "duplicate_ranks_same_values": duplicate_ranks,
            "limitations": [
                "同花顺公共网页只给出供应商汇总资金流估算，不能识别下单者身份",
                "网页未显示逐行交易日，交易日按最近已完成交易日并以TDX前复权收盘价/涨跌幅交叉核验",
                "网页金额已按显示的亿/万/元单位规范化，来源精度受页面舍入影响",
                "与东财/平安资金方法不兼容，独立存档，不参与现有研判资金流计算",
            ],
        }
        accepted.append({
            "source_id": SOURCE_ID,
            "trade_date": TRADE_DATE,
            "ts_code": f"{code}.{exchange}",
            "name": chosen["name"],
            "close_raw": chosen["close"],
            "pct_change": chosen["pct_change"],
            "turnover_rate": chosen["turnover_rate"],
            "inflow_amount_cny": chosen["inflow_amount_cny"],
            "outflow_amount_cny": chosen["outflow_amount_cny"],
            "net_amount_cny": chosen["net_amount_cny"],
            "turnover_amount_cny": chosen["turnover_amount_cny"],
            "method": FLOW_METHOD,
            "detail_level": DETAIL_LEVEL,
            "price_basis": "current_session_quote_crosschecked_to_qfq_anchor",
            "trade_date_basis": TRADE_DATE_BASIS,
            "source_url": SOURCE_URL,
            "source_page_number": chosen["page"],
            "source_rank": chosen["rank"],
            "source_page_sha256": page_hashes[str(chosen["page"])]["sha256"],
            "raw_row_sha256": row_hash,
            "captured_at": None,
            "provider_published_at": None,
            "raw_fields_json": json.dumps(raw_values, ensure_ascii=False, sort_keys=True),
            "quality_json": json.dumps(quality, ensure_ascii=False, sort_keys=True),
        })
    summary = {
        "target_count": len(universe),
        "accepted_count": len(accepted),
        "gap_count": len(gaps),
        "duplicate_extra_rows_in_target": duplicates_total,
        "duplicate_codes_in_target": duplicate_codes,
        "close_crosscheck_count": len(quote_close_diffs),
        "close_abs_diff_max": max(quote_close_diffs) if quote_close_diffs else None,
        "pct_crosscheck_count": len(quote_pct_diffs),
        "pct_abs_diff_pp_max": max(quote_pct_diffs) if quote_pct_diffs else None,
        "flow_arithmetic_abs_residual_cny_max": max_flow_residual,
    }
    return accepted, gaps, summary


def _append_rows(conn: sqlite3.Connection, rows: list[dict], captured_at: str) -> tuple[int, int]:
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='external_moneyflow_observation'"
    ).fetchone()
    if not table:
        raise RuntimeError("external_moneyflow_observation table missing; apply schema migration 37 first")
    keys = [(row["source_id"], row["trade_date"], row["ts_code"]) for row in rows]
    existing = {}
    for source, trade_date, code in keys:
        prior = conn.execute(
            "SELECT raw_row_sha256 FROM external_moneyflow_observation WHERE source_id=? AND trade_date=? AND ts_code=?",
            (source, trade_date, code),
        ).fetchone()
        if prior:
            existing[(source, trade_date, code)] = str(prior[0])
    mismatches = [key for key, prior_hash in existing.items()
                  if prior_hash != rows[keys.index(key)]["raw_row_sha256"]]
    if mismatches:
        raise RuntimeError(f"existing_source_rows_conflict:{mismatches[:5]}")
    fields = (
        "source_id", "trade_date", "ts_code", "name", "close_raw", "pct_change", "turnover_rate",
        "inflow_amount_cny", "outflow_amount_cny", "net_amount_cny", "turnover_amount_cny",
        "method", "detail_level", "price_basis", "trade_date_basis", "source_url", "source_page_number",
        "source_rank", "source_page_sha256", "raw_row_sha256", "captured_at", "provider_published_at",
        "raw_fields_json", "quality_json",
    )
    payload = []
    for row in rows:
        row = dict(row)
        row["captured_at"] = captured_at
        payload.append(tuple(row[field] for field in fields))
    before = conn.total_changes
    placeholders = ",".join("?" for _ in fields)
    conn.executemany(
        f"INSERT OR IGNORE INTO external_moneyflow_observation({','.join(fields)}) VALUES({placeholders})",
        payload,
    )
    inserted = conn.total_changes - before
    return inserted, len(existing)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--capture-dir", required=True, type=Path)
    parser.add_argument("--universe", required=True, type=Path)
    parser.add_argument("--db-path", required=True, type=Path)
    parser.add_argument("--manifest-out", required=True, type=Path)
    parser.add_argument("--gaps-out", required=True, type=Path)
    args = parser.parse_args()

    capture_manifest, source_rows, page_hashes = _load_capture(args.capture_dir)
    universe = _target_universe(args.universe)
    conn = sqlite3.connect(str(args.db_path), timeout=60)
    conn.execute("PRAGMA busy_timeout=60000")
    conn.row_factory = sqlite3.Row
    try:
        latest, previous = _tdx_quotes(conn)
        rows, gaps, quality = _select_target_rows(universe, source_rows, page_hashes, latest, previous)
        captured_at = str(capture_manifest["captured_at_utc"])
        conn.execute("BEGIN IMMEDIATE")
        inserted, identical_existing = _append_rows(conn, rows, captured_at)
        after = conn.execute(
            "SELECT COUNT(*),COUNT(DISTINCT ts_code) FROM external_moneyflow_observation WHERE source_id=? AND trade_date=?",
            (SOURCE_ID, TRADE_DATE),
        ).fetchone()
        source_count = conn.execute(
            "SELECT COUNT(*) FROM external_moneyflow_observation WHERE source_id=? AND trade_date=?",
            (SOURCE_ID, TRADE_DATE),
        ).fetchone()[0]
        if source_count != after[1] or int(after[1]) != len(rows):
            raise RuntimeError(f"post_import_count_mismatch:{source_count}:{after[1]}:{len(rows)}")
        conn.commit()
        output = {
            "schema": "ths-public-moneyflow-import-v1",
            "status": "completed_with_source_gaps",
            "source_id": SOURCE_ID,
            "trade_date": TRADE_DATE,
            "captured_at_utc": captured_at,
            "database": str(args.db_path),
            "capture_manifest": str(args.capture_dir / "capture_manifest.json"),
            "capture_manifest_sha256": _sha256((args.capture_dir / "capture_manifest.json").read_bytes()),
            "page_count": capture_manifest["pages_ok"],
            "target_scope": "沪深主板非ST; universe file is the pinned 3,052-code list",
            "date_basis": TRADE_DATE_BASIS,
            "method": FLOW_METHOD,
            "detail_level": DETAIL_LEVEL,
            "database_action": "append_only_external_moneyflow_observation; market_flow_daily unchanged",
            "inserted_rows": inserted,
            "identical_existing_rows_skipped": identical_existing,
            "rows_after": {"rows": int(after[0]), "distinct_codes": int(after[1])},
            "quality": quality,
            "gaps": gaps,
            "pagination_duplicates_all_scope": sum(len(values) - 1 for values in source_rows.values()),
            "limitations": [
                "public THS table does not expose a per-row published trade date; assigned date was quote-crosschecked",
                "source aggregate money-flow method is undocumented and cannot establish institutional identity",
                "this source is archived separately and is not read by the current score/risk pipeline",
            ],
        }
        args.manifest_out.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        args.gaps_out.write_text("\n".join(json.dumps(item, ensure_ascii=False) for item in gaps) + ("\n" if gaps else ""), encoding="utf-8")
        print(json.dumps({"status": output["status"], "inserted": inserted,
                          "existing_identical": identical_existing, "coverage": quality,
                          "gaps": len(gaps), "manifest": str(args.manifest_out)}, ensure_ascii=False))
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
