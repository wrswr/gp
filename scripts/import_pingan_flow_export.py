#!/usr/bin/env python3
"""Import a user-exported PingAn capital-flow snapshot into Lumo's flow tables."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from datetime import datetime, timezone
from pathlib import Path
import sys

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store import market_snapshot_repo, moneyflow_repo
from data_store.connection import get_conn
from data_store.pingan_capital_flow_source import (
    parse_terminal_flow_export,
    require_current_review_access,
)


def _dump(path: Path, payload: dict):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser(description="导入平安终端官方资金流制表文本导出")
    parser.add_argument("--file", required=True, help="平安终端导出的 .xls/.tsv/.txt 文件")
    parser.add_argument("--trade-date", required=True, help="数据交易日 YYYYMMDD")
    parser.add_argument("--quote-file", help="用于同日核验的平安原生收盘报价 TXT")
    parser.add_argument("--tdx-qfq-contract-id", help="用同一交易日锚定的通达信前复权合同核验收盘价与涨跌幅")
    parser.add_argument("--expected-rows", type=int, help="核验通过行数与该值不符时取消导入")
    parser.add_argument("--manifest", help="可选的 JSON 审计清单输出路径")
    args = parser.parse_args()

    decision = require_current_review_access()
    records, report = parse_terminal_flow_export(
        args.file, args.trade_date, quote_file=args.quote_file,
        tdx_qfq_contract_id=args.tdx_qfq_contract_id,
    )
    if not records:
        raise RuntimeError("导出文件没有通过本地交易日行情核对的有效资金流行")
    if args.expected_rows is not None and len(records) != args.expected_rows:
        raise RuntimeError(f"资金流核验通过 {len(records)} 行，预期 {args.expected_rows} 行")

    date = report["trade_date"]
    code_counts = Counter(record["ts_code"] for record in records)
    duplicate_codes = sorted(code for code, count in code_counts.items() if count > 1)
    if duplicate_codes:
        raise RuntimeError(f"资金流导出含重复股票代码，整批拒收：{', '.join(duplicate_codes[:10])}")
    imported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    quote_evidence = report.get("quote_evidence") or {}
    conn = get_conn()
    # Check both tables under the same write lock. Either both rows commit
    # or neither does, including when an existing key is found in one table.
    conn.execute("BEGIN IMMEDIATE")
    try:
        date_keys = (date, date.replace("-", ""))
        before_flow = {row[0] for row in conn.execute(
            "SELECT ts_code FROM market_flow_daily WHERE trade_date IN (?,?)", date_keys
        )}
        before_moneyflow = {row[0] for row in conn.execute(
            "SELECT ts_code FROM moneyflow_dc WHERE trade_date IN (?,?) AND top_n=0", date_keys
        )}
        existing_codes = set(code_counts) & (before_flow | before_moneyflow)
        new_rows = [
            {
                **record,
                "terminal_file_sha256": report["file_sha256"],
                "terminal_file_name": report["file_name"],
                "terminal_imported_at": imported_at,
                "terminal_flow_captured_at": datetime.fromtimestamp(
                    Path(args.file).stat().st_mtime, timezone.utc
                ).isoformat(timespec="seconds"),
                "terminal_provider_published_at": None,
                "terminal_quote_file_sha256": quote_evidence.get("file_sha256"),
                "terminal_quote_file_name": quote_evidence.get("file_name"),
                "terminal_quote_file_mtime": quote_evidence.get("file_mtime"),
                "terminal_flow_file_mtime": quote_evidence.get("flow_file_mtime"),
                "terminal_quote_verification_method": quote_evidence.get("verification_method"),
                "terminal_quote_adjustment_contract_id": quote_evidence.get("adjustment_contract_id"),
            }
            for record in records if record["ts_code"] not in existing_codes
        ]
        frame = pd.DataFrame(new_rows)
        flow_upserted = market_snapshot_repo.upsert_flow_df(frame)
        moneyflow_upserted = moneyflow_repo.upsert_df(frame, top_n=0)
        if flow_upserted != len(new_rows) or moneyflow_upserted != len(new_rows):
            raise RuntimeError("资金流两张表写入行数不一致，已取消本批写入")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    after_flow = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT ts_code) FROM market_flow_daily WHERE trade_date=?", (date,)
    ).fetchone()
    after_moneyflow = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT ts_code) FROM moneyflow_dc WHERE trade_date=? AND top_n=0", (date,)
    ).fetchone()
    sample = conn.execute(
        "SELECT trade_date,ts_code,name,net_amount,buy_elg_amount,buy_lg_amount,buy_md_amount,buy_sm_amount,source,detail_level "
        "FROM market_flow_daily WHERE trade_date=? AND ts_code='000001.SZ'", (date,)
    ).fetchone()

    manifest = {
        "schema_version": "pingan-flow-ingest-v2",
        "status": "completed",
        "source_access_decision": decision.reason_code,
        "database": str(conn.execute("PRAGMA database_list").fetchone()[2]),
        "imported_at": imported_at,
        "collection_scope": report.get("collection_scope"),
        "scope_definition": report.get("scope_definition"),
        "parse_report": report,
        "existing_rows_before": {
            "market_flow_daily": len(before_flow), "moneyflow_dc_top_n_0": len(before_moneyflow),
        },
        "rows_processed": len(records),
        "inserted_rows": {
            "market_flow_daily": int(flow_upserted), "moneyflow_dc_top_n_0": int(moneyflow_upserted),
        },
        "skipped_existing_codes": sorted(existing_codes),
        "rows_after": {
            "market_flow_daily": {"rows": int(after_flow[0]), "codes": int(after_flow[1])},
            "moneyflow_dc_top_n_0": {"rows": int(after_moneyflow[0]), "codes": int(after_moneyflow[1])},
        },
        "sample_market_flow_daily_000001.SZ": dict(sample) if sample else None,
    }
    output = Path(args.manifest) if args.manifest else Path(args.file).with_name("pingan_ingest_manifest.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    _dump(output, manifest)
    print(json.dumps({
        "status": manifest["status"], "trade_date": date,
        "collection_scope": manifest["collection_scope"],
        "parsed_in_scope": len(records), "market_flow_daily": dict(rows=int(after_flow[0]), codes=int(after_flow[1])),
        "moneyflow_dc_top_n_0": dict(rows=int(after_moneyflow[0]), codes=int(after_moneyflow[1])),
        "inserted_rows": manifest["inserted_rows"],
        "skipped_existing_codes": len(existing_codes),
        "manifest": str(output),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
