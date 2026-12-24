"""A-share total market turnover regime gate (default 1.5 trillion RMB)."""
from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


DEFAULT_THRESHOLD_TRILLION = 1.50


def _config_path() -> Path:
    candidates = [
        os.environ.get("LUMO_TURNOVER_GATE_CONFIG", ""),
        "/data/user/data/market_turnover_gate.json",
    ]
    for raw in candidates:
        if raw and Path(raw).parent.exists():
            return Path(raw)
    local = Path(__file__).resolve().parent.parent / "data" / "market_turnover_gate.json"
    local.parent.mkdir(parents=True, exist_ok=True)
    return local


def _db_path() -> Path:
    candidates = [
        os.environ.get("LUMO_DB_PATH", ""),
        "/data/user/data/lumo_data.sqlite",
        str(Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"),
    ]
    for raw in candidates:
        if raw and Path(raw).exists():
            return Path(raw)
    return Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"


def load_gate_config() -> dict[str, Any]:
    path = _config_path()
    default = {
        "enabled": True,
        "threshold_trillion": DEFAULT_THRESHOLD_TRILLION,
        "updated_at": None,
    }
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        threshold = float(data.get("threshold_trillion", DEFAULT_THRESHOLD_TRILLION))
        threshold = round(max(0.3, min(10.0, threshold)), 2)
        return {
            "enabled": bool(data.get("enabled", True)),
            "threshold_trillion": threshold,
            "updated_at": data.get("updated_at"),
        }
    except Exception:
        return default


def save_gate_config(*, threshold_trillion: float | None = None, enabled: bool | None = None) -> dict[str, Any]:
    cfg = load_gate_config()
    if threshold_trillion is not None:
        val = round(max(0.3, min(10.0, float(threshold_trillion))), 2)
        cfg["threshold_trillion"] = val
    if enabled is not None:
        cfg["enabled"] = bool(enabled)
    cfg["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def _fetch_sina_index_turnover() -> tuple[float | None, str | None, str]:
    """Fetch official SH + SZ + BJ index total turnover in trillion RMB via Sina quote API."""
    import urllib.request

    url = "https://hq.sinajs.cn/list=s_sh000001,s_sz399001,s_bj899050"
    req = urllib.request.Request(
        url,
        headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            text = resp.read().decode("gbk", errors="ignore")
        total_wan = 0.0
        matched = 0
        for line in text.splitlines():
            if '="' not in line:
                continue
            is_bj = "s_bj" in line
            body = line.split('="', 1)[1].rsplit('"', 1)[0]
            parts = body.split(",")
            # Format: name, price, change, pct, volume(手), amount(万元 for sh/sz; 元 for bj)
            if len(parts) >= 6:
                try:
                    amt = float(parts[5])
                    if amt > 0:
                        amt_wan = (amt / 1e4) if is_bj else amt
                        total_wan += amt_wan
                        matched += 1
                except ValueError:
                    pass
        if matched >= 2 and total_wan > 0:
            # 1 万亿元 = 1e8 万元
            return round(total_wan / 1e8, 3), datetime.now().strftime("%Y-%m-%d"), "sina_index_realtime"
    except Exception:
        pass
    return None, None, "unavailable"


def _fetch_tencent_index_turnover() -> tuple[float | None, str | None, str]:
    """Fallback: fetch official SH + SZ + BJ index total turnover via Tencent quote API."""
    import urllib.request

    url = "https://qt.gtimg.cn/q=sh000001,sz399001,bj899050"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            text = resp.read().decode("gbk", errors="ignore")
        total_wan = 0.0
        matched = 0
        for line in text.splitlines():
            parts = line.split("~")
            if len(parts) > 37:
                try:
                    amt_wan = float(parts[37])
                    if amt_wan > 0:
                        total_wan += amt_wan
                        matched += 1
                except ValueError:
                    pass
        if matched >= 2 and total_wan > 0:
            return round(total_wan / 1e8, 3), datetime.now().strftime("%Y-%m-%d"), "tencent_index_realtime"
    except Exception:
        pass
    return None, None, "unavailable"


def _read_local_sqlite_turnover() -> tuple[float | None, str | None, str]:
    """Fallback: sum latest trade_date amount from local SQLite market_daily."""
    db = _db_path()
    if not db.exists():
        return None, None, "sqlite_missing"
    try:
        with sqlite3.connect(str(db), timeout=15.0) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            row = conn.execute(
                """
                SELECT trade_date, COUNT(*), SUM(amount)
                FROM market_daily
                WHERE trade_date = (SELECT MAX(trade_date) FROM market_daily)
                """
            ).fetchone()
        if not row or not row[0] or not row[2]:
            return None, None, "sqlite_empty"
        td = str(row[0]).strip()
        if len(td) == 8 and td.isdigit():
            td = f"{td[:4]}-{td[4:6]}-{td[6:8]}"
        raw_sum = float(row[2])
        # Tushare market_daily.amount is in 千元 (1 trillion = 1e9 千元); if in 元, 1 trillion = 1e12 元.
        trillion = (raw_sum / 1e12) if raw_sum > 1e11 else (raw_sum / 1e9)
        return round(trillion, 3), td, f"local_market_daily({int(row[1])}只)"
    except Exception:
        return None, None, "sqlite_error"


def evaluate_market_turnover_gate(*, allow_online: bool = True) -> dict[str, Any]:
    """Return current A-share total turnover regime and buy-recommendation gate status."""
    cfg = load_gate_config()
    threshold = float(cfg["threshold_trillion"])
    enabled = bool(cfg["enabled"])

    turnover_trillion = None
    trade_date = None
    source = "unavailable"

    if allow_online:
        turnover_trillion, trade_date, source = _fetch_sina_index_turnover()
        if turnover_trillion is None:
            turnover_trillion, trade_date, source = _fetch_tencent_index_turnover()
    if turnover_trillion is None:
        turnover_trillion, trade_date, source = _read_local_sqlite_turnover()

    if not enabled:
        return {
            "success": True,
            "enabled": False,
            "threshold_trillion": threshold,
            "turnover_trillion": turnover_trillion,
            "trade_date": trade_date,
            "source": source,
            "regime": "闸门已关闭",
            "is_depressed": False,
            "allow_buy_recommendation": True,
            "summary": "成交额闸门已手动关闭，按正常研判逻辑放行推荐。",
            "updated_at": cfg.get("updated_at"),
        }

    if turnover_trillion is None:
        return {
            "success": True,
            "enabled": True,
            "threshold_trillion": threshold,
            "turnover_trillion": None,
            "trade_date": trade_date,
            "source": source,
            "regime": "成交额待获取",
            "is_depressed": False,
            "allow_buy_recommendation": True,
            "summary": f"暂未获取到全市场成交额，当前按常规逻辑运行（设定门槛 {threshold:.2f} 万亿）。",
            "updated_at": cfg.get("updated_at"),
        }

    is_depressed = turnover_trillion < threshold
    if is_depressed:
        regime = "市场低迷期"
        summary = (
            f"全市场成交额 {turnover_trillion:.2f} 万亿 < {threshold:.2f} 万亿，"
            f"强制判定为「市场低迷期」，已暂停正式买入推荐（仅保留观察与先标注后补线）。"
        )
    else:
        regime = "市场活跃期"
        summary = (
            f"全市场成交额 {turnover_trillion:.2f} 万亿 ≥ {threshold:.2f} 万亿，"
            f"市场活跃度达标，符合研判逻辑的标的允许进入正式推荐。"
        )

    return {
        "success": True,
        "enabled": True,
        "threshold_trillion": threshold,
        "turnover_trillion": turnover_trillion,
        "trade_date": trade_date,
        "source": source,
        "regime": regime,
        "is_depressed": is_depressed,
        "allow_buy_recommendation": not is_depressed,
        "summary": summary,
        "updated_at": cfg.get("updated_at"),
    }
