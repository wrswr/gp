"""Build a full PingAn QFQ observation only from a verified same-source suffix.

PingAn exports are immutable snapshots. This module extends an older history
only when its overlap with the newer PingAn export proves one constant price
rebasing factor, unchanged turnover fields, and complete exchange-calendar
coverage. It never merges into canonical OHLCV or alters either input batch.
"""
from __future__ import annotations

import calendar
import json
import math
from datetime import date
from statistics import median

import pandas as pd

from data_store import data_coverage_repo
from data_store.connection import readonly_conn
from data_store.source_rights_gate import require_source_rights
from data_store.stock_universe import require_current_stock_universe

SOURCE = "pingan_terminal"
PROVIDER = "pingan_desktop_terminal"
CONTRACT_VERSION = "pingan-desktop-qfq-verified-extension-v1"
PRICE_FIELDS = ("open", "high", "low", "close")
ALL_FIELDS = (*PRICE_FIELDS, "volume", "amount")


def _batch(conn, batch_id: str) -> tuple[dict, pd.DataFrame]:
    header = conn.execute(
        """SELECT batch_id,code,frequency,source,adjustment_contract_json,
                  adjustment_contract_status,requested_start,requested_end,
                  received_at,observed_start,observed_end,row_count,payload_sha256,
                  fetch_status,provider_contract_version,provider_payload_json
             FROM ohlcv_observation_batch WHERE batch_id=?""",
        (batch_id,),
    ).fetchone()
    if header is None:
        raise ValueError(f"PingAn QFQ 批次不存在：{batch_id}")
    item = dict(header)
    item["contract"] = json.loads(item.pop("adjustment_contract_json") or "{}")
    item["payload"] = json.loads(item.pop("provider_payload_json") or "[]")
    rows = conn.execute(
        """SELECT ts AS timestamps,open,high,low,close,volume,amount
             FROM ohlcv_observation_bar WHERE batch_id=? ORDER BY ts""",
        (batch_id,),
    ).fetchall()
    frame = pd.DataFrame([dict(row) for row in rows])
    if not frame.empty:
        frame["timestamps"] = pd.to_datetime(frame["timestamps"], errors="raise")
    return item, frame


def _anchor_day(batch: dict) -> str:
    contract = batch["contract"]
    params = contract.get("parameters") or {}
    anchor = str(params.get("adjustment_anchor_date") or "")
    if (batch["source"] != SOURCE or contract.get("provider") != PROVIDER
            or contract.get("adjustment_mode") != "qfq"
            or contract.get("basis_reference_status") != "known"
            or contract.get("basis_reference") != f"front_adjusted_as_of_{anchor}"
            or params.get("included_completed_session") != anchor
            or params.get("requested_end") != anchor
            or params.get("adjustment_label") != "前复权"
            or params.get("export_interface") != "平安证券日线数据导出"
            or params.get("frequency") != "1d"):
        raise ValueError("批次不是具有有效末日锚点的平安前复权日线")
    try:
        if date.fromisoformat(anchor).isoformat() != anchor:
            raise ValueError
    except ValueError as exc:
        raise ValueError("平安前复权锚点日期无效") from exc
    if batch["fetch_status"] != "success" or batch["adjustment_contract_status"] != "known":
        raise ValueError("平安前复权输入批次未成功或复权契约未知")
    return anchor


def _series_is_valid(frame: pd.DataFrame, batch: dict) -> None:
    if frame.empty or len(frame) != int(batch["row_count"] or 0):
        raise ValueError("平安前复权批次行情行数与批次头不一致")
    timestamps = frame["timestamps"]
    if not timestamps.eq(timestamps.dt.normalize()).all() or timestamps.duplicated().any():
        raise ValueError("平安前复权批次存在非日线时间戳或重复交易日")
    if (timestamps.iloc[0].strftime("%Y-%m-%d %H:%M:%S") != batch["observed_start"]
            or timestamps.iloc[-1].strftime("%Y-%m-%d %H:%M:%S") != batch["observed_end"]):
        raise ValueError("平安前复权行情起止时间与批次头不一致")
    for field in ALL_FIELDS:
        values = pd.to_numeric(frame[field], errors="coerce")
        if values.isna().any() or not values.map(math.isfinite).all():
            raise ValueError(f"平安前复权批次存在无效字段：{field}")
    if (frame[list(PRICE_FIELDS)] <= 0).any().any() or (frame[["volume", "amount"]] < 0).any().any():
        raise ValueError("平安前复权批次存在非正价格或负成交量/额")
    if ((frame["high"] < frame[["open", "close"]].max(axis=1))
            | (frame["low"] > frame[["open", "close"]].min(axis=1))
            | (frame["high"] < frame["low"])).any():
        raise ValueError("平安前复权批次 OHLC 关系无效")
    if data_coverage_repo.payload_sha256(frame) != batch["payload_sha256"]:
        raise ValueError("平安前复权行情内容摘要与批次头不一致")


def _earliest_allowed(anchor: date) -> date:
    year = anchor.year - 2
    return date(year, anchor.month, min(anchor.day, calendar.monthrange(year, anchor.month)[1]))


def extend_verified_pingan_qfq(code: str, name: str, suffix_batch_id: str) -> dict:
    """Append a complete, source-isolated QFQ extension through the suffix anchor."""
    code = require_current_stock_universe(code, name)
    require_source_rights(SOURCE, "ohlcv", "historical_research", frequency="1d")

    with readonly_conn() as conn:
        if conn is None:
            raise ValueError("未找到本地行情数据库")
        suffix, newer = _batch(conn, suffix_batch_id)
        if suffix["code"] != code or suffix["frequency"] != "1d":
            raise ValueError("平安前复权后缀批次股票或频率不匹配")
        anchor_text = _anchor_day(suffix)
        anchor = date.fromisoformat(anchor_text)
        _series_is_valid(newer, suffix)
        suffix_days = newer["timestamps"].dt.strftime("%Y-%m-%d")
        if suffix_days.iloc[-1] != anchor_text:
            raise ValueError("平安前复权后缀批次没有包含锚点交易日")
        if not any(
            isinstance(item, dict)
            and item.get("anchor_check") in {
                "same_session_pingan_terminal_hd1_ohlcv",
                "same_session_market_daily_ohlcv",
            }
            for item in suffix["payload"]
        ):
            raise ValueError("平安前复权后缀缺少同日原始行情锚点核验记录")

        earliest = _earliest_allowed(anchor)
        start_text = earliest.isoformat()
        suffix_start = str(suffix["observed_start"])[:10]
        candidates = conn.execute(
            """SELECT batch_id,observed_start,observed_end,row_count,received_at
                 FROM ohlcv_observation_batch
                WHERE code=? AND frequency='1d' AND source=? AND fetch_status='success'
                  AND adjustment_contract_status='known'
                  AND observed_start<? AND observed_end>=? AND observed_end<?
                  AND json_extract(adjustment_contract_json,'$.adjustment_mode')='qfq'
                  AND json_extract(adjustment_contract_json,'$.provider')=?
                ORDER BY observed_end DESC,row_count DESC,received_at DESC,batch_id DESC""",
            (code, SOURCE, suffix_start, start_text, anchor_text, PROVIDER),
        ).fetchall()
        base = None
        older = None
        for row in candidates:
            candidate, frame = _batch(conn, row["batch_id"])
            try:
                _anchor_day(candidate)
                _series_is_valid(frame, candidate)
            except ValueError:
                continue
            overlap = set(frame["timestamps"]) & set(newer["timestamps"])
            if len(overlap) >= 5:
                base, older = candidate, frame
                break
        if base is None:
            return {"status": "no_verified_same_source_base", "code": code,
                    "suffix_batch_id": suffix_batch_id, "overlap_sessions": 0}

        older_rows = {pd.Timestamp(row.timestamps): row._asdict()
                      for row in older.itertuples(index=False)}
        newer_rows = {pd.Timestamp(row.timestamps): row._asdict()
                      for row in newer.itertuples(index=False)}
        overlap_days = sorted(set(older_rows) & set(newer_rows))
        scale_samples = [
            float(newer_rows[day]["close"]) / float(older_rows[day]["close"])
            for day in overlap_days if float(older_rows[day]["close"]) > 0
        ]
        if len(scale_samples) != len(overlap_days):
            raise ValueError("平安前复权重叠区间收盘价无效")
        price_factor = median(scale_samples)
        if not math.isfinite(price_factor) or price_factor <= 0:
            raise ValueError("平安前复权重叠区间不能确定复权因子")
        max_price_diff = 0.0
        max_volume_diff = 0.0
        max_amount_diff = 0.0
        for day in overlap_days:
            left, right = older_rows[day], newer_rows[day]
            for field in PRICE_FIELDS:
                scaled = round(float(left[field]) * price_factor + 1e-10, 2)
                difference = abs(scaled - round(float(right[field]), 2))
                max_price_diff = max(max_price_diff, difference)
            max_volume_diff = max(max_volume_diff, abs(float(left["volume"]) - float(right["volume"])))
            max_amount_diff = max(max_amount_diff, abs(float(left["amount"]) - float(right["amount"])))
        if max_price_diff > 0.01001 or max_volume_diff > 1.0 or max_amount_diff > 1.0:
            raise ValueError(
                "平安前复权重叠区间无法证明同一价格基准/成交量额一致；原批次保留且不拼接"
            )

        combined: dict[pd.Timestamp, dict] = {}
        for day, row in older_rows.items():
            iso = day.strftime("%Y-%m-%d")
            if not start_text <= iso <= anchor_text:
                continue
            item = {key: row[key] for key in ("open", "high", "low", "close", "volume", "amount")}
            for field in PRICE_FIELDS:
                item[field] = round(float(item[field]) * price_factor + 1e-10, 2)
            combined[day] = item
        for day, row in newer_rows.items():
            iso = day.strftime("%Y-%m-%d")
            if start_text <= iso <= anchor_text:
                combined[day] = {
                    key: (float(row[key]) if row[key] is not None else None)
                    for key in ("open", "high", "low", "close", "volume", "amount")
                }

        calendar_rows = conn.execute(
            "SELECT cal_date,is_open FROM trade_calendar WHERE cal_date BETWEEN ? AND ? ORDER BY cal_date",
            (earliest.strftime("%Y%m%d"), anchor.strftime("%Y%m%d")),
        ).fetchall()
        expected_calendar_days = set(pd.date_range(earliest, anchor).strftime("%Y%m%d"))
        if {str(row["cal_date"]) for row in calendar_rows} != expected_calendar_days:
            raise ValueError("两年窗口的官方交易日历记录不完整")
        expected = {
            pd.Timestamp(f"{row['cal_date'][:4]}-{row['cal_date'][4:6]}-{row['cal_date'][6:8]}")
            for row in calendar_rows if int(row["is_open"]) == 1
        }
        missing = sorted(day.strftime("%Y-%m-%d") for day in expected - set(combined))
        unexpected = sorted(day.strftime("%Y-%m-%d") for day in set(combined) - expected)
        if missing or unexpected:
            return {"status": "calendar_coverage_incomplete", "code": code,
                    "suffix_batch_id": suffix_batch_id, "expected_sessions": len(expected),
                    "observed_sessions": len(expected & set(combined)),
                    "missing_sessions": missing[:20], "unexpected_sessions": unexpected[:20]}

        rows = [{"timestamps": day.strftime("%Y-%m-%d 00:00:00"), **combined[day]}
                for day in sorted(combined)]
        frame = pd.DataFrame(rows)
        extension_contract = {
            "source": SOURCE, "provider": PROVIDER, "adjustment_mode": "qfq",
            "basis_reference_status": "known",
            "basis_reference": f"front_adjusted_as_of_{anchor_text}",
            "parameters": {
                "adjustment_anchor_date": anchor_text,
                "included_completed_session": anchor_text,
                "adjustment_label": "前复权",
                "export_interface": "平安证券日线数据导出",
                "frequency": "1d", "requested_start": start_text,
                "requested_end": anchor_text, "volume_unit": "shares",
                "amount_unit": "CNY",
                "method": "same_source_overlap_verified_constant_price_rebase",
                "source_batch_ids": [base["batch_id"], suffix["batch_id"]],
                "source_payload_sha256": [base["payload_sha256"], suffix["payload_sha256"]],
                "overlap_sessions": len(overlap_days), "price_rebase_factor": price_factor,
            },
        }
        payload_hash = data_coverage_repo.payload_sha256(frame)
        existing = conn.execute(
            """SELECT batch_id,payload_sha256 FROM ohlcv_observation_batch
                WHERE code=? AND frequency='1d' AND source=? AND fetch_status='success'
                  AND provider_contract_version=?
                  AND json_extract(adjustment_contract_json,'$.basis_reference')=?
                  AND observed_start=? AND observed_end=?""",
            (code, SOURCE, CONTRACT_VERSION, f"front_adjusted_as_of_{anchor_text}",
             str(frame.iloc[0]["timestamps"]), str(frame.iloc[-1]["timestamps"])),
        ).fetchall()
        if existing:
            if any(row["payload_sha256"] != payload_hash for row in existing):
                raise ValueError("同一平安前复权扩展区间已有内容冲突，未覆盖")
            return {"status": "already_extended", "code": code,
                    "batch_id": existing[0]["batch_id"], "rows": len(frame),
                    "overlap_sessions": len(overlap_days)}
        # Reopen a short write transaction only after all source validation and
        # calendar checks have completed against the read-only snapshot.

    provider_payload = [{
        "derived_from_batch_ids": [base["batch_id"], suffix["batch_id"]],
        "derived_from_payload_sha256": [base["payload_sha256"], suffix["payload_sha256"]],
        "derivation": "same_source_overlap_verified_constant_price_rebase",
        "overlap_sessions": len(overlap_days), "price_rebase_factor": price_factor,
        "max_rounded_ohlc_difference": max_price_diff,
        "max_volume_difference_shares": max_volume_diff,
        "max_amount_difference_cny": max_amount_diff,
        "expected_exchange_sessions": len(expected), "observed_exchange_sessions": len(frame),
        "anchor_evidence": suffix["payload"],
    }]
    batch_id = data_coverage_repo.record_observation_only(
        code=code, frequency="1d", source=SOURCE,
        adjustment_contract=extension_contract,
        requested_start=start_text, requested_end=anchor_text,
        received_at=suffix["received_at"], frame=frame,
        provider_contract_version=CONTRACT_VERSION,
        provider_payload=provider_payload,
    )
    return {"status": "extended", "code": code, "batch_id": batch_id,
            "rows": len(frame), "start": start_text, "end": anchor_text,
            "overlap_sessions": len(overlap_days), "new_sessions": len(set(newer_rows) - set(older_rows)),
            "price_rebase_factor": price_factor}
