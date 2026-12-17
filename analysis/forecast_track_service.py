"""Comprehensive-review frozen 3-day forecast ('先标注后补线') and multi-day trajectory service."""
from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


def _resolve_db_path() -> Path:
    candidates = [
        os.environ.get("LUMO_DB_PATH", ""),
        "/data/user/data/lumo_data.sqlite",
        str(Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"),
    ]
    for raw in candidates:
        if raw and Path(raw).exists():
            return Path(raw)
    fallback = Path("/data/user/data/lumo_data.sqlite")
    if fallback.parent.exists():
        return fallback
    local = Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"
    local.parent.mkdir(parents=True, exist_ok=True)
    return local


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_resolve_db_path()), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS stock_forecast_tracks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            anchor_date TEXT NOT NULL,
            created_at TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT 'composite_review',
            direction TEXT NOT NULL,
            anchor_close REAL NOT NULL,
            target_1d REAL NOT NULL,
            target_2d REAL NOT NULL,
            target_3d REAL NOT NULL,
            support_price REAL,
            resistance_price REAL,
            summary TEXT,
            UNIQUE(code, anchor_date)
        )
        """
    )
    conn.commit()
    return conn


def _normalize_date(raw: Any) -> str:
    s = str(raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s[:10]


def _load_daily_bars(conn: sqlite3.Connection, code: str, limit: int = 120) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT trade_date, open, high, low, close, vol
        FROM market_daily
        WHERE ts_code = ? OR ts_code LIKE ?
        ORDER BY trade_date DESC
        LIMIT ?
        """,
        (code, f"{code}.%", int(limit)),
    ).fetchall()
    bars = [
        {
            "date": _normalize_date(r["trade_date"]),
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "volume": float(r["vol"] or 0.0),
        }
        for r in reversed(rows)
        if r["close"] is not None and float(r["close"]) > 0
    ]
    return bars


def compute_composite_3d_forecast(bars_upto_anchor: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute a deterministic, leak-free 3-day composite review path using only bars <= anchor_date."""
    if not bars_upto_anchor:
        raise ValueError("no_bars_available")
    last = bars_upto_anchor[-1]
    close = float(last["close"])
    anchor_date = str(last["date"])[:10]

    closes = [b["close"] for b in bars_upto_anchor]
    highs = [b["high"] for b in bars_upto_anchor]
    lows = [b["low"] for b in bars_upto_anchor]
    vols = [b["volume"] for b in bars_upto_anchor]

    n = len(closes)
    ma5 = sum(closes[-5:]) / min(5, n)
    ma20 = sum(closes[-20:]) / min(20, n)
    ret5 = (close / closes[-min(6, n)] - 1.0) if n >= 2 else 0.0
    ret20 = (close / closes[-min(21, n)] - 1.0) if n >= 2 else 0.0

    # Average true range (14d) as percentage for realistic step scaling
    trs = []
    for i in range(max(1, n - 14), n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr / max(closes[i - 1], 1e-6))
    atr_pct = (sum(trs) / len(trs)) if trs else 0.02
    atr_pct = max(0.008, min(0.045, atr_pct))

    vol5 = sum(vols[-5:]) / max(1, min(5, n))
    vol20 = sum(vols[-20:]) / max(1, min(20, n))
    vol_ratio = (vol5 / vol20) if vol20 > 0 else 1.0

    support_20 = min(lows[-min(20, n):])
    resistance_20 = max(highs[-min(20, n):])
    support_price = round(max(support_20, close * (1.0 - 2.2 * atr_pct)), 2)
    resistance_price = round(min(resistance_20, close * (1.0 + 2.5 * atr_pct)), 2)
    if resistance_price <= close:
        resistance_price = round(close * (1.0 + 1.5 * atr_pct), 2)
    if support_price >= close:
        support_price = round(close * (1.0 - 1.5 * atr_pct), 2)

    # Composite directional score in [-1.0, +1.0]
    score = 0.0
    score += 0.35 if close >= ma5 else -0.35
    score += 0.30 if ma5 >= ma20 else -0.30
    score += max(-0.25, min(0.25, ret5 * 3.0))
    if vol_ratio >= 1.15 and ret5 > 0:
        score += 0.15
    elif vol_ratio >= 1.15 and ret5 < -0.02:
        score -= 0.15

    # Dampen extreme short-term overextension (mean-reversion guard)
    if ret5 > 0.12:
        score -= 0.25
    elif ret5 < -0.10:
        score += 0.15

    score = max(-1.0, min(1.0, score))

    if score >= 0.22:
        direction = "偏强"
    elif score <= -0.22:
        direction = "偏弱"
    else:
        direction = "震荡"

    # Daily expected drift bounded by 0.45 * ATR (max +/-2.0% per day)
    daily_drift = max(-0.02, min(0.02, score * atr_pct * 0.45))
    t1 = round(close * (1.0 + daily_drift), 2)
    t2 = round(close * (1.0 + daily_drift * 1.85), 2)
    t3 = round(close * (1.0 + daily_drift * 2.55), 2)

    # Keep targets within reasonable support/resistance envelope
    t1 = max(round(support_price * 0.96, 2), min(round(resistance_price * 1.04, 2), t1))
    t2 = max(round(support_price * 0.94, 2), min(round(resistance_price * 1.06, 2), t2))
    t3 = max(round(support_price * 0.92, 2), min(round(resistance_price * 1.08, 2), t3))

    trend_desc = "站稳5日线" if close >= ma5 else "承压5日线"
    ma_desc = "均线多头" if ma5 >= ma20 else "均线偏弱"
    vol_desc = f"量比{vol_ratio:.2f}"
    summary = (
        f"综合研判（{direction}）：{trend_desc}、{ma_desc}、{vol_desc}，"
        f"参考支撑 {support_price:.2f} / 压力 {resistance_price:.2f}。"
    )

    return {
        "anchor_date": anchor_date,
        "direction": direction,
        "anchor_close": round(close, 2),
        "target_1d": t1,
        "target_2d": t2,
        "target_3d": t3,
        "support_price": support_price,
        "resistance_price": resistance_price,
        "summary": summary,
    }


def ensure_frozen_forecast(
    conn: sqlite3.Connection,
    code: str,
    bars: list[dict[str, Any]],
    anchor_date: str,
) -> dict[str, Any] | None:
    """Return existing frozen forecast for (code, anchor_date), or freeze one now (never overwrites)."""
    row = conn.execute(
        "SELECT * FROM stock_forecast_tracks WHERE code = ? AND anchor_date = ?",
        (code, anchor_date),
    ).fetchone()
    if row is not None:
        return dict(row)

    upto = [b for b in bars if b["date"] <= anchor_date]
    if not upto:
        return None
    actual_anchor = upto[-1]["date"]
    row2 = conn.execute(
        "SELECT * FROM stock_forecast_tracks WHERE code = ? AND anchor_date = ?",
        (code, actual_anchor),
    ).fetchone()
    if row2 is not None:
        return dict(row2)

    fc = compute_composite_3d_forecast(upto)
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn.execute(
        """
        INSERT OR IGNORE INTO stock_forecast_tracks
        (code, anchor_date, created_at, source, direction, anchor_close,
         target_1d, target_2d, target_3d, support_price, resistance_price, summary)
        VALUES (?, ?, ?, 'composite_review', ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            code,
            fc["anchor_date"],
            now_iso,
            fc["direction"],
            fc["anchor_close"],
            fc["target_1d"],
            fc["target_2d"],
            fc["target_3d"],
            fc["support_price"],
            fc["resistance_price"],
            fc["summary"],
        ),
    )
    conn.commit()
    saved = conn.execute(
        "SELECT * FROM stock_forecast_tracks WHERE code = ? AND anchor_date = ?",
        (code, fc["anchor_date"]),
    ).fetchone()
    return dict(saved) if saved else None


def get_stock_forecast_track(
    code: str,
    anchor_date: str | None = None,
    days: int = 15,
) -> dict[str, Any]:
    """Return both '先标注后补线' 3-day view and multi-day continuous prediction trajectory."""
    clean_code = str(code or "").strip()
    if not clean_code:
        return {"success": False, "error": "缺少股票代码"}

    days = max(5, min(60, int(days or 15)))
    conn = _connect()
    try:
        bars = _load_daily_bars(conn, clean_code, limit=max(120, days + 40))
        if not bars:
            return {"success": False, "error": f"本地行情库暂无 {clean_code} 的日线数据"}

        effective_anchor = str(anchor_date or "").strip()[:10]
        if not effective_anchor:
            effective_anchor = bars[-1]["date"]

        frozen = ensure_frozen_forecast(conn, clean_code, bars, effective_anchor)
        if frozen is None:
            return {"success": False, "error": "无法生成综合研判冻结标注"}

        real_anchor = frozen["anchor_date"]
        # Split bars around real_anchor
        before_bars = [b for b in bars if b["date"] <= real_anchor][-3:]
        after_bars = [b for b in bars if b["date"] > real_anchor][:3]

        targets = [
            {"step": 1, "label": "第1日", "target": frozen["target_1d"]},
            {"step": 2, "label": "第2日", "target": frozen["target_2d"]},
            {"step": 3, "label": "第3日", "target": frozen["target_3d"]},
        ]
        filled_days = 0
        hit_days = 0
        anchor_close = float(frozen["anchor_close"])
        pred_dir_sign = 1 if frozen["direction"] == "偏强" else (-1 if frozen["direction"] == "偏弱" else 0)

        for idx, t in enumerate(targets):
            if idx < len(after_bars):
                ab = after_bars[idx]
                actual_close = float(ab["close"])
                t["actual_date"] = ab["date"]
                t["actual_close"] = round(actual_close, 2)
                t["actual_open"] = round(float(ab["open"]), 2)
                t["actual_high"] = round(float(ab["high"]), 2)
                t["actual_low"] = round(float(ab["low"]), 2)
                err_pct = (actual_close - t["target"]) / max(anchor_close, 1e-6) * 100.0
                t["error_pct"] = round(err_pct, 2)
                actual_ret = actual_close - anchor_close
                if pred_dir_sign == 0:
                    hit = abs(actual_ret / max(anchor_close, 1e-6)) <= 0.025
                else:
                    hit = (actual_ret * pred_dir_sign) > 0
                t["hit"] = bool(hit)
                filled_days += 1
                if hit:
                    hit_days += 1
            else:
                t["actual_date"] = None
                t["actual_close"] = None
                t["error_pct"] = None
                t["hit"] = None

        # Multi-day continuous trajectory: load all frozen tracks for this stock
        # Also ensure recent anchor dates have tracks if user wants a multi-day view
        recent_bars = bars[-days:]
        date_to_idx = {b["date"]: i for i, b in enumerate(bars)}

        track_rows = conn.execute(
            """
            SELECT * FROM stock_forecast_tracks
            WHERE code = ?
            ORDER BY anchor_date ASC
            """,
            (clean_code,),
        ).fetchall()

        min_date = recent_bars[0]["date"]
        predictions = []
        eval_count = 0
        eval_hits = 0
        abs_errors = []

        for r in track_rows:
            rd = dict(r)
            ad = rd["anchor_date"]
            if ad < min_date:
                continue
            idx = date_to_idx.get(ad)
            actual_next = bars[idx + 1] if (idx is not None and idx + 1 < len(bars)) else None
            hit = None
            err_pct = None
            if actual_next is not None:
                ac = float(actual_next["close"])
                base = float(rd["anchor_close"])
                err_pct = round((ac - float(rd["target_1d"])) / max(base, 1e-6) * 100.0, 2)
                sign = 1 if rd["direction"] == "偏强" else (-1 if rd["direction"] == "偏弱" else 0)
                ret = ac - base
                hit = (abs(ret / max(base, 1e-6)) <= 0.02) if sign == 0 else ((ret * sign) > 0)
                eval_count += 1
                if hit:
                    eval_hits += 1
                abs_errors.append(abs(err_pct))

            predictions.append(
                {
                    "anchor_date": ad,
                    "created_at": rd["created_at"],
                    "direction": rd["direction"],
                    "anchor_close": rd["anchor_close"],
                    "target_1d": rd["target_1d"],
                    "target_3d": rd["target_3d"],
                    "actual_next_date": actual_next["date"] if actual_next else None,
                    "actual_next_close": round(float(actual_next["close"]), 2) if actual_next else None,
                    "hit": hit,
                    "error_pct": err_pct,
                }
            )

        from analysis.mine_sweeper import resolve_stock_names
        name_map = resolve_stock_names([clean_code])
        stock_name = name_map.get(clean_code, clean_code)

        return {
            "success": True,
            "code": clean_code,
            "name": stock_name,
            "three_day": {
                "anchor_date": real_anchor,
                "created_at": frozen["created_at"],
                "direction": frozen["direction"],
                "anchor_close": frozen["anchor_close"],
                "support_price": frozen["support_price"],
                "resistance_price": frozen["resistance_price"],
                "summary": frozen["summary"],
                "before_bars": before_bars,
                "targets": targets,
                "filled_days": filled_days,
                "hit_days": hit_days,
            },
            "history_track": {
                "days": len(recent_bars),
                "bars": recent_bars,
                "predictions": predictions,
                "stats": {
                    "total_predictions": len(predictions),
                    "evaluated_count": eval_count,
                    "hit_count": eval_hits,
                    "hit_rate_pct": round(eval_hits / eval_count * 100.0, 1) if eval_count > 0 else None,
                    "avg_abs_error_pct": round(sum(abs_errors) / len(abs_errors), 2) if abs_errors else None,
                },
            },
        }
    finally:
        conn.close()
