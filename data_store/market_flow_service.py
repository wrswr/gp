"""Shared persistence boundary for normalized daily capital-flow records."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re

_FLOW_COMPARISON_FIELDS = (
    "close", "pct_change", "net_amount", "net_amount_rate", "buy_elg_amount", "buy_elg_amount_rate",
    "buy_lg_amount", "buy_lg_amount_rate", "buy_md_amount", "buy_md_amount_rate",
    "buy_sm_amount", "buy_sm_amount_rate",
)
import pandas as pd


def persist_pingan_flow_records(records: list[dict]) -> dict:
    if not records:
        return {"status": "empty", "rows_processed": 0, "rows_written": 0}
    from data_store import market_snapshot_repo, moneyflow_repo
    from data_store.connection import get_conn

    from data_store.stock_universe import is_current_stock_universe_member

    dates = {str(row.get("trade_date") or "") for row in records}
    if len(dates) != 1:
        return {"status": "rejected", "reason": "multiple_trade_dates", "rows_processed": len(records)}
    date = dates.pop()
    codes = [str(row.get("ts_code") or "") for row in records]
    if len(set(codes)) != len(codes):
        return {"status": "rejected", "reason": "duplicate_stock_codes", "rows_processed": len(records)}
    if any(
        row.get("source") != "pingan_terminal"
        or not str(row.get("name") or "").strip()
        or not is_current_stock_universe_member(code, row.get("name"))
        or not re.fullmatch(r"[0-9a-f]{64}", str(row.get("terminal_file_sha256") or ""))
        for code, row in zip(codes, records)
    ):
        return {"status": "rejected", "reason": "unverified_source_or_stock", "rows_processed": len(records)}

    conn = get_conn()
    date_keys = (date, date.replace("-", ""))
    conn.execute("BEGIN IMMEDIATE")
    try:
        existing_daily = {}
        fields = ",".join(_FLOW_COMPARISON_FIELDS)
        for day_key, code, source, *values in conn.execute(
            f"SELECT trade_date,ts_code,source,{fields} FROM market_flow_daily WHERE trade_date IN (?,?)",
            date_keys,
        ):
            existing_daily.setdefault(code, []).append((day_key, source or "unknown", tuple(values)))
        existing_rank = {str(row[0]) for row in conn.execute(
            "SELECT ts_code FROM moneyflow_dc WHERE trade_date IN (?,?) AND top_n=0", date_keys,
        )}
        existing = set(existing_daily) | existing_rank
        imported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        conflicts = []
        if existing.intersection(codes):
            verified = market_snapshot_repo.get_verified_pingan_flow_pairs(trade_dates=date_keys, connection=conn)
            for code, row in zip(codes, records):
                if code not in existing:
                    continue
                prior = existing_daily.get(code, [])
                values = tuple(row.get(field) for field in _FLOW_COMPARISON_FIELDS)
                if (len(prior) == 1 and (prior[0][0], code) in verified
                        and prior[0][2] == values):
                    continue
                source_ids = sorted({item[1] for item in prior})
                reason = "existing_other_source" if any(s not in {"pingan_terminal", "unknown"} for s in source_ids) else "unverified_or_different_existing_pair"
                payload = json.dumps(row, ensure_ascii=False, sort_keys=True, allow_nan=False)
                digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                sources = json.dumps({"market_flow_daily": source_ids, "moneyflow_dc_has_key": code in existing_rank})
                conflicts.append((date, code, digest, row["terminal_file_sha256"], payload, sources, reason, imported_at))
        archived = conn.executemany(
            """INSERT INTO pingan_flow_conflict_observation
               (trade_date,ts_code,payload_sha256,file_sha256,incoming_json,existing_sources_json,conflict_reason,recorded_at)
               VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(trade_date,ts_code,payload_sha256) DO NOTHING""",
            conflicts,
        ).rowcount
        new_rows = [
            {**row, "terminal_imported_at": imported_at}
            for code, row in zip(codes, records) if code not in existing
        ]
        frame = pd.DataFrame(new_rows)
        flow_written = market_snapshot_repo.upsert_flow_df(frame)
        money_written = moneyflow_repo.upsert_df(frame, top_n=0)
        if flow_written != len(new_rows) or money_written != len(new_rows):
            raise RuntimeError("PingAn flow tables did not write the same batch")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {
        "status": "ready",
        "trade_date": date,
        "rows_processed": len(records),
        "market_flow_daily_written": int(flow_written),
        "moneyflow_dc_top_n_0_written": int(money_written),
        "skipped_existing_keys": sorted(set(codes) & existing),
        "conflicting_existing_count": len(conflicts),
        "conflict_rows_archived": archived,
    }
