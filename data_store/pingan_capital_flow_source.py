"""Parser for the official PingAn terminal capital-flow table export.

The terminal export is a GBK tab-separated text file even when its suffix is
``.xls``. PingAn exposes large/mid/small order groups, not a separate
super-large bucket; this adapter preserves that distinction and validates the
snapshot date against the project's local daily quote cache before returning
records for storage.
"""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import math
import re
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from data_store.stock_universe import (
    CURRENT_STOCK_UNIVERSE,
    SH_SZ_MAINBOARD_PREFIXES,
    is_current_stock_universe_member,
    is_sh_sz_mainboard_code,
)


class PingAnFlowExportError(ValueError):
    """The official terminal export cannot be safely normalized."""


def _number(value: Any) -> float | None:
    text = str(value or "").strip().replace(",", "").replace("，", "")
    if not text or text in {"--", "—", "-", "N/A", "nan"}:
        return None
    try:
        value = float(text.replace("+", ""))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _read_rows(path: Path):
    raw = path.read_bytes()
    if raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise PingAnFlowExportError("该文件是二进制 Excel；请使用平安终端的制表文本导出")
    text = None
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            candidate = raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        if any("代码" in line and "名称" in line for line in candidate.splitlines()[:6]):
            text = candidate
            break
    if text is None:
        raise PingAnFlowExportError("无法识别平安终端导出编码或表头")
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter="\t", strict=True))
    header_index = next(
        (i for i, row in enumerate(rows[:8]) if len(row) >= 23 and str(row[0]).strip() == "代码"),
        None,
    )
    if header_index is None:
        raise PingAnFlowExportError("导出缺少资金流表头")
    header = [str(value).strip() for value in rows[header_index]]
    # The terminal's native TXT export pads display columns with extra tabs.
    # The older XLS-labelled TSV keeps the original field positions.
    native_txt = len(header) == 57 and all(not value for value in header[1::2])
    if native_txt:
        header = [value for value in header if value]
        expected_fields = (
            "代码", "名称", "涨幅%", "现价", "净流入",
            *("LIURU", "LIUCHU", "JINGE", "JINGEZB", "ZE", "ZEZB") * 3,
            "涨速%", "量比", "换手%", "总手", "金额",
        )
        if tuple(header) != expected_fields:
            raise PingAnFlowExportError("原生文本的资金流列顺序不符合预期")
        data_rows = []
        for row in rows[header_index + 1:]:
            values = [str(value).strip() for value in row if str(value).strip()]
            if values and len(values) != len(expected_fields):
                raise PingAnFlowExportError("原生文本含无法辨认列位置的记录")
            if values:
                data_rows.append(values)
        return raw, data_rows
    required = ("代码", "名称", "涨幅%", "现价", "净流入")
    if any(value not in header[:5] for value in required):
        raise PingAnFlowExportError(f"资金流表头不符合预期：{header[:5]!r}")
    return raw, rows[header_index + 1 :]


def _trade_date(value: str) -> str:
    digits = re.sub(r"\D", "", str(value or ""))
    if len(digits) != 8:
        raise PingAnFlowExportError(f"交易日期必须为 YYYYMMDD：{value!r}")
    try:
        return datetime.strptime(digits, "%Y%m%d").strftime("%Y-%m-%d")
    except ValueError as exc:
        raise PingAnFlowExportError(f"交易日期无效：{value!r}") from exc


def _ts_code(code_text: str) -> tuple[str, str]:
    text = str(code_text or "").strip().upper()
    match = re.fullmatch(r"(SH|SZ|BJ)?(\d{6})", text)
    if not match:
        return "", ""
    prefix, code = match.groups()
    exchange = prefix or ("SH" if code.startswith("6") else "BJ" if code.startswith(("4", "8")) else "SZ")
    return code, f"{code}.{exchange}"


def _value(cells: list[str], position: int) -> float | None:
    return _number(cells[position] if position < len(cells) else "")


def _native_quote_reference(path: Path, flow_path: Path, trade_date: str):
    """Read a separate terminal quote table captured before the next open."""
    from data_store.official_calendar import calendar_rows
    from data_store.source_rights_gate import require_source_rights

    require_source_rights("pingan_terminal", "ohlcv", "current_review", frequency="1d")
    zone = ZoneInfo("Asia/Shanghai")
    day = datetime.fromisoformat(trade_date).date()
    next_window = day + timedelta(days=14)
    schedule, _ = calendar_rows(trade_date, next_window.isoformat())
    if not schedule or schedule[0] != (day.strftime("%Y%m%d"), 1):
        raise PingAnFlowExportError("交易日历无法确认导出交易日")
    next_session = next((d for d, opened in schedule[1:] if opened), None)
    if not next_session:
        raise PingAnFlowExportError("交易日历无法确认后一交易日")
    cutoff = datetime.combine(datetime.strptime(next_session, "%Y%m%d").date(), time(9, 15), zone)
    closed = datetime.combine(day, time(15), zone)
    captured = [datetime.fromtimestamp(file.stat().st_mtime, zone) for file in (path, flow_path)]
    if any(not closed <= stamp < cutoff for stamp in captured):
        raise PingAnFlowExportError("报价与资金文件须在收盘后至下一交易日集合竞价前导出")

    raw = path.read_bytes()
    rows = [
        [cell.strip() for cell in line.split("\t") if cell.strip()]
        for line in raw.decode("gb18030").splitlines() if line.strip()
    ]
    if not rows or len(rows[0]) < 26:
        raise PingAnFlowExportError("报价文本缺少预期的报价列")
    header = rows[0]
    required_labels = ("代码", "名称", "涨幅%", "现价", "总手", "昨收", "开盘", "最高", "最低", "金额")
    if header[0] != "代码" or header[1] != "名称":
        raise PingAnFlowExportError("报价文本的列顺序不符合预期")
    positions: dict[str, int] = {}
    for label in required_labels:
        matches = [idx for idx, col in enumerate(header) if col == label]
        if len(matches) != 1:
            raise PingAnFlowExportError(f"报价文本缺少唯一列：{label}")
        positions[label] = matches[0]
    idx_pct = positions["涨幅%"]
    idx_close = positions["现价"]
    idx_vol = positions["总手"]
    idx_prev = positions["昨收"]
    idx_open = positions["开盘"]
    idx_high = positions["最高"]
    idx_low = positions["最低"]
    idx_amt = positions["金额"]
    records = []
    seen = set()
    for row in rows[1:]:
        if len(row) != len(header):
            raise PingAnFlowExportError("报价文本含无法辨认列位置的记录")
        code, ts_code = _ts_code(row[0])
        if not row[1] or not is_current_stock_universe_member(code, row[1]):
            continue
        if not row[0].startswith("SH" if code.startswith("6") else "SZ"):
            raise PingAnFlowExportError("报价文本的代码与交易所不一致")
        if ts_code in seen:
            raise PingAnFlowExportError(f"报价文本含重复代码：{ts_code}")
        seen.add(ts_code)
        pct, close, volume, prev, opn, high, low, amount = (
            _value(row, i) for i in (idx_pct, idx_close, idx_vol, idx_prev, idx_open, idx_high, idx_low, idx_amt)
        )
        if any(v is None for v in (pct, close, volume, prev, opn, high, low, amount)):
            continue
        if not (0 < low <= min(close, opn) <= max(close, opn) <= high and prev > 0
                and volume > 0 and amount > 0 and low - .05 <= amount / volume <= high + .05
                and abs((close / prev - 1) * 100 - pct) < .021):
            continue
        records.append({"ts_code": ts_code, "close": close, "pct_chg": pct, "volume": volume, "amount": amount})
    return pd.DataFrame(records, columns=["ts_code", "close", "pct_chg", "volume", "amount"]), {
        "source_id": "pingan_terminal",
        "verification_method": "separate_native_post_close_quote_table",
        "file_name": path.name,
        "file_sha256": sha256(raw).hexdigest(),
        "file_mtime": captured[0].isoformat(),
        "flow_file_mtime": captured[1].isoformat(),
        "eligible_quotes": len(records),
    }


def _tdx_quote_reference(connection, day: str, contract_id: str):
    """Match a terminal flow export against the same-session anchored TDX closes."""
    from datetime import date, timedelta
    from data_store.official_calendar import calendar_rows

    start = (date.fromisoformat(day) - timedelta(days=14)).isoformat()
    calendar, _ = calendar_rows(start, day)
    sessions = [f"{key[:4]}-{key[4:6]}-{key[6:]}" for key, opened in calendar if opened]
    if len(sessions) < 2 or sessions[-1] != day:
        raise PingAnFlowExportError("TDX verification requires a completed exchange session")
    previous = sessions[-2]
    quotes = pd.read_sql_query(
        """SELECT b.code, p.close AS prior_close, q.close AS close
           FROM ohlcv_observation_batch b
           JOIN ohlcv_observation_bar p ON p.batch_id=b.batch_id AND p.ts=?
           JOIN ohlcv_observation_bar q ON q.batch_id=b.batch_id AND q.ts=?
           WHERE b.source='tongdaxin_terminal' AND b.dataset='ohlcv' AND b.frequency='1d'
             AND b.fetch_status='success' AND b.adjustment_contract_status='known'
             AND b.adjustment_contract_id=?
             AND json_extract(b.adjustment_contract_json,'$.adjustment_mode')='qfq'
             AND json_extract(b.adjustment_contract_json,'$.basis_reference')=?
             AND json_extract(b.adjustment_contract_json,'$.parameters.adjustment_anchor_date')=?
             AND p.close>0 AND q.close>0""",
        connection, params=(previous + " 00:00:00", day + " 00:00:00",
                            contract_id, f"front_adjusted_as_of_{day}", day),
    )
    if quotes.empty:
        raise PingAnFlowExportError("No verified TDX reference closes under the requested contract")
    conflicting = quotes.groupby("code")[["prior_close", "close"]].nunique().max(axis=1)
    quotes = quotes[~quotes["code"].isin(conflicting[conflicting > 1].index)].drop_duplicates("code").copy()
    quotes["ts_code"] = quotes["code"].map(lambda code: _ts_code(str(code))[1])
    quotes["pct_chg"] = (quotes["close"] / quotes["prior_close"] - 1) * 100
    return quotes, {
        "verification_method": "independent_tdx_qfq_anchor_close_and_previous_session_change",
        "source_id": "tongdaxin_terminal", "adjustment_contract_id": contract_id,
        "previous_session": previous, "reference_codes": len(quotes),
        "conflicting_reference_codes": int((conflicting > 1).sum()),
    }


def parse_terminal_flow_export(path: str | Path, trade_date: str, *, connection=None, quote_file=None,
                               tdx_qfq_contract_id=None):
    """Return normalized per-stock rows plus a reconciliation report.

    Amounts are normalized from CNY to ten-thousand CNY. ``net_amount`` is
    PingAn's large-order net (the available main-flow proxy); the full all-size
    net is preserved in raw fields. The absent super-large subgroup remains
    NULL instead of being treated as zero.

    Collection scope is intentionally restricted to ordinary, non-ST
    Shanghai/Shenzhen main-board stocks. The terminal export may contain the
    whole market, but out-of-scope rows are counted and never returned for DB
    insertion. Expand ``data_store.stock_universe`` only when the project
    explicitly adds other boards.
    """
    path = Path(path)
    day = _trade_date(trade_date)
    raw, data_rows = _read_rows(path)
    quote_evidence = None
    if quote_file is not None and tdx_qfq_contract_id is not None:
        raise PingAnFlowExportError("Select exactly one explicit quote verification source")
    if quote_file is not None:
        quotes, quote_evidence = _native_quote_reference(Path(quote_file), path, day)
    else:
        if connection is None:
            from data_store.connection import get_conn
            connection = get_conn()
        if tdx_qfq_contract_id is not None:
            quotes, quote_evidence = _tdx_quote_reference(connection, day, tdx_qfq_contract_id)
        else:
            latest = connection.execute("SELECT MAX(REPLACE(trade_date, '-', '')) FROM market_daily").fetchone()[0]
            if latest != day.replace("-", ""):
                raise PingAnFlowExportError(
                    f"导出日 {day} 不是本地日行情最新交易日 {latest or 'unknown'}，不入库"
                )
            quotes = pd.read_sql_query(
                "SELECT ts_code, close, pct_chg FROM market_daily WHERE REPLACE(trade_date, '-', '')=?",
                connection, params=(day.replace("-", ""),),
            )
    quote_by_code = {str(row.ts_code): row for row in quotes.itertuples(index=False)}
    records: list[dict[str, Any]] = []
    reject_counts: dict[str, int] = {}
    amount_sum_mismatches = 0
    verified_close = verified_change = 0

    def reject(reason: str):
        reject_counts[reason] = reject_counts.get(reason, 0) + 1

    for cells in data_rows:
        if not cells or not any(str(cell).strip() for cell in cells):
            continue
        code, ts_code = _ts_code(cells[0] if cells else "")
        if not code:
            reject("invalid_code")
            continue
        name = str(cells[1] if len(cells) > 1 else "").strip()
        if not is_current_stock_universe_member(code, name):
            if not is_sh_sz_mainboard_code(code):
                reject("outside_shanghai_shenzhen_mainboard")
            else:
                reject("st_stock")
            continue
        pct_change, close, all_net = _value(cells, 2), _value(cells, 3), _value(cells, 4)
        large_net, large_ratio = _value(cells, 7), _value(cells, 8)
        mid_net, mid_ratio = _value(cells, 13), _value(cells, 14)
        small_net, small_ratio = _value(cells, 19), _value(cells, 20)
        total_turnover = _value(cells, 27)
        if not name or close is None or pct_change is None:
            reject("missing_quote_fields")
            continue
        quote = quote_by_code.get(ts_code)
        if quote is None:
            reject("no_local_quote_for_trade_date")
            continue
        if quote.close is None or abs(float(quote.close) - close) >= 0.011:
            reject("close_mismatch")
            continue
        verified_close += 1
        if quote.pct_chg is None or abs(float(quote.pct_chg) - pct_change) >= 0.021:
            reject("change_mismatch")
            continue
        verified_change += 1
        if quote_file is not None and (
            _value(cells, 26) != quote.volume or total_turnover != quote.amount
        ):
            reject("quote_volume_or_amount_mismatch")
            continue
        if any(value is None for value in (all_net, large_net, mid_net, small_net)):
            reject("missing_flow_components")
            continue
        components = large_net + mid_net + small_net
        if abs(all_net - components) > max(1000.0, abs(all_net) * 0.005):
            amount_sum_mismatches += 1
            reject("all_order_net_does_not_reconcile")
            continue
        # PingAn exports ratio fields as fractions (e.g. 0.21 = 21%). The
        # project stores percentage points (21.0), and amounts in ten-thousand CNY.
        row = {
            "trade_date": day, "ts_code": ts_code, "name": name,
            "pct_change": pct_change, "close": close,
            "net_amount": large_net / 10_000.0,
            "net_amount_rate": large_ratio * 100.0 if large_ratio is not None else None,
            "buy_elg_amount": None, "buy_elg_amount_rate": None,
            "buy_lg_amount": large_net / 10_000.0,
            "buy_lg_amount_rate": large_ratio * 100.0 if large_ratio is not None else None,
            "buy_md_amount": mid_net / 10_000.0,
            "buy_md_amount_rate": mid_ratio * 100.0 if mid_ratio is not None else None,
            "buy_sm_amount": small_net / 10_000.0,
            "buy_sm_amount_rate": small_ratio * 100.0 if small_ratio is not None else None,
            "amount_unit": "万元", "source": "pingan_terminal",
            "detail_level": "large_mid_small; super_large_unavailable",
            "terminal_total_net_amount_cny": all_net,
            "terminal_total_turnover_cny": total_turnover,
            "terminal_main_flow_basis": "large_order_net_proxy",
            "terminal_raw_code": str(cells[0]).strip(),
        }
        records.append(row)

    report = {
        "source_id": "pingan_terminal", "dataset": "capital_flow",
        "trade_date": day, "file_name": path.name,
        "collection_scope": CURRENT_STOCK_UNIVERSE,
        "scope_definition": {
            "label": "沪深主板普通股（排除 ST/*ST）",
            "allowed_prefixes": list(SH_SZ_MAINBOARD_PREFIXES),
            "excluded": ["科创板", "创业板", "北交所", "B股", "指数", "ST/*ST"],
            "future_expansion": "显式更新 data_store.stock_universe 后再采集其他板块",
        },
        "file_sha256": sha256(raw).hexdigest(),
        "quote_evidence": quote_evidence,
        "file_bytes": len(raw), "input_rows": sum(bool(row and any(str(v).strip() for v in row)) for row in data_rows),
        "accepted_quote_verified_rows": len(records),
        "verified_close_rows": verified_close, "verified_change_rows": verified_change,
        "amount_sum_mismatches": amount_sum_mismatches,
        "rejected_rows_by_reason": reject_counts,
        "mapping": {
            "amount_unit": "CNY -> 万元 (divide by 10000)",
            "ratio_unit": "source fraction -> percentage points (multiply by 100)",
            "net_amount": "PingAn large-order net; main-flow proxy, not super-large+large total",
            "buy_elg_amount": None,
            "buy_lg_amount": "PingAn large-order group",
            "buy_md_amount": "PingAn medium-order group",
            "buy_sm_amount": "PingAn small-order group",
            "all_size_net": "preserved in terminal_total_net_amount_cny and raw_json; not used as main-flow net",
        },
    }
    return records, report


def require_current_review_access():
    """Use only the owner-confirmed local current-review scope."""
    from data_store.source_rights_gate import require_source_rights
    return require_source_rights(
        "pingan_terminal", "capital_flow", "current_review", frequency="1d"
    )
