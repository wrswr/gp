"""Hard mine-sweeping filter & persistent user stock blacklist for Lumo Trade.

Uses 100% real local SQLite data (verified QFQ bars, daily_basic, stock_related_news,
stock_unlock_schedule, and user-managed stock_blacklist) to filter out junk/shell/
high-risk A-share companies before they enter candidate rankings or holding plans.
"""
from __future__ import annotations

import re
import sqlite3
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

DEFAULT_DB_PATH = None


def _resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser()
    from data_store.connection import db_path as shared_db_path

    return shared_db_path()

_BLACKLIST_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stock_blacklist (
    code TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""

_SEVERE_NEWS_PATTERNS = [
    ("证监会立案/立案调查", re.compile(r"证监会立案|立案调查|涉嫌违法违规|立案告知书")),
    ("退市风险/实施ST", re.compile(r"退市风险警示|被实施风险警示|实施ST|实施\*ST|终止上市")),
    ("财务造假/审计非标", re.compile(r"财务造假|虚假陈述|无法表示意见|否定意见")),
    ("实控人风险/清仓减持", re.compile(r"实控人被留置|实际控制人被留置|清仓式减持|违规担保|资金占用")),
]

HARD_MINE_RULES_SUMMARY = [
    "手动永久黑名单（用户拉黑的标的永久屏蔽）",
    "ST / *ST / 退市警示股直接剔除",
    "低价面值退市高危：最新收盘价 < 3.00 元",
    "僵尸股流动性雷：近 20 日日均成交额 < 5000 万元，或零成交天数 ≥ 3 天",
    "资不抵债雷：市净率 PB < 0（净资产为负）",
    "近 90 天高危公告一票否决：立案调查 / 退市风险警示 / 财务造假 / 实控人留置 / 清仓式减持",
]


def _normalize_code(raw: str) -> str:
    text = str(raw or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    digits = "".join(ch for ch in text if ch.isdigit())
    return digits.zfill(6) if digits and len(digits) <= 6 else text


def _connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(_resolve_db_path(db_path)), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute(_BLACKLIST_SCHEMA_SQL)
    conn.commit()
    return conn


def _read_connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    resolved = _resolve_db_path(db_path)
    conn = sqlite3.connect(resolved.resolve().as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def ensure_blacklist_table(db_path: str | Path | None = None) -> None:
    conn = _connect(db_path)
    conn.close()


import time as _time
_NAME_CACHE_TTL_SEC = 6 * 3600
_NAME_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def _load_stock_name_map(
    db_path: str | Path | None,
    requested_codes: list[str] | tuple[str, ...],
) -> dict[str, str]:
    """Resolve only requested symbols through indexed code columns.

    Scanning every historical row with ``SELECT DISTINCT`` made a cold name
    lookup expensive on the multi-gigabyte runtime database. The supported
    source tables all have code indexes, so restrict each query to the symbols
    the caller needs and keep positive results in a per-database cache.
    """
    resolved_db_path = _resolve_db_path(db_path)
    key = str(resolved_db_path.resolve())
    now_ts = _time.monotonic()
    cached_entry = _NAME_CACHE.get(key)
    if cached_entry is None or (now_ts - cached_entry[0]) > _NAME_CACHE_TTL_SEC:
        mapping: dict[str, str] = {}
        _NAME_CACHE[key] = (now_ts, mapping)
    else:
        mapping = cached_entry[1]
    requested = list(dict.fromkeys(
        code for raw in requested_codes
        if (code := _normalize_code(raw)).isdigit() and len(code) == 6
    ))
    missing = {code for code in requested if code not in mapping}
    if not missing:
        return mapping

    alias_to_code: dict[str, str] = {}
    for code in missing:
        for alias in (code, f"{code}.SH", f"{code}.SZ", f"SH{code}", f"SZ{code}"):
            alias_to_code[alias] = code
    aliases = list(alias_to_code)
    sources = [
        ("market_flow_daily", "ts_code", "name"),
        ("external_moneyflow_observation", "ts_code", "name"),
        ("quant_radar_stock_daily", "code", "name"),
        ("dragon_tiger_list", "ts_code", "name"),
        ("opportunity_item", "code", "name"),
    ]
    conn = _read_connect(resolved_db_path)
    try:
        for tbl, col_c, col_n in sources:
            if not missing:
                break
            if not _table_exists(conn, tbl):
                continue
            active_aliases = [alias for alias, code in alias_to_code.items() if code in missing]
            for offset in range(0, len(active_aliases), 500):
                batch = active_aliases[offset:offset + 500]
                placeholders = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f'SELECT "{col_c}", "{col_n}" FROM "{tbl}" '
                    f'WHERE "{col_c}" IN ({placeholders}) '
                    f'AND "{col_n}" IS NOT NULL AND "{col_n}" != ""',
                    batch,
                ).fetchall()
                for row in rows:
                    code = alias_to_code.get(str(row[0] or "").strip().upper())
                    name = str(row[1] or "").strip()
                    if (code in missing and name and name != code and not name.isdigit()):
                        mapping[code] = name
                        missing.remove(code)
                if not missing:
                    break
    finally:
        conn.close()
    return mapping


def resolve_stock_names(
    codes: list[str],
    db_path: str | Path | None = None,
) -> dict[str, str]:
    """Resolve 6-digit A-share codes to Chinese stock names from local SQLite tables."""
    requested = list(dict.fromkeys(
        code for raw in codes
        if (code := _normalize_code(raw)).isdigit() and len(code) == 6
    ))
    if not requested:
        return {}
    name_map = _load_stock_name_map(db_path, requested)
    result: dict[str, str] = {}
    for code in requested:
        if code in name_map:
            result[code] = name_map[code]
    return result


def list_blacklist(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT code, name, reason, created_at FROM stock_blacklist ORDER BY created_at DESC"
        ).fetchall()
        items = [dict(r) for r in rows]
    finally:
        conn.close()
    missing_codes = [it["code"] for it in items if not str(it.get("name") or "").strip()]
    if missing_codes:
        resolved = resolve_stock_names(missing_codes, db_path=db_path)
        for it in items:
            if not str(it.get("name") or "").strip() and it["code"] in resolved:
                it["name"] = resolved[it["code"]]
    return items


def get_blacklist_map(db_path: str | Path | None = None) -> dict[str, dict[str, Any]]:
    return {item["code"]: item for item in list_blacklist(db_path)}


def add_to_blacklist(
    code: str,
    name: str = "",
    reason: str = "",
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    norm = _normalize_code(code)
    if not norm or not norm.isdigit() or len(norm) != 6:
        raise ValueError("请输入 6 位有效 A 股代码")
    clean_name = str(name or "").strip()[:40]
    if not clean_name:
        clean_name = resolve_stock_names([norm], db_path=db_path).get(norm, "")
    clean_reason = str(reason or "").strip()[:160] or "手动永久拉黑"
    now_iso = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
    conn = _connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO stock_blacklist (code, name, reason, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(code) DO UPDATE SET
                name = CASE WHEN excluded.name != '' THEN excluded.name ELSE stock_blacklist.name END,
                reason = excluded.reason,
                created_at = excluded.created_at
            """,
            (norm, clean_name, clean_reason, now_iso),
        )
        conn.commit()
        row = conn.execute(
            "SELECT code, name, reason, created_at FROM stock_blacklist WHERE code = ?",
            (norm,),
        ).fetchone()
        return dict(row) if row else {"code": norm, "name": clean_name, "reason": clean_reason, "created_at": now_iso}
    finally:
        conn.close()


def remove_from_blacklist(code: str, db_path: str | Path | None = None) -> bool:
    norm = _normalize_code(code)
    conn = _connect(db_path)
    try:
        cur = conn.execute("DELETE FROM stock_blacklist WHERE code = ?", (norm,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone()
    return row is not None


def _parse_day(value: Any) -> date | None:
    text = str(value or "").strip()[:10]
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def _parse_cutoff(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _load_recent_bars(
    conn: sqlite3.Connection,
    code: str,
    *,
    as_of_date: str | None = None,
    observation_cutoff_at: str | None = None,
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    target_day = _parse_day(as_of_date)
    cutoff = _parse_cutoff(observation_cutoff_at)
    if observation_cutoff_at and cutoff is None:
        return []
    if _table_exists(conn, "ohlcv_observation_bar") and _table_exists(conn, "ohlcv_observation_batch"):
        # Select and validate one complete source/anchor batch first. In
        # particular, raw_only is not itself a rejection or an approval: the
        # shared reader admits it only after QFQ contract, payload digest,
        # rights and same-day raw-anchor checks. Taking LIMIT over joined rows
        # before de-duplication would silently shorten the 20-session window.
        from analysis.forward_ledger import _load_latest_verified_qfq

        series, refs = _load_latest_verified_qfq(
            conn,
            min_bars=20,
            codes_filter={code},
            observation_cutoff_at=observation_cutoff_at,
            max_bar_date=target_day.isoformat() if target_day else None,
            return_refs=True,
        )
        source_ref = refs.get(code) or {}
        verified_bars = series.get(code) or []
        if verified_bars:
            bars = [
                {
                    **bar,
                    "_source_batch_id": source_ref.get("batch_id"),
                    "_source_received_at": source_ref.get("received_at"),
                    "_source_payload_sha256": source_ref.get("payload_sha256"),
                    "_source_adjustment_contract_id": source_ref.get("adjustment_contract_id"),
                    "_source_adjustment_anchor_date": source_ref.get("adjustment_anchor_date"),
                    "_source_anchor_ref": source_ref.get("anchor_ref"),
                }
                for bar in verified_bars[-20:]
            ]
    if not bars and cutoff is None and target_day is None and _table_exists(conn, "ohlcv"):
        rows = conn.execute(
            """
            SELECT ts, close, volume, amount
            FROM ohlcv
            WHERE code = ? AND frequency = '1d'
            ORDER BY ts DESC
            LIMIT 20
            """,
            (code,),
        ).fetchall()
        for r in reversed(rows):
            item = {
                "date": str(r["ts"] or "")[:10],
                "close": r["close"],
                "volume": r["volume"],
                "amount": r["amount"],
            }
            if _valid_price_volume_amount_bar(item):
                bars.append(item)
    return bars


def _valid_price_volume_amount_bar(item: dict[str, Any]) -> bool:
    """Do not turn missing/non-finite OHLCV fields into plausible zeros."""
    try:
        day = _parse_day(item.get("date"))
        close = float(item["close"])
        volume = float(item["volume"])
        amount = float(item["amount"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return bool(
        day is not None
        and all(math.isfinite(value) for value in (close, volume, amount))
        and close > 0
        and volume >= 0
        and amount >= 0
    )


def _blacklist_effective_at(
    bl_entry: dict[str, Any] | None,
    *,
    cutoff: datetime | None,
    target_day: date | None,
) -> bool:
    """P0-7 #3: Blacklist only takes effect at/after its created_at timestamp."""
    if not bl_entry:
        return False
    if cutoff is None and target_day is None:
        return True
    created_raw = bl_entry.get("created_at")
    if cutoff is not None:
        created_dt = _parse_cutoff(created_raw)
        if created_dt is None:
            created_d = _parse_day(created_raw)
            return bool(created_d is not None and created_d <= cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date())
        return created_dt <= cutoff
    created_d = _parse_day(created_raw)
    return bool(created_d is not None and target_day is not None and created_d <= target_day)

def _resolve_raw_close_for_face_value(
    conn: sqlite3.Connection,
    norm_code: str,
    bar: dict[str, Any],
    *,
    strict_pit: bool = False,
) -> tuple[float | None, str]:
    """Item 10: Prefer unadjusted RAW close for statutory face-value delisting (< 3.00 CNY).
    In strict PIT mode, never fall back to QFQ when RAW close is unavailable.
    """
    if bar.get("raw_close") is not None:
        try:
            rc = float(bar["raw_close"])
            if math.isfinite(rc) and rc > 0:
                return rc, "raw_bar"
        except (TypeError, ValueError):
            pass
    if str(bar.get("price_basis") or "").lower() == "raw":
        return float(bar["close"]), "raw_bar"
    bar_day = str(bar.get("date") or "")[:10]
    if bar_day and _table_exists(conn, "market_daily"):
        compact = bar_day.replace("-", "")
        try:
            row = conn.execute(
                "SELECT close FROM market_daily WHERE ts_code IN (?, ?, ?, ?) AND trade_date IN (?, ?) LIMIT 1",
                (norm_code, f"{norm_code}.SH", f"{norm_code}.SZ", f"{norm_code}.BJ", bar_day, compact),
            ).fetchone()
            if row and row[0] is not None:
                rc = float(row[0])
                if math.isfinite(rc) and rc > 0:
                    return rc, "raw_market_daily"
        except sqlite3.Error:
            pass
    if strict_pit:
        return None, "raw_unavailable"
    return float(bar["close"]), "qfq_fallback"


def evaluate_stock_mines(
    code: str,
    bars: list[dict[str, Any]] | None = None,
    name: str = "",
    db_path: str | Path | None = None,
    blacklist_map: dict[str, dict[str, Any]] | None = None,
    *,
    as_of_date: str | None = None,
    observation_cutoff_at: str | None = None,
) -> dict[str, Any]:
    """Evaluate hard mine-sweeping rules & warnings for a single A-share code."""
    # P0-7 #4: Reject malformed as_of_date immediately instead of silently treating as latest
    if as_of_date is not None and str(as_of_date).strip() != "":
        if _parse_day(as_of_date) is None:
            raise ValueError(f"invalid_as_of_date:{as_of_date}")
    cutoff = _parse_cutoff(observation_cutoff_at)
    target_day = _parse_day(as_of_date)
    is_historical_pit = bool(observation_cutoff_at or target_day is not None)
    requested_pit = bool(observation_cutoff_at)

    norm = _normalize_code(code)
    ts_code_prefix = f"{norm}."
    blocked_reasons: list[str] = []
    warning_reasons: list[str] = []
    flags: list[str] = []
    metrics: dict[str, Any] = {"pit_mode": is_historical_pit}

    # P0-7 #2: Never leak current stock name/ST status into historical PIT evaluation
    explicit_name = str(name or "").strip()
    if explicit_name:
        name = explicit_name
        metrics["identity_evidence_status"] = "available"
    elif not is_historical_pit:
        name = resolve_stock_names([norm], db_path=db_path).get(norm, "")
        metrics["identity_evidence_status"] = "available" if name else "unavailable"
    else:
        name = ""
        metrics["identity_evidence_status"] = "unavailable"
        if target_day is not None and observation_cutoff_at and cutoff is not None:
            try:
                from data_store.frozen_review_identity import read_frozen_review_identity
                ident = read_frozen_review_identity(target_day.isoformat(), observation_cutoff_at)
                if ident.get("status") == "ready":
                    for irow in (ident.get("rows") or []):
                        if _normalize_code(str(irow.get("code") or "")) == norm:
                            name = str(irow.get("name") or "").strip()
                            metrics["identity_evidence_status"] = "available"
                            break
            except Exception:
                pass
        if metrics["identity_evidence_status"] != "available":
            warning_reasons.append("历史时点证券名称/ST 状态未知，跳过当前名称匹配")

    conn = _read_connect(db_path)
    try:
        # 1. Manual permanent blacklist (P0-7 #3: effective only at/after created_at)
        bl_entry = None
        if blacklist_map is not None:
            bl_entry = blacklist_map.get(norm)
        elif _table_exists(conn, "stock_blacklist"):
            row = conn.execute(
                "SELECT code, name, reason, created_at FROM stock_blacklist WHERE code = ?",
                (norm,),
            ).fetchone()
            bl_entry = dict(row) if row else None
        else:
            warning_reasons.append("手工黑名单表缺失，状态待核")
        if _blacklist_effective_at(bl_entry, cutoff=cutoff, target_day=target_day):
            flags.append("manual_blacklist")
            blocked_reasons.append(f"永久黑名单：{bl_entry.get('reason') or '手动拉黑'}")
            if not name and not is_historical_pit and bl_entry.get("name"):
                name = str(bl_entry["name"])

        # 2. ST / Delisting name check (uses point-in-time name under PIT mode)
        upper_name = str(name or "").upper()
        if upper_name and ("ST" in upper_name or "退" in upper_name):
            flags.append("st_or_delisting")
            blocked_reasons.append(f"ST/退市警示标的（{name}）")

        # 3 & 4. Price (< 3.0 RAW) & 20d Liquidity (< 50M CNY or >= 3 zero-vol days)
        if bars is None or requested_pit:
            # PIT calls always resolve through the local immutable batch
            # verifier; caller-supplied dictionaries are not provenance.
            use_bars = _load_recent_bars(
                conn, norm, as_of_date=as_of_date,
                observation_cutoff_at=observation_cutoff_at,
            )
        else:
            use_bars = []
            for item in bars:
                if not isinstance(item, dict):
                    continue
                day = _parse_day(item.get("date"))
                if day is None or (target_day and day > target_day):
                    continue
                if not _valid_price_volume_amount_bar(item):
                    continue
                use_bars.append(item)
            use_bars.sort(key=lambda item: str(item.get("date") or ""))
        metrics["price_evidence_status"] = "available" if use_bars else "unavailable"
        bars_as_of = None
        if use_bars:
            bars_as_of = str(use_bars[-1].get("date") or "")[:10] or None
        if not use_bars:
            metrics["price_evidence_reason"] = (
                "invalid_observation_cutoff" if observation_cutoff_at and cutoff is None
                else "no_qfq_batch_received_by_cutoff" if requested_pit
                else "no_local_daily_bars"
            )
        if use_bars:
            recent = use_bars[-20:]
            last_close = float(recent[-1]["close"])
            metrics["last_close"] = round(last_close, 2)
            raw_close, price_basis = _resolve_raw_close_for_face_value(
                conn, norm, recent[-1], strict_pit=is_historical_pit,
            )
            metrics["face_value_price"] = round(raw_close, 2) if raw_close is not None else None
            metrics["face_value_price_basis"] = price_basis
            if raw_close is None:
                metrics["price_evidence_status"] = "unavailable"
                metrics["price_evidence_reason"] = "raw_close_unavailable_for_face_value"
                warning_reasons.append("未复权原价缺失，无法可靠校验面值退市风险")
            elif 0 < raw_close < 1.50:
                flags.append("low_price_lt_1_5")
                basis_note = "未复权" if price_basis.startswith("raw") else "前复权回退"
                blocked_reasons.append(f"极低价面值退市红线（{basis_note}收盘 {raw_close:.2f} 元 < 1.50 元）")
            elif 1.50 <= raw_close < 3.0:
                flags.append("low_price_lt_3")
                basis_note = "未复权" if price_basis.startswith("raw") else "前复权回退"
                blocked_reasons.append(f"低价面值退市高危（{basis_note}收盘 {raw_close:.2f} 元 < 3.00 元）")

            metrics["liquidity_evidence_status"] = "available" if len(recent) == 20 else "unavailable"
            if len(recent) == 20:
                zero_vol_days = sum(1 for b in recent if float(b["volume"]) <= 0)
                metrics["zero_vol_days_20d"] = zero_vol_days
                if zero_vol_days >= 3:
                    flags.append("illiquid_zero_vol")
                    blocked_reasons.append(f"近 20 日零成交/停牌达 {zero_vol_days} 天（流动性异常）")

                valid_amounts = [float(b["amount"]) for b in recent if float(b["amount"]) > 0]
                if len(valid_amounts) == 20:
                    avg_amt_cny = sum(valid_amounts) / len(valid_amounts)
                    avg_amt_wan = avg_amt_cny / 10000.0
                    metrics["avg_amount_20d_wan"] = round(avg_amt_wan, 1)
                    if avg_amt_cny < 50_000_000.0:
                        flags.append("low_liquidity_20d")
                        blocked_reasons.append(f"僵尸股流动性不足（近 20 日日均成交额 {avg_amt_wan:.0f} 万 < 5000 万）")
                else:
                    metrics["liquidity_evidence_status"] = "unavailable"
                    warning_reasons.append("近 20 日存在零成交额记录，无法可靠评估日均成交额")
            else:
                metrics["liquidity_evidence_reason"] = f"only_{len(recent)}_valid_bars_of_20"
                warning_reasons.append("成交量/成交额有效日不足 20 个，跳过近 20 日流动性判断")

        # 5. Financial health from daily_basic (PB < 0 => negative equity; PE_TTM < 0 => TTM loss)
        if _table_exists(conn, "daily_basic"):
            basic_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(daily_basic)")}
            if is_historical_pit and (cutoff is None or "received_at" not in basic_columns):
                db_row = None
                metrics["financial_evidence_status"] = "unavailable"
                metrics["financial_evidence_reason"] = "daily_basic_missing_receive_time_provenance"
                warning_reasons.append("财务排雷证据未知（daily_basic 没有接收时间，无法按该时点回放）")
            else:
                basic_where = ["ts_code LIKE ?"]
                basic_params: list[Any] = [ts_code_prefix + "%"]
                if target_day:
                    basic_where.append("replace(substr(trade_date, 1, 10), '-', '') <= ?")
                    basic_params.append(target_day.strftime("%Y%m%d"))
                receipt_column = ", received_at" if cutoff else ""
                db_row = conn.execute(
                    f"""
                    SELECT trade_date, pe_ttm, pb{receipt_column}
                    FROM daily_basic
                    WHERE {' AND '.join(basic_where)}
                    ORDER BY trade_date DESC
                    """,
                    basic_params,
                )
                # Compare aware instants, including offsets and subsecond precision.
                db_row = next((row for row in db_row if not cutoff or (
                    _parse_cutoff(row["received_at"]) is not None
                    and _parse_cutoff(row["received_at"]) <= cutoff)), None)
                metrics["financial_evidence_status"] = "available" if db_row else "unavailable"
                if not db_row:
                    metrics["financial_evidence_reason"] = "no_point_in_time_daily_basic_row"
            if db_row:
                pb_val = db_row["pb"]
                pe_ttm_val = db_row["pe_ttm"]
                if type(pb_val) not in (int, float) or not math.isfinite(pb_val):
                    metrics["financial_evidence_status"] = "unavailable"
                    metrics["financial_evidence_reason"] = "invalid_or_missing_pb"
                    warning_reasons.append("财务排雷证据未知（PB 缺失或无效）")
                else:
                    metrics["pb"] = round(float(pb_val), 2)
                    if float(pb_val) < 0:
                        flags.append("negative_net_assets")
                        blocked_reasons.append(f"资不抵债高危（PB={float(pb_val):.2f} < 0，净资产为负）")
                if type(pe_ttm_val) in (int, float) and math.isfinite(pe_ttm_val):
                    metrics["pe_ttm"] = round(float(pe_ttm_val), 2)
                    if float(pe_ttm_val) < 0:
                        flags.append("ttm_loss")
                        warning_reasons.append(f"滚动净利润亏损（PE_TTM={float(pe_ttm_val):.1f} < 0）")

        # 6. Severe announcements / news in recent 90 days
        if _table_exists(conn, "stock_related_news"):
            news_columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(stock_related_news)")}
            evaluation_day = target_day or _parse_day(bars_as_of) or datetime.now(timezone.utc).date()
            news_start = (evaluation_day - timedelta(days=90)).isoformat()
            if is_historical_pit and cutoff is None:
                news_rows = []
                metrics["news_evidence_status"] = "unavailable"
                metrics["news_evidence_reason"] = "invalid_observation_cutoff"
            elif cutoff:
                from data_store.stock_related_news_repo import latest_for_code
                snapshot = latest_for_code(norm, received_at_cutoff=cutoff.isoformat(), conn=conn)
                news_rows = []
                for item in snapshot.get("items", []):
                    published = _parse_cutoff(item.get("published_at"))
                    received = _parse_cutoff(item.get("available_at"))
                    if (published and received and published <= received <= cutoff
                            and news_start <= published.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
                            <= evaluation_day.isoformat()):
                        news_rows.append(item)
                    elif published is None:
                        pub_day = _parse_day(item.get("published_at"))
                        cutoff_day = cutoff.astimezone(ZoneInfo("Asia/Shanghai")).date()
                        # Date-only announcements strictly before cutoff_day are guaranteed PIT-available.
                        if (pub_day is not None and pub_day < cutoff_day
                                and news_start <= pub_day.isoformat() <= evaluation_day.isoformat()):
                            news_rows.append(item)
                metrics["news_evidence_status"] = "available" if news_rows else "unavailable"
                metrics["news_evidence_reason"] = snapshot.get("pit_status")
                if not news_rows:
                    warning_reasons.append("公告排雷证据待核（截止前版本或明确发布时间不足）")
            else:
                news_where = [
                    "code = ?",
                    "COALESCE(published_at, '') <> ''",
                    "substr(published_at, 1, 10) >= ?",
                    "substr(published_at, 1, 10) <= ?",
                ]
                news_params: list[Any] = [norm, news_start, evaluation_day.isoformat()]
                news_rows = conn.execute(
                    f"""
                    SELECT title, published_at
                    FROM stock_related_news
                    WHERE {' AND '.join(news_where)}
                    ORDER BY published_at DESC
                    LIMIT 60
                    """,
                    news_params,
                ).fetchall()
                metrics["news_evidence_status"] = "available" if news_rows else "no_qualifying_rows"
            matched_labels: set[str] = set()
            clean_name = re.sub(r"^\*?S?T", "", str(name or "")).strip()
            roundup_re = re.compile(r"盘后公告|晚间公告|早知道|公告集锦|公告一览|多家公司|突发！")
            for nr in news_rows:
                title = str(nr["title"] or "")
                pub = str(nr["published_at"] or "")[:10]
                # Reject generic multi-stock news roundups unless title explicitly names this stock
                is_roundup = bool(roundup_re.search(title))
                mentions_self = bool(
                    (clean_name and len(clean_name) >= 2 and clean_name in title)
                    or (norm and norm in title)
                )
                if is_roundup and not mentions_self:
                    continue
                if not mentions_self:
                    continue
                for label, pattern in _SEVERE_NEWS_PATTERNS:
                    if label not in matched_labels and pattern.search(title):
                        matched_labels.add(label)
                        flags.append("severe_news_90d")
                        short_title = title[:32] + ("…" if len(title) > 32 else "")
                        blocked_reasons.append(f"近90天高危公告【{label}】（{pub} {short_title}）")
                        break

        # 7. Unlock supply must be read from the exact PIT snapshot. A missing
        # timestamp, stale date, legacy payload, or unknown ratio unit is not a
        # clean result and cannot be used as a 10% warning input.
        unlock_as_of = str(as_of_date or bars_as_of or "").strip() or None
        try:
            from data_store.unlock_schedule_repo import read_unlock_schedule_window

            if (bars_as_of and as_of_date
                    and str(as_of_date).strip()[:10] != bars_as_of):
                unlock = {
                    "status": "unavailable",
                    "completeness_status": "unverified",
                    "reason": "unlock_as_of_date_mismatch_with_price_bars",
                }
            else:
                unlock = read_unlock_schedule_window(
                    norm,
                    as_of_date=unlock_as_of,
                    observation_cutoff_at=observation_cutoff_at,
                    conn=conn,
                )
        except Exception as exc:  # a source failure must not turn into a clean pass
            unlock = {
                "status": "unavailable",
                "completeness_status": "unverified",
                "reason": f"unlock_reader_failed:{type(exc).__name__}",
            }
        metrics["unlock_supply_status"] = unlock.get("status")
        metrics["unlock_supply_reason"] = unlock.get("reason")
        metrics["unlock_as_of_date"] = unlock.get("as_of_date")
        metrics["unlock_received_at"] = unlock.get("received_at")
        if (unlock.get("status") == "available"
                and unlock.get("completeness_status") == "verified_upcoming"):
            next_ratio = unlock.get("next_unlock_ratio")
            max_ratio = unlock.get("window_max_unlock_ratio")
            metrics["next_unlock_date"] = unlock.get("next_unlock_date")
            metrics["next_unlock_ratio"] = (
                round(float(next_ratio), 2) if next_ratio is not None else None
            )
            metrics["window_max_unlock_date"] = unlock.get("window_max_unlock_date")
            metrics["window_max_unlock_ratio"] = (
                round(float(max_ratio), 2) if max_ratio is not None else None
            )
            metrics["unlock_window_scope"] = unlock.get("window_scope")
            if max_ratio is not None and float(max_ratio) >= 10.0:
                flags.append("large_unlock")
                warning_reasons.append(
                    "来源全量未来排期存在大额解禁"
                    f"（{unlock.get('window_max_unlock_date') or '日期未知'} "
                    f"占比 {float(max_ratio):.1f}%）"
                )
        elif (unlock.get("status") == "available"
              and unlock.get("completeness_status") == "verified_empty"):
            metrics["unlock_window_scope"] = unlock.get("window_scope")
        else:
            # Record unverified optional unlock schedule in metrics without flooding warning_reasons
            # so healthy stocks are not universally degraded to warning (clean=0/36).
            metrics["unlock_supply_note"] = (
                f"解禁供给未核验（{unlock.get('reason') or unlock.get('completeness_status') or '未核验'}）"
            )
    finally:
        conn.close()

    blocked = len(blocked_reasons) > 0
    core_keys = ["price_evidence_status", "liquidity_evidence_status", "financial_evidence_status"]
    if is_historical_pit:
        core_keys.append("identity_evidence_status")
    missing_core_evidence = [k for k in core_keys if metrics.get(k) != "available"]
    evidence_complete = len(missing_core_evidence) == 0
    admissible = (not blocked) and evidence_complete
    if blocked:
        severity = "blocked"
    elif not evidence_complete:
        severity = "unknown"
    elif warning_reasons:
        severity = "warning"
    else:
        severity = "clean"
    return {
        "code": norm,
        "name": name,
        "blocked": blocked,
        "admissible": admissible,
        "evidence_complete": evidence_complete,
        "missing_core_evidence": missing_core_evidence,
        "severity": severity,
        "flags": list(dict.fromkeys(flags)),
        "blocked_reasons": blocked_reasons,
        "warning_reasons": warning_reasons,
        "reasons": blocked_reasons + warning_reasons,
        "metrics": metrics,
    }


def evaluate_batch_mines(
    codes: list[str],
    db_path: str | Path | None = None,
    *,
    as_of_date: str | None = None,
    observation_cutoff_at: str | None = None,
) -> dict[str, Any]:
    bl_map = get_blacklist_map(db_path)
    items = [
        evaluate_stock_mines(
            c, db_path=db_path, blacklist_map=bl_map,
            as_of_date=as_of_date, observation_cutoff_at=observation_cutoff_at,
        )
        for c in codes
    ]
    blocked_count = sum(1 for it in items if it["blocked"])
    warning_count = sum(1 for it in items if it["severity"] == "warning")
    unknown_count = sum(1 for it in items if it["severity"] == "unknown")
    clean_count = sum(1 for it in items if it["severity"] == "clean")
    return {
        "count": len(items),
        "blocked_count": blocked_count,
        "warning_count": warning_count,
        "unknown_count": unknown_count,
        "clean_count": clean_count,
        "rules": HARD_MINE_RULES_SUMMARY,
        "items": items,
    }
