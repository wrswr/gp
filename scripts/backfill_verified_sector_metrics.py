#!/usr/bin/env python3
"""Build one dated sector snapshot from verified PingAn flow + QFQ bars.

The serving table ``sector_daily_metrics`` has no source columns.  This script
therefore writes an atomically paired lineage row for every derived sector
metric. Existing rows without matching lineage are treated as conflicts and
are never overwritten.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import re
import statistics
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store.connection import get_conn


FORMULA_VERSION = "pingan-flow-qfq-constituents-v1"
_MAINBOARD_PREFIXES = {"000", "001", "002", "003", "600", "601", "603", "605"}
_PROXY_SOURCE_DETAIL = "large_mid_small; super_large_unavailable"


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _bare_code(value: Any) -> str:
    match = re.search(r"(\d{6})", str(value or ""))
    return match.group(1) if match else ""


def _is_mainboard_non_st(code: str, name: Any) -> bool:
    if code[:3] not in _MAINBOARD_PREFIXES:
        return False
    clean = str(name or "").strip().upper()
    return not clean.lstrip("*").startswith("ST")


def _date_key(value: str) -> str:
    return value.replace("-", "")


def _previous_open_day(conn, trade_date: str) -> str:
    row = conn.execute(
        """SELECT cal_date FROM trade_calendar
             WHERE is_open=1 AND REPLACE(cal_date,'-','') < ?
             ORDER BY REPLACE(cal_date,'-','') DESC LIMIT 1""",
        (_date_key(trade_date),),
    ).fetchone()
    if not row:
        raise RuntimeError("previous_exchange_session_unavailable")
    value = str(row[0]).replace("-", "")
    return f"{value[:4]}-{value[4:6]}-{value[6:8]}"


def _load_flow(conn, trade_date: str):
    rows = conn.execute(
        """
        SELECT f.trade_date,f.ts_code,f.name,f.pct_change,f.close,
               f.net_amount,f.net_amount_rate,f.buy_elg_amount,
               f.buy_lg_amount,f.buy_md_amount,f.buy_sm_amount,
               f.source,f.detail_level,m.raw_json,
               m.pct_change AS raw_pct_change,m.close AS raw_close,
               m.net_amount AS raw_net_amount,
               m.buy_elg_amount AS raw_buy_elg_amount,
               m.buy_lg_amount AS raw_buy_lg_amount,
               m.buy_md_amount AS raw_buy_md_amount,
               m.buy_sm_amount AS raw_buy_sm_amount
          FROM market_flow_daily f
          JOIN moneyflow_dc m
            ON m.trade_date=f.trade_date AND m.ts_code=f.ts_code AND m.top_n=0
         WHERE f.trade_date=? AND f.source='pingan_terminal'
           AND f.detail_level=?
         ORDER BY f.ts_code
        """,
        (trade_date, _PROXY_SOURCE_DETAIL),
    ).fetchall()
    if not rows:
        raise RuntimeError("verified_pingan_flow_rows_unavailable")

    seen: set[str] = set()
    out = []
    file_hashes: set[str] = set()
    file_names: set[str] = set()
    import_times: set[str] = set()
    quote_hashes: set[str] = set()
    basis_counts: Counter[str] = Counter()
    unit_counts: Counter[str] = Counter()

    for row in rows:
        code = _bare_code(row["ts_code"])
        if not code or code in seen:
            raise RuntimeError("duplicate_or_invalid_pingan_flow_code")
        seen.add(code)
        try:
            raw = json.loads(row["raw_json"] or "{}")
        except (TypeError, ValueError) as exc:
            raise RuntimeError("pingan_flow_raw_json_invalid") from exc
        digest = str(raw.get("terminal_file_sha256") or "").lower()
        imported_at = str(raw.get("terminal_imported_at") or "")
        if (raw.get("source") != "pingan_terminal"
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not imported_at
                or raw.get("terminal_quote_verification_method")
                   != "separate_native_post_close_quote_table"):
            raise RuntimeError("pingan_terminal_file_evidence_missing")
        if (row["close"] != row["raw_close"]
                or row["pct_change"] != row["raw_pct_change"]
                or row["net_amount"] != row["raw_net_amount"]
                or row["buy_elg_amount"] != row["raw_buy_elg_amount"]
                or row["buy_lg_amount"] != row["raw_buy_lg_amount"]
                or row["buy_md_amount"] != row["raw_buy_md_amount"]
                or row["buy_sm_amount"] != row["raw_buy_sm_amount"]):
            raise RuntimeError(f"pingan_flow_table_mismatch:{code}")
        if not _is_mainboard_non_st(code, row["name"]):
            continue
        amount = row["net_amount"]
        if amount is None:
            raise RuntimeError(f"pingan_flow_net_amount_missing:{code}")
        amount_unit = str(raw.get("amount_unit") or "").strip()
        if amount_unit == "元":
            amount_wan = float(amount) / 10000.0
        elif amount_unit == "万元":
            amount_wan = float(amount)
        else:
            raise RuntimeError(f"pingan_flow_amount_unit_unknown:{code}")

        file_hashes.add(digest)
        file_names.add(str(raw.get("terminal_file_name") or ""))
        import_times.add(imported_at)
        if raw.get("terminal_quote_file_sha256"):
            quote_hashes.add(str(raw["terminal_quote_file_sha256"]).lower())
        basis_counts[str(raw.get("terminal_main_flow_basis") or "unknown")] += 1
        unit_counts[amount_unit] += 1
        out.append({
            "code": code,
            "name": row["name"],
            "flow_pct_change": row["pct_change"],
            "net_amount_wan": amount_wan,
            "net_amount_rate": row["net_amount_rate"],
            "file_sha256": digest,
            "raw": raw,
        })

    if len(file_hashes) != 1 or len(file_names) != 1 or "" in file_names:
        raise RuntimeError("pingan_flow_snapshot_file_conflict")
    return out, {
        "source_file_sha256": next(iter(file_hashes)),
        "source_file": next(iter(file_names)),
        "imported_at_min": min(import_times),
        "imported_at_max": max(import_times),
        "quote_file_sha256": sorted(quote_hashes),
        "main_flow_basis_counts": dict(basis_counts),
        "amount_unit_counts": dict(unit_counts),
        "input_row_count": len(out),
    }


def _load_industry_mapping(conn, trade_date: str):
    chosen = conn.execute(
        """SELECT source_file_sha256,source_file,source_version,MAX(imported_at) imported_at
             FROM pingan_industry_mapping_snapshot
            WHERE snapshot_date=? AND source='pingan_terminal'
            GROUP BY source_file_sha256,source_file,source_version
            ORDER BY imported_at DESC,source_file_sha256 DESC LIMIT 1""",
        (trade_date,),
    ).fetchone()
    if not chosen:
        raise RuntimeError("same_day_pingan_industry_mapping_unavailable")
    rows = conn.execute(
        """SELECT code,industry,row_sha256 FROM pingan_industry_mapping_snapshot
            WHERE snapshot_date=? AND source_file_sha256=? AND source='pingan_terminal'
            ORDER BY code""",
        (trade_date, chosen["source_file_sha256"]),
    ).fetchall()
    mapping = {_bare_code(r["code"]): str(r["industry"] or "").strip() for r in rows}
    mapping = {code: name for code, name in mapping.items() if code and name}
    if len(mapping) != len(rows) or not mapping:
        raise RuntimeError("pingan_industry_mapping_invalid_or_duplicate")
    return mapping, {
        "snapshot_date": trade_date,
        "source_file_sha256": chosen["source_file_sha256"],
        "source_file": chosen["source_file"],
        "source_version": chosen["source_version"],
        "row_count": len(mapping),
        "row_manifest_sha256": _sha256_text("\n".join(
            f"{r['code']}|{r['industry']}|{r['row_sha256']}" for r in rows
        )),
    }


def _load_qfq_pairs(conn, trade_date: str, previous_date: str):
    from data_store.source_rights_gate import check_source_rights
    rights_registry_path = Path(__file__).resolve().parents[1] / "config" / "source_rights_registry.json"
    try:
        rights_registry = json.loads(rights_registry_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("source_rights_registry_unavailable") from exc
    registered_sources = rights_registry.get("sources")
    if not isinstance(registered_sources, dict):
        raise RuntimeError("source_rights_registry_invalid")
    readable_sources = [
        source for source in sorted(registered_sources)
        if check_source_rights(
            source, "ohlcv", "current_review", frequency="1d",
        ).allowed
    ]
    if not readable_sources:
        return {}
    source_placeholders = ",".join("?" for _ in readable_sources)

    batches = conn.execute(
        f"""SELECT batch_id,code,source,received_at,payload_sha256,
                  adjustment_contract_status,adjustment_contract_json,
                  provider_contract_version,
                  observed_end,row_count
             FROM ohlcv_observation_batch
            WHERE dataset='ohlcv' AND frequency='1d'
              AND source IN ({source_placeholders})
              AND json_extract(adjustment_contract_json,'$.adjustment_mode')='qfq'
              AND json_extract(adjustment_contract_json,
                               '$.parameters.adjustment_anchor_date')=?
              AND observed_end>=?
            ORDER BY CASE source WHEN 'pingan_terminal' THEN 0 ELSE 1 END,
                     received_at DESC,batch_id DESC""",
        (*readable_sources, trade_date, trade_date),
    ).fetchall()
    if not batches:
        raise RuntimeError("same_anchor_qfq_batch_unavailable")

    selected = {}
    for batch in batches:
        code = _bare_code(batch["code"])
        if not code or code in selected:
            continue
        # The SQL source filter is built only from ``readable_sources`` above;
        # avoid reloading/revalidating the same rights registry for every
        # historical batch row during a large backfill.
        try:
            contract = json.loads(batch["adjustment_contract_json"] or "{}")
        except (TypeError, ValueError):
            continue
        if (contract.get("adjustment_mode") != "qfq"
                or contract.get("basis_reference_status") != "known"
                or contract.get("parameters", {}).get("adjustment_anchor_date") != trade_date
                or not re.fullmatch(r"[0-9a-f]{64}", str(batch["payload_sha256"] or ""))):
            continue
        bars = conn.execute(
            """SELECT ts,open,high,low,close FROM ohlcv_observation_bar
                WHERE batch_id=? AND ts IN (?,?)""",
            (batch["batch_id"], f"{previous_date} 00:00:00", f"{trade_date} 00:00:00"),
        ).fetchall()
        by_day = {str(r["ts"])[:10]: r for r in bars}
        prev = by_day.get(previous_date)
        current = by_day.get(trade_date)
        if not prev or not current:
            continue
        if any(r["close"] is None or float(r["close"]) <= 0 for r in (prev, current)):
            continue
        if any(
            r["high"] is None or r["low"] is None or r["open"] is None
            or float(r["high"]) < max(float(r["open"]), float(r["close"]))
            or float(r["low"]) > min(float(r["open"]), float(r["close"]))
            for r in (prev, current)
        ):
            continue
        selected[code] = {
            "pct_change": (float(current["close"]) / float(prev["close"]) - 1.0) * 100.0,
            "source": batch["source"],
            "batch_id": batch["batch_id"],
            "payload_sha256": batch["payload_sha256"],
            "contract_status": batch["adjustment_contract_status"],
            "provider_contract_version": batch["provider_contract_version"],
        }
    return selected


def build_day(trade_date: str) -> dict:
    conn = get_conn()
    previous_date = _previous_open_day(conn, trade_date)
    flows, flow_meta = _load_flow(conn, trade_date)
    mapping, mapping_meta = _load_industry_mapping(conn, trade_date)
    qfq = _load_qfq_pairs(conn, trade_date, previous_date)

    exclusions = Counter()
    groups: dict[str, list[dict]] = defaultdict(list)
    missing_qfq_by_sector: Counter[str] = Counter()
    mismatch_by_sector: dict[str, list[dict]] = defaultdict(list)
    eligible_universe = []
    for flow in flows:
        sector = mapping.get(flow["code"])
        if not sector:
            exclusions["no_same_day_industry_mapping"] += 1
            continue
        price = qfq.get(flow["code"])
        if not price:
            exclusions["no_same_anchor_qfq_pair"] += 1
            missing_qfq_by_sector[sector] += 1
            continue
        mismatch = None
        if flow["flow_pct_change"] is not None:
            mismatch = abs(price["pct_change"] - float(flow["flow_pct_change"]))
        if mismatch is not None and mismatch > 0.05:
            mismatch_by_sector[sector].append({
                "code": flow["code"],
                "qfq_pct_change": round(price["pct_change"], 6),
                "pingan_reported_pct_change": float(flow["flow_pct_change"]),
                "absolute_difference_pp": round(mismatch, 6),
                "excluded": True,
            })
            exclusions["qfq_return_crosscheck_conflict"] += 1
            missing_qfq_by_sector[sector] += 1
            continue
        item = {**flow, **price, "sector": sector}
        groups[sector].append(item)
        eligible_universe.append(item)

    if not eligible_universe:
        raise RuntimeError("no_scope_members_with_verified_flow_and_qfq")
    # A market-wide average is only valid when every in-scope flow row has a
    # matching verified QFQ return. Do not call a six-stock sample the market.
    market_mean = (
        sum(x["pct_change"] for x in eligible_universe) / len(eligible_universe)
        if len(eligible_universe) == len(flows) else None
    )
    metrics = []
    lineage = []
    global_qfq_sources = Counter(x["source"] for x in eligible_universe)
    global_qfq_hashes = sorted({x["payload_sha256"] for x in eligible_universe})

    for sector, members in sorted(groups.items()):
        # Do not publish a one-stock sector proxy as a sector metric. The page
        # contract requires at least five same-day, same-industry members.
        if len(members) < 5:
            exclusions["sector_below_minimum_members"] += 1
            continue
        expected_sector_members = sum(1 for value in mapping.values() if value == sector)
        pcts = [x["pct_change"] for x in members]
        rates = [float(x["net_amount_rate"]) for x in members if x["net_amount_rate"] is not None]
        net_values = [float(x["net_amount_wan"]) for x in members]
        avg_pct = sum(pcts) / len(pcts)
        record = {
            "trade_date": trade_date,
            "sector": sector,
            "sector_type": "行业",
            "member_count": len(members),
            "net_amount": round(sum(net_values), 4) if len(net_values) == len(members) else None,
            "net_rate_median": round(statistics.median(rates), 4) if rates else None,
            "pct_chg_mean": round(avg_pct, 6),
            "breadth": round(sum(v > 0 for v in pcts) / len(pcts), 6),
            # PingAn export has no turnover or verified seat-count field.
            "amount_median": None,
            "excess_vs_market": round(avg_pct - market_mean, 6) if market_mean is not None else None,
            "seat_count": None,
            "provisional": 0,
        }
        member_manifest = "\n".join(
            f"{x['code']}|{x['source']}|{x['batch_id']}|{x['payload_sha256']}"
            for x in sorted(members, key=lambda item: item["code"])
        )
        qfq_source_counts = Counter(x["source"] for x in members)
        qfq_input_hash = _sha256_text(member_manifest)
        evidence = {
            "formula_version": FORMULA_VERSION,
            "previous_session": previous_date,
            "sector_mapping_member_count": expected_sector_members,
            "sector_qfq_member_count": len(members),
            "sector_qfq_coverage": round(len(members) / expected_sector_members, 6)
                if expected_sector_members else None,
            "member_codes_sha256": _sha256_text("\n".join(sorted(x["code"] for x in members))),
            "member_qfq_batch_manifest_sha256": qfq_input_hash,
            "qfq_source_counts": dict(qfq_source_counts),
            "qfq_anchor_date": trade_date,
            "qfq_contract_status_counts": dict(Counter(x["contract_status"] for x in members)),
            "pingan_flow_source_file": flow_meta["source_file"],
            "pingan_flow_source_file_sha256": flow_meta["source_file_sha256"],
            "pingan_flow_imported_at_min": flow_meta["imported_at_min"],
            "pingan_flow_imported_at_max": flow_meta["imported_at_max"],
            "pingan_quote_file_sha256": flow_meta["quote_file_sha256"],
            "pingan_main_flow_basis_counts": flow_meta["main_flow_basis_counts"],
            "pingan_industry_source_file": mapping_meta["source_file"],
            "pingan_industry_row_manifest_sha256": mapping_meta["row_manifest_sha256"],
            "flow_to_qfq_pct_crosscheck_threshold_pp": 0.05,
            "flow_to_qfq_pct_crosscheck_outliers": mismatch_by_sector.get(sector, []),
            "excluded_missing_qfq_in_sector": int(missing_qfq_by_sector[sector]),
            "market_equal_weight_qfq_pct_change": round(market_mean, 6) if market_mean is not None else None,
            "market_qfq_coverage_count": len(eligible_universe),
            "market_qfq_required_count": len(flows),
            "amount_semantics": "万元；平安终端按成交单规模估算的资金代理，不代表真实机构身份",
            "price_semantics": "同一前复权锚点下 close[t]/close[t-1]-1；未使用供应商 pct_change 作为计算值",
            "excluded_counts": dict(exclusions),
        }
        metrics.append(record)
        lineage.append({
            **{k: record[k] for k in ("trade_date", "sector", "sector_type")},
            "validation_status": "verified",
            "source_id": "pingan_terminal",
            "source_data_date": trade_date,
            "flow_source_file_sha256": flow_meta["source_file_sha256"],
            "mapping_snapshot_date": mapping_meta["snapshot_date"],
            "mapping_source_file_sha256": mapping_meta["source_file_sha256"],
            "adjustment_basis": "qfq",
            "adjustment_anchor_date": trade_date,
            "qfq_source_counts_json": json.dumps(dict(qfq_source_counts), ensure_ascii=False, sort_keys=True),
            "qfq_input_manifest_sha256": qfq_input_hash,
            "formula_version": FORMULA_VERSION,
            "included_member_count": len(members),
            "excluded_missing_qfq_count": int(missing_qfq_by_sector[sector]),
            "evidence_json": json.dumps(evidence, ensure_ascii=False, sort_keys=True),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        })

    dataset_manifest = {
        "trade_date": trade_date,
        "previous_session": previous_date,
        "flow_file_sha256": flow_meta["source_file_sha256"],
        "mapping_file_sha256": mapping_meta["source_file_sha256"],
        "qfq_batch_payload_hashes": global_qfq_hashes,
        "qfq_source_counts": dict(global_qfq_sources),
        "formula_version": FORMULA_VERSION,
        "eligible_members": len(eligible_universe),
        "sector_count": len(metrics),
    }
    return {
        "trade_date": trade_date,
        "previous_session": previous_date,
        "flow_meta": flow_meta,
        "mapping_meta": mapping_meta,
        "qfq_source_counts": dict(global_qfq_sources),
        "qfq_pair_count": len(qfq),
        "eligible_member_count": len(eligible_universe),
        "missing_qfq_count": int(exclusions["no_same_anchor_qfq_pair"]),
        "crosscheck_outliers": [x for rows in mismatch_by_sector.values() for x in rows],
        "sector_count": len(metrics),
        "sectors_with_at_least_5_members": sum(m["member_count"] >= 5 for m in metrics),
        "600460_sector_metric": next((m for m in metrics if m["sector"] == mapping.get("600460")), None),
        "dataset_manifest_sha256": _sha256_text(json.dumps(dataset_manifest, sort_keys=True)),
        "metrics": metrics,
        "lineage": lineage,
    }


def persist(result: dict, *, supersede_incomplete: bool = False) -> dict:
    conn = get_conn()
    day = result["trade_date"]
    superseded_count = 0
    # Preserve conflicts for review. A matching prior import is an idempotent
    # no-op; any unsourced or different row blocks the whole transaction.
    existing_metrics = int(conn.execute(
        "SELECT COUNT(*) FROM sector_daily_metrics WHERE trade_date=? AND sector_type='行业'",
        (day,),
    ).fetchone()[0])
    existing_lineage = int(conn.execute(
        "SELECT COUNT(*) FROM sector_daily_metrics_lineage WHERE trade_date=? AND sector_type='行业'",
        (day,),
    ).fetchone()[0])
    if existing_metrics or existing_lineage:
        if existing_metrics == existing_lineage == len(result["metrics"]):
            rows = conn.execute(
                "SELECT sector,formula_version,qfq_input_manifest_sha256,"
                "flow_source_file_sha256,mapping_source_file_sha256 "
                "FROM sector_daily_metrics_lineage WHERE trade_date=? AND sector_type='行业'",
                (day,),
            ).fetchall()
            existing = {
                (r["sector"], r["formula_version"], r["qfq_input_manifest_sha256"],
                 r["flow_source_file_sha256"], r["mapping_source_file_sha256"])
                for r in rows
            }
            expected = {
                (r["sector"], r["formula_version"], r["qfq_input_manifest_sha256"],
                 r["flow_source_file_sha256"], r["mapping_source_file_sha256"])
                for r in result["lineage"]
            }
            if existing == expected:
                return {"status": "already_present_same_formula", "rows": existing_metrics}
        if not supersede_incomplete:
            raise RuntimeError("existing_sector_metrics_conflict_not_overwritten")

        old_rows = conn.execute(
            """SELECT m.*,l.validation_status,l.source_data_date,
                      l.flow_source_file_sha256,l.mapping_source_file_sha256,
                      l.adjustment_basis,l.adjustment_anchor_date,
                      l.qfq_source_counts_json,l.qfq_input_manifest_sha256,
                      l.formula_version,l.evidence_json
                 FROM sector_daily_metrics m
                 JOIN sector_daily_metrics_lineage l
                   ON l.trade_date=m.trade_date AND l.sector=m.sector
                  AND l.sector_type=m.sector_type
                WHERE m.trade_date=? AND m.sector_type='行业'""",
            (day,),
        ).fetchall()
        if len(old_rows) != existing_metrics or len(old_rows) != existing_lineage:
            raise RuntimeError("existing_sector_metrics_lineage_incomplete")
        new_by_sector = {str(row["sector"]): row for row in result["metrics"]}
        lineage_by_sector = {str(row["sector"]): row for row in result["lineage"]}
        if {str(row["sector"]) for row in old_rows} != set(new_by_sector):
            raise RuntimeError("existing_sector_metrics_sector_set_conflict")
        for old in old_rows:
            sector = str(old["sector"])
            replacement = new_by_sector.get(sector)
            replacement_lineage = lineage_by_sector.get(sector)
            if replacement is None or replacement_lineage is None:
                raise RuntimeError("existing_sector_metrics_replacement_missing")
            same_inputs = (
                old["source_data_date"] == day
                and old["flow_source_file_sha256"] == replacement_lineage["flow_source_file_sha256"]
                and old["mapping_source_file_sha256"] == replacement_lineage["mapping_source_file_sha256"]
                and old["adjustment_basis"] == "qfq"
                and old["adjustment_anchor_date"] == day
            )
            if (not same_inputs or old["member_count"] >= 5
                    or replacement["member_count"] < 5
                    or replacement["member_count"] <= old["member_count"]):
                raise RuntimeError("existing_sector_metrics_not_supersedable")
            try:
                evidence = json.loads(replacement_lineage["evidence_json"] or "{}")
            except (TypeError, ValueError):
                evidence = {}
            evidence["superseded_incomplete_snapshot"] = {
                "reason": "same_day_verified_qfq_coverage_increased",
                "member_count": old["member_count"],
                "net_amount": old["net_amount"],
                "pct_chg_mean": old["pct_chg_mean"],
                "qfq_source_counts_json": old["qfq_source_counts_json"],
                "qfq_input_manifest_sha256": old["qfq_input_manifest_sha256"],
                "formula_version": old["formula_version"],
                "evidence_json": old["evidence_json"],
            }
            replacement_lineage["evidence_json"] = json.dumps(
                evidence, ensure_ascii=False, sort_keys=True,
            )
            superseded_count += 1

    metric_cols = (
        "trade_date", "sector", "sector_type", "member_count", "net_amount",
        "net_rate_median", "pct_chg_mean", "breadth", "amount_median",
        "excess_vs_market", "seat_count", "provisional",
    )
    lineage_cols = (
        "trade_date", "sector", "sector_type", "validation_status", "source_id",
        "source_data_date", "flow_source_file_sha256", "mapping_snapshot_date",
        "mapping_source_file_sha256", "adjustment_basis", "adjustment_anchor_date",
        "qfq_source_counts_json", "qfq_input_manifest_sha256", "formula_version",
        "included_member_count", "excluded_missing_qfq_count", "evidence_json", "created_at",
    )
    conn.execute("BEGIN IMMEDIATE")
    try:
        for row in result["metrics"]:
            params = tuple(row.get(col) for col in metric_cols)
            conn.execute(
                f"INSERT INTO sector_daily_metrics({','.join(metric_cols)}) "
                f"VALUES({','.join('?' for _ in metric_cols)}) "
                "ON CONFLICT(trade_date,sector,sector_type) DO UPDATE SET "
                + ",".join(f"{col}=excluded.{col}" for col in metric_cols[3:]),
                params,
            )
        for row in result["lineage"]:
            params = tuple(row.get(col) for col in lineage_cols)
            conn.execute(
                f"INSERT INTO sector_daily_metrics_lineage({','.join(lineage_cols)}) "
                f"VALUES({','.join('?' for _ in lineage_cols)}) "
                "ON CONFLICT(trade_date,sector,sector_type) DO UPDATE SET "
                + ",".join(f"{col}=excluded.{col}" for col in lineage_cols[3:]),
                params,
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {
        "status": "superseded_incomplete" if superseded_count else "inserted",
        "rows": len(result["metrics"]),
        "superseded_rows": superseded_count,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="核验并生成有来源血缘的平安行业日指标")
    parser.add_argument("--trade-date", required=True, help="YYYY-MM-DD；必须有同日平安资金流和行业映射")
    parser.add_argument("--dry-run", action="store_true", help="仅核验和计算，不写数据库")
    parser.add_argument(
        "--supersede-incomplete", action="store_true",
        help="仅当同源同日已有行业行低于5成分且新核验覆盖更多时，保留旧值血缘后更新",
    )
    args = parser.parse_args()
    try:
        datetime.strptime(args.trade_date, "%Y-%m-%d")
    except ValueError as exc:
        raise SystemExit("trade-date must be YYYY-MM-DD") from exc
    result = build_day(args.trade_date)
    write_result = ({"status": "dry_run", "rows": 0} if args.dry_run
                    else persist(result, supersede_incomplete=args.supersede_incomplete))
    print(json.dumps({
        "status": write_result["status"],
        "trade_date": result["trade_date"],
        "previous_session": result["previous_session"],
        "pingan_flow_rows": result["flow_meta"]["input_row_count"],
        "pingan_flow_sha256": result["flow_meta"]["source_file_sha256"],
        "pingan_mapping_rows": result["mapping_meta"]["row_count"],
        "pingan_mapping_sha256": result["mapping_meta"]["source_file_sha256"],
        "qfq_source_counts": result["qfq_source_counts"],
        "qfq_pairs": result["qfq_pair_count"],
        "eligible_members": result["eligible_member_count"],
        "excluded_missing_qfq": result["missing_qfq_count"],
        "crosscheck_outlier_count": len(result["crosscheck_outliers"]),
        "sectors": result["sector_count"],
        "sectors_with_at_least_5_members": result["sectors_with_at_least_5_members"],
        "600460_metric": result["600460_sector_metric"],
        "dataset_manifest_sha256": result["dataset_manifest_sha256"],
        "persistence": write_result,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
