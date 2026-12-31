"""External market wind-vane (Nasdaq, FTSE A50 futures, USD/CNH) & extreme shock warning."""
from __future__ import annotations

import os
import sqlite3
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _now_shanghai() -> datetime:
    return datetime.now(_SHANGHAI_TZ)


def _save_windvane_snapshot(payload: dict[str, Any]) -> None:
    """Persist daily external wind-vane snapshot to SQLite for future pattern analysis."""
    from data_store.connection import db_path

    target = db_path()
    if not target.exists():
        return
    try:
        items = payload.get("items") or {}
        trade_date = str(payload.get("updated_at") or "")[:10] or _now_shanghai().strftime("%Y-%m-%d")
        with sqlite3.connect(str(target), timeout=15.0) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS external_windvane_history (
                    trade_date TEXT PRIMARY KEY,
                    signal TEXT NOT NULL,
                    level TEXT NOT NULL,
                    extreme_warning INTEGER NOT NULL DEFAULT 0,
                    warning_text TEXT,
                    a50_pct REAL,
                    nasdaq_pct REAL,
                    usdcnh_price REAL,
                    usdcnh_pct REAL,
                    summary TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )
            pre_open_cutoff = f"{trade_date} 09:20:00"
            new_upd = str(payload.get("updated_at") or _now_shanghai().strftime("%Y-%m-%d %H:%M:%S"))[:19].replace("T", " ")
            existing_row = conn.execute(
                "SELECT updated_at FROM external_windvane_history WHERE trade_date = ?",
                (trade_date,),
            ).fetchone()
            existing_upd = str(existing_row[0] or "")[:19].replace("T", " ") if existing_row else ""
            # Preserve pre-open (<= 09:20) evidence row: intraday refreshes must not overwrite it (#8).
            if existing_upd and existing_upd <= pre_open_cutoff and new_upd > pre_open_cutoff:
                return
            conn.execute(
                """
                INSERT INTO external_windvane_history
                (trade_date, signal, level, extreme_warning, warning_text,
                 a50_pct, nasdaq_pct, usdcnh_price, usdcnh_pct, summary, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(trade_date) DO UPDATE SET
                    signal=excluded.signal,
                    level=excluded.level,
                    extreme_warning=excluded.extreme_warning,
                    warning_text=excluded.warning_text,
                    a50_pct=excluded.a50_pct,
                    nasdaq_pct=excluded.nasdaq_pct,
                    usdcnh_price=excluded.usdcnh_price,
                    usdcnh_pct=excluded.usdcnh_pct,
                    summary=excluded.summary,
                    updated_at=excluded.updated_at
                """,
                (
                    trade_date,
                    payload.get("signal", ""),
                    payload.get("level", "neutral"),
                    1 if payload.get("extreme_warning") else 0,
                    payload.get("warning_text", ""),
                    items.get("a50", {}).get("pct"),
                    items.get("nasdaq", {}).get("pct"),
                    items.get("usdcnh", {}).get("price"),
                    items.get("usdcnh", {}).get("pct"),
                    payload.get("summary", ""),
                    payload.get("updated_at", ""),
                ),
            )
            conn.commit()
    except Exception:
        pass


def fetch_external_windvane() -> dict[str, Any]:
    """Fetch live Nasdaq, S&P 500, FTSE China A50 futures, and USD/CNH from Sina."""
    url = "https://hq.sinajs.cn/list=gb_ixic,hf_CHA50CFD,fx_susdcnh"
    req = urllib.request.Request(
        url,
        headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
    )
    items: dict[str, dict[str, Any]] = {}
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            text = resp.read().decode("gbk", errors="ignore")
        for line in text.splitlines():
            if '="' not in line:
                continue
            body = line.split('="', 1)[1].rsplit('"', 1)[0]
            parts = body.split(",")
            if "gb_ixic" in line and len(parts) >= 3:
                try:
                    items["nasdaq"] = {
                        "name": "纳斯达克",
                        "price": round(float(parts[1]), 2),
                        "pct": round(float(parts[2]), 2),
                    }
                except ValueError:
                    pass
            elif "hf_CHA50CFD" in line and len(parts) >= 8:
                try:
                    price = float(parts[0])
                    prev = float(parts[7])
                    pct = ((price - prev) / prev * 100.0) if prev > 0 else 0.0
                    items["a50"] = {
                        "name": "富时A50期指",
                        "price": round(price, 2),
                        "pct": round(pct, 2),
                    }
                except ValueError:
                    pass
            elif "fx_susdcnh" in line and len(parts) >= 11:
                try:
                    items["usdcnh"] = {
                        "name": "离岸人民币",
                        "price": round(float(parts[1]), 4),
                        "pct": round(float(parts[10]), 2),
                    }
                except ValueError:
                    pass
    except Exception:
        pass

    if not items:
        return {
            "success": False,
            "signal": "外围待获取",
            "level": "neutral",
            "extreme_warning": False,
            "warning_text": "",
            "summary": "暂未获取到外围行情数据。",
            "items": {},
            "updated_at": _now_shanghai().strftime("%Y-%m-%d %H:%M:%S"),
        }

    nasdaq_pct = items.get("nasdaq", {}).get("pct")
    a50_pct = items.get("a50", {}).get("pct")
    cnh_pct = items.get("usdcnh", {}).get("pct")

    extreme_reasons = []
    if nasdaq_pct is not None and nasdaq_pct <= -2.0:
        extreme_reasons.append(f"纳斯达克大跌 {nasdaq_pct:+.2f}%")
    if a50_pct is not None and a50_pct <= -2.0:
        extreme_reasons.append(f"富时A50大跌 {a50_pct:+.2f}%")
    if cnh_pct is not None and cnh_pct >= 0.60:
        extreme_reasons.append(f"离岸人民币急贬 {cnh_pct:+.2f}%")

    extreme_warning = len(extreme_reasons) > 0

    # Overall wind-vane score
    score = 0
    if nasdaq_pct is not None:
        score += 1 if nasdaq_pct >= 0.8 else (-1 if nasdaq_pct <= -0.8 else 0)
    if a50_pct is not None:
        score += 2 if a50_pct >= 0.5 else (-2 if a50_pct <= -0.5 else 0)
    if cnh_pct is not None:
        # USD/CNH down = RMB up = positive for A-shares
        score += 1 if cnh_pct <= -0.25 else (-1 if cnh_pct >= 0.25 else 0)

    if extreme_warning or score <= -2:
        signal = "外围逆风"
        level = "warn"
    elif score >= 2:
        signal = "外围顺风"
        level = "ok"
    else:
        signal = "外围中性"
        level = "neutral"

    warning_text = (
        f"隔夜外围剧烈波动（{'、'.join(extreme_reasons)}），防次日低开与冲高回落，严控追高仓位。"
        if extreme_warning
        else ""
    )

    parts_desc = []
    if "a50" in items:
        parts_desc.append(f"A50 {items['a50']['pct']:+.2f}%")
    if "nasdaq" in items:
        parts_desc.append(f"纳指 {items['nasdaq']['pct']:+.2f}%")
    if "usdcnh" in items:
        cnh_dir = "升值" if items["usdcnh"]["pct"] < 0 else ("贬值" if items["usdcnh"]["pct"] > 0 else "持平")
        parts_desc.append(f"离岸人民币 {items['usdcnh']['price']:.4f}({cnh_dir}{abs(items['usdcnh']['pct']):.2f}%)")

    summary = " · ".join(parts_desc) + (f" ｜ ⚠️ {warning_text}" if warning_text else "")

    result = {
        "success": True,
        "signal": signal,
        "level": level,
        "extreme_warning": extreme_warning,
        "warning_text": warning_text,
        "summary": summary,
        "items": items,
        "updated_at": _now_shanghai().strftime("%Y-%m-%d %H:%M:%S"),
    }
    _save_windvane_snapshot(result)
    return result
