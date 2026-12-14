#!/usr/bin/env python3
"""Validate and ingest native PingAn front-adjusted daily exports."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data_store import data_coverage_repo
from data_store.connection import get_conn, readonly_conn
from data_store.source_rights_gate import require_source_rights
from data_store.stock_universe import require_current_stock_universe

SOURCE = "pingan_terminal"
SHANGHAI = ZoneInfo("Asia/Shanghai")
FIELDS = ("open", "high", "low", "close", "volume", "amount")


def _parse_export(path: Path, anchor: date):
    payload = path.read_bytes()
    try:
        text = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = payload.decode("gb18030")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    header = re.fullmatch(r"([0-9]{6})\s+(.+?)\s+日线\s+前复权", lines[0] if lines else "")
    if (not header or len(lines) < 4
            or lines[1].split() != "日期 开盘 最高 最低 收盘 成交量 成交额".split()
            or not re.fullmatch(r"数据来源[：:]金融终端2\.0[（(]平安金融终端[）)]", lines[-1])):
        raise ValueError("需使用平安终端原始日线前复权导出，文件头、字段或来源说明不匹配")
    code = require_current_stock_universe(header[1], header[2])
    name = header[2].strip()
    rows = []
    for line in lines[2:-1]:
        cells = line.split()
        if len(cells) != 7:
            raise ValueError("日线导出包含无效列数")
        day = datetime.strptime(cells[0], "%m/%d/%Y").date()
        values = [float(value) for value in cells[1:]]
        op, high, low, close, volume, amount = values
        if (not all(math.isfinite(value) for value in values)
                or low <= 0 or not low <= min(op, close) <= max(op, close) <= high
                or volume < 0 or amount < 0):
            raise ValueError(f"{code} {day} 日线价格、成交量或成交额无效")
        if rows and day.isoformat() <= rows[-1]["timestamps"][:10]:
            raise ValueError(f"{code} 日期重复或顺序异常")
        rows.append({"timestamps": f"{day.isoformat()} 00:00:00", **dict(zip(FIELDS, values))})
    if not rows:
        raise ValueError(f"{code} 导出没有日线数据")
    if rows[-1]["timestamps"][:10] != anchor.isoformat():
        raise ValueError(f"{code} 导出最后一根日线不等于指定复权基准日")
    first = date.fromisoformat(rows[0]["timestamps"][:10])
    try:
        earliest = date(anchor.year - 2, anchor.month, anchor.day)
    except ValueError:
        # Feb 29 anchor: use the last valid date in February two years earlier.
        earliest = date(anchor.year - 2, 2, 28)
    earliest = max(date(2024, 1, 1), earliest)
    if first < max(date(2024, 1, 1), earliest):
        raise ValueError(f"{code} 超出补数允许的两年范围")
    if first > earliest + timedelta(days=7) or len(rows) < 450:
        raise ValueError(
            f"{code} 平安前复权导出历史不完整：起始日 {first.isoformat()}，"
            f"共 {len(rows)} 根；要求覆盖 {earliest.isoformat()} 起且至少 450 根"
        )
    return code, name, pd.DataFrame(rows), hashlib.sha256(payload).hexdigest()


def _terminal_cache_anchor(terminal_root: Path, code: str, anchor: date):
    from scripts.import_pingan_day_cache import decode_day_file, file_sha256

    market = "shase" if code.startswith("6") else "sznse"
    relative = Path("history") / market / "day" / f"{code}.day"
    path = terminal_root / relative
    if not path.is_file():
        raise ValueError(f"{code} 平安终端本地缓存缺失")
    before = path.stat()
    cache_updated_at = datetime.fromtimestamp(before.st_mtime, SHANGHAI)
    close_cutoff = datetime.combine(anchor, time(15, 5), SHANGHAI)
    if cache_updated_at < close_cutoff:
        raise ValueError(f"{code} 平安终端缓存更新早于该日盘后核验时间")
    digest = file_sha256(path)
    records = decode_day_file(path)
    if file_sha256(path) != digest or path.stat().st_mtime_ns != before.st_mtime_ns:
        raise ValueError(f"{code} 平安终端缓存正在更新，请重试")
    row = next((row for row in records if row["timestamps"] == anchor.isoformat()), None)
    if row is None:
        raise ValueError(f"{code} 平安终端缓存缺少同日参考行情")
    return row, {
        "anchor_check": "same_session_pingan_terminal_hd1_ohlcv",
        "anchor_reference_file": relative.as_posix(),
        "anchor_reference_sha256": digest,
        "anchor_reference_updated_at": cache_updated_at.isoformat(),
    }


def _verify_anchor(conn, code, frame, anchor, *, terminal_root=None):
    ts_code = code + (".SH" if code.startswith("6") else ".SZ")
    trade_day = anchor.strftime("%Y%m%d")
    session = conn.execute(
        "SELECT 1 FROM trade_calendar WHERE cal_date=? AND is_open=1", (trade_day,)
    ).fetchone()
    if session is None:
        raise ValueError(f"{trade_day} 缺少已确认的开市日历记录")
    ref = conn.execute(
        "SELECT open,high,low,close,vol,amount FROM market_daily WHERE ts_code=? AND trade_date=?",
        (ts_code, trade_day),
    ).fetchone()
    if ref is not None and all(value is not None for value in ref):
        reference = {field: ref[field] for field in FIELDS[:4]}
        # market_daily is the legacy compatibility table: volume is in lots
        # (100 shares) and amount is in thousand CNY. PingAn exports use shares
        # and CNY, so normalize both before comparing.
        reference["volume"] = ref["vol"] * 100
        reference["amount"] = ref["amount"] * 1000
        evidence = {"anchor_check": "same_session_market_daily_ohlcv"}
    elif terminal_root is not None:
        reference, evidence = _terminal_cache_anchor(terminal_root, code, anchor)
    else:
        raise ValueError(f"{code} 缺少同日参考行情，无法核对前复权末日价格")
    last = frame.iloc[-1]
    amount_tolerance = max(1000.0, abs(reference["amount"]) * 1e-6)
    if (any(not math.isclose(last[field], reference[field], abs_tol=0.011, rel_tol=0)
            for field in FIELDS[:4])
            or not math.isclose(last["volume"], reference["volume"], abs_tol=100, rel_tol=0)
            or not math.isclose(last["amount"], reference["amount"],
                                abs_tol=amount_tolerance, rel_tol=0)):
        raise ValueError(f"{code} 前复权末日价格、成交量或成交额与同日参考行情不一致")
    return evidence


def _verify_existing_overlap(conn, code: str, day: str, frame: pd.DataFrame) -> None:
    prices = {
        row[0]: tuple(row[1:])
        for row in frame.loc[:, ["timestamps", *FIELDS]].itertuples(index=False, name=None)
    }
    existing = conn.execute(
        """SELECT o.ts,o.open,o.high,o.low,o.close,o.volume,o.amount
           FROM ohlcv_observation_batch b
           JOIN ohlcv_observation_bar o ON o.batch_id=b.batch_id
           WHERE b.source=? AND b.code=? AND b.frequency='1d'
             AND b.fetch_status='success' AND b.adjustment_contract_status='known'
             AND json_extract(b.adjustment_contract_json,'$.basis_reference')=?
             AND o.ts BETWEEN ? AND ?""",
        (SOURCE, code, f"front_adjusted_as_of_{day}", min(prices), max(prices)),
    )
    for timestamp, *values in existing:
        if timestamp in prices and tuple(values) != prices[timestamp]:
            raise ValueError(f"{code} {timestamp[:10]} 与同一复权基准的已有平安日线冲突")


def import_exports(
    paths: list[Path], anchor: date, *, write: bool = False, terminal_root: Path | None = None,
    isolate_invalid: bool = False,
) -> dict:
    if datetime.now(SHANGHAI) < datetime.combine(anchor, time(15, 5), SHANGHAI):
        raise ValueError("指定交易日尚未收盘")
    require_source_rights(SOURCE, "ohlcv", "current_review", frequency="1d")
    day = anchor.isoformat()
    pending = []
    report = []
    extension_jobs = []
    with readonly_conn() as conn:
        if conn is None:
            raise ValueError("未找到用于行情比对的数据库")
        parsed = {}
        for path in paths:
            try:
                item = _parse_export(path, anchor)
            except (OSError, ValueError) as exc:
                if not isolate_invalid:
                    raise
                report.append({"file": path.name, "status": "rejected", "error": str(exc)})
                continue
            parsed.setdefault(item[0], []).append((path, item))
        for code, inputs in parsed.items():
            if len(inputs) > 1:
                error = f"{code} 出现多个输入文件，请先核对来源"
                if not isolate_invalid:
                    raise ValueError(error)
                report.extend({"file": path.name, "code": code, "status": "rejected", "error": error}
                              for path, _ in inputs)
                continue
            path, (_, name, frame, file_digest) = inputs[0]
            try:
                anchor_evidence = _verify_anchor(conn, code, frame, anchor, terminal_root=terminal_root)
                _verify_existing_overlap(conn, code, day, frame)
                payload_digest = data_coverage_repo.payload_sha256(frame)
                existing = conn.execute(
                    """SELECT batch_id,payload_sha256 FROM ohlcv_observation_batch
                        WHERE source=? AND code=? AND frequency='1d' AND fetch_status='success'
                          AND adjustment_contract_status='known'
                          AND json_extract(adjustment_contract_json,'$.basis_reference')=?
                          AND observed_start=?""",
                    (SOURCE, code, f"front_adjusted_as_of_{day}", frame.iloc[0]["timestamps"]),
                ).fetchall()
                if any(row["payload_sha256"] != payload_digest for row in existing):
                    raise ValueError(f"{code} 同日同区间已有不同内容的平安前复权批次")
                if existing:
                    report.append({"code": code, "status": "already_ingested", "batch_id": existing[0]["batch_id"]})
                    if write:
                        extension_jobs.append({"code": code, "name": name,
                                               "suffix_batch_id": existing[0]["batch_id"]})
                    continue
                pending.append((code, name, frame, path.name, file_digest, anchor_evidence))
            except ValueError as exc:
                if not isolate_invalid:
                    raise
                report.append({"file": path.name, "code": code, "status": "rejected", "error": str(exc)})
    for code, name, frame, filename, file_digest, anchor_evidence in pending:
        entry = {"code": code, "rows": len(frame), "file_sha256": file_digest, "status": "validated"}
        if write:
            start = frame.iloc[0]["timestamps"][:10]
            try:
                entry["batch_id"] = data_coverage_repo.record_observation_only(
                    code=code, frequency="1d", source=SOURCE, requested_start=start,
                    requested_end=day, received_at=None, frame=frame,
                    before_commit=lambda: _verify_existing_overlap(get_conn(), code, day, frame),
                    provider_contract_version="pingan-desktop-qfq-daily-text-v1",
                    provider_payload=[{"file_name": filename, "file_sha256": file_digest,
                                       "export_header": [code, name, "日线", "前复权"],
                                       **anchor_evidence}],
                    adjustment_contract={
                        "source": SOURCE, "provider": "pingan_desktop_terminal",
                        "adjustment_mode": "qfq", "basis_reference_status": "known",
                        "basis_reference": f"front_adjusted_as_of_{day}",
                        "parameters": {
                            "adjustment_anchor_date": day, "included_completed_session": day,
                            "adjustment_label": "前复权", "export_interface": "平安证券日线数据导出",
                            "frequency": "1d", "requested_start": start, "requested_end": day,
                            "volume_unit": "shares", "amount_unit": "CNY",
                        },
                    },
                )
            except ValueError as exc:
                if not isolate_invalid:
                    raise
                report.append({"file": filename, "code": code, "status": "rejected", "error": str(exc)})
                continue
            entry["status"] = "written"
            extension_jobs.append({"code": code, "name": name,
                                   "suffix_batch_id": entry["batch_id"]})
        report.append(entry)
    extensions = []
    if write:
        from data_store.pingan_qfq_extension import extend_verified_pingan_qfq

        for job in extension_jobs:
            try:
                extensions.append(extend_verified_pingan_qfq(**job))
            except (OSError, ValueError, PermissionError) as exc:
                extensions.append({"status": "extension_rejected", "code": job["code"],
                                   "suffix_batch_id": job["suffix_batch_id"],
                                   "error": str(exc)})
    rejected = sum(item["status"] == "rejected" for item in report)
    if rejected:
        status = "rejected" if rejected == len(paths) else "partial"
    else:
        status = "partial" if any(
            item.get("status") not in {"extended", "already_extended"}
            for item in extensions
        ) else "ready"
    return {
        "status": status,
        "files_rejected": rejected,
        "trade_date": day,
        "files": len(paths),
        "rows_written": sum(item["rows"] for item in report if item["status"] == "written"),
        "exports": report,
        "history_extensions": extensions,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trade-date", required=True, type=date.fromisoformat)
    parser.add_argument("--write", action="store_true", help="把通过核验的源观测独立入库")
    parser.add_argument("--terminal-root", type=Path, help="盘后本地缓存核验路径，仅在库内缺同日参考时读取")
    parser.add_argument("exports", type=Path, nargs="+")
    args = parser.parse_args()
    anchor = args.trade_date
    try:
        result = import_exports(args.exports, anchor, write=args.write, terminal_root=args.terminal_root)
    except (OSError, ValueError, PermissionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

