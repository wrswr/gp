"""Comprehensive-review frozen 3-day forecast ('先标注后补线') and multi-day trajectory service."""
from __future__ import annotations

import os
import re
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
    conn = sqlite3.connect(str(_resolve_db_path()), timeout=15.0)
    conn.execute("PRAGMA busy_timeout=15000")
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
        WHERE ts_code IN (?, ?, ?, ?)
        ORDER BY trade_date DESC
        LIMIT ?
        """,
        (code, f"{code}.SH", f"{code}.SZ", f"{code}.BJ", int(limit)),
    ).fetchall()
    bars = []
    seen_dates: set[str] = set()
    for r in reversed(rows):
        if r["close"] is not None and float(r["close"]) > 0:
            d = _normalize_date(r["trade_date"])
            if d in seen_dates:
                continue
            seen_dates.add(d)
            bars.append(
                {
                    "date": d,
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "volume": float(r["vol"] or 0.0),
                }
            )
    return bars


def _daily_price_limit_pct(code: str = "") -> float:
    """Physical A-share daily price limit by board (no artificial 2% cap)."""
    c = re.sub(r"\D", "", str(code or ""))
    if c.startswith(("30", "688")):
        return 0.20
    if c.startswith(("8", "4", "92")):
        return 0.30
    return 0.10


def _load_research_context(
    conn: sqlite3.Connection,
    code: str,
    anchor_date: str,
) -> dict[str, Any]:
    """Load real overnight catalyst, external windvane, and 1.5T turnover gate context from local DB."""
    ctx: dict[str, Any] = {
        "catalyst_boost": 0.0,
        "catalyst_label": "无",
        "external_boost": 0.0,
        "external_label": "中性",
        "market_depressed": False,
        "market_label": "正常",
    }
    clean = re.sub(r"\D", "", str(code or "")).zfill(6)
    # 1. Overnight catalyst (Jin10 + DeepSeek mapped watchlist catalysts; require fresh trade_date)
    try:
        row = conn.execute(
            "SELECT trade_date, payload_json FROM overnight_catalyst_cache ORDER BY trade_date DESC LIMIT 1"
        ).fetchone()
        if row and row["payload_json"] and str(row["trade_date"] or "")[:10] >= str(anchor_date or "")[:10]:
            import json as _json
            payload = _json.loads(row["payload_json"])
            items = payload.get("catalysts") or payload.get("items") or []
            for it in items:
                it_code = re.sub(r"\D", "", str(it.get("code") or "")).zfill(6)
                if it_code == clean:
                    impact = str(it.get("impact") or it.get("direction") or "").strip()
                    strength = str(it.get("strength") or it.get("level") or "").strip()
                    is_strong = any(k in strength for k in ("强", "重", "高", "high", "strong"))
                    if "利好" in impact or "正" in impact:
                        ctx["catalyst_boost"] = 0.025 if is_strong else 0.015
                        ctx["catalyst_label"] = "强利好" if is_strong else "利好"
                    elif "利空" in impact or "负" in impact:
                        ctx["catalyst_boost"] = -0.025 if is_strong else -0.015
                        ctx["catalyst_label"] = "强利空" if is_strong else "利空"
                    break
    except Exception:
        pass

    # 2. External windvane (A50 / Nasdaq; require fresh trade_date)
    try:
        wrow = conn.execute(
            "SELECT trade_date, a50_pct, nasdaq_pct, extreme_warning, signal FROM external_windvane_history ORDER BY trade_date DESC LIMIT 1"
        ).fetchone()
        if wrow and str(wrow["trade_date"] or "")[:10] >= str(anchor_date or "")[:10]:
            a50 = float(wrow["a50_pct"] or 0.0)
            ext_warn = bool(wrow["extreme_warning"])
            if ext_warn and a50 < 0:
                ctx["external_boost"] = -0.01
                ctx["external_label"] = f"外围预警({a50:+.1f}%)"
            elif a50 >= 1.0:
                ctx["external_boost"] = 0.005
                ctx["external_label"] = f"偏暖({a50:+.1f}%)"
            elif a50 <= -1.0:
                ctx["external_boost"] = -0.005
                ctx["external_label"] = f"偏冷({a50:+.1f}%)"
    except Exception:
        pass

    # 3. 1.5T Market turnover gate (offline DB evaluation, zero network delay)
    try:
        from analysis.market_turnover_gate import evaluate_market_turnover_gate
        gate = evaluate_market_turnover_gate(allow_online=False)
        if gate.get("enabled") and gate.get("is_depressed"):
            ctx["market_depressed"] = True
            ctx["market_label"] = "低迷"
        elif gate.get("turnover_trillion") is not None:
            ctx["market_label"] = f"{float(gate['turnover_trillion']):.2f}万亿"
    except Exception:
        pass

    return ctx


def compute_composite_3d_forecast(
    bars_upto_anchor: list[dict[str, Any]],
    code: str = "",
    research_ctx: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compute a deterministic, leak-free 3-day forecast integrating all 5 research pillars (no artificial 2% cap)."""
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
    ret5_steps = max(1, min(5, n - 1))
    ret5 = (close / closes[-min(6, n)] - 1.0) if n >= 2 else 0.0
    ret20 = (close / closes[-min(21, n)] - 1.0) if n >= 2 else 0.0
    ret5_daily = ret5 / ret5_steps

    # Real 14-day Average True Range (ATR%) without artificial upper cap
    trs = []
    for i in range(max(1, n - 14), n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr / max(closes[i - 1], 1e-6))
    atr_pct = max(0.001, (sum(trs) / len(trs)) if trs else 0.02)

    vol5 = sum(vols[-5:]) / max(1, min(5, n))
    vol20 = sum(vols[-20:]) / max(1, min(20, n))
    vol_ratio = (vol5 / vol20) if vol20 > 0 else 1.0

    support_20 = min(lows[-min(20, n):])
    resistance_20 = max(highs[-min(20, n):])
    support_price = round(max(0.01, max(support_20, close * (1.0 - 2.2 * atr_pct))), 2)
    resistance_price = round(min(resistance_20, close * (1.0 + 2.5 * atr_pct)), 2)
    if resistance_price <= close:
        resistance_price = round(close * (1.0 + 1.5 * atr_pct), 2)
    if support_price >= close:
        support_price = round(max(0.01, close * (1.0 - 1.5 * atr_pct)), 2)

    # Pillar 1: Price-Volume Trend Structure (-0.80 ~ +0.80)
    pv_score = 0.0
    pv_score += 0.30 if close >= ma5 else -0.30
    pv_score += 0.25 if ma5 >= ma20 else -0.25
    pv_score += max(-0.25, min(0.25, ret5 * 2.5))

    # Pillar 2: Multi-Factor Technical/Volume Signals (-0.35 ~ +0.35)
    factor_score = 0.0
    if ret20 > 0.05:
        factor_score += 0.15
    elif ret20 < -0.05:
        factor_score -= 0.15
    else:
        factor_score += ret20 * 2.0
    if vol_ratio >= 1.15 and ret5 > 0:
        factor_score += 0.10
    elif vol_ratio >= 1.15 and ret5 < -0.02:
        factor_score -= 0.10
    high5 = max(highs[-min(5, n):])
    low5 = min(lows[-min(5, n):])
    if high5 > low5:
        pos5 = (close - low5) / (high5 - low5)
        if pos5 >= 0.75:
            factor_score += 0.10
        elif pos5 <= 0.25:
            factor_score -= 0.10
    factor_score = round(max(-0.35, min(0.35, factor_score)), 2)

    # Pillar 3: Risk Minefield & Red Flags (-0.45 ~ 0.0)
    risk_score = 0.0
    limit_down_5d = 0
    for i in range(max(1, n - 5), n):
        dret = (closes[i] / max(closes[i - 1], 1e-6)) - 1.0
        if dret <= -0.095:
            limit_down_5d += 1
    if limit_down_5d >= 2:
        risk_score -= 0.25
    elif limit_down_5d == 1:
        risk_score -= 0.10
    if close < 1.05 and ret5 < -0.05:
        risk_score -= 0.15
    peak20 = max(highs[-min(20, n):])
    dd20 = (close / max(peak20, 1e-6)) - 1.0
    if dd20 <= -0.22:
        risk_score -= 0.10
    risk_score = round(max(-0.45, risk_score), 2)

    # Composite directional score in [-1.0, +1.0]
    score = max(-1.0, min(1.0, pv_score + factor_score + risk_score))

    if score >= 0.22:
        direction = "偏强"
    elif score <= -0.22:
        direction = "偏弱"
    else:
        direction = "震荡"

    # Pillar 4 & 5: Overnight catalyst + external windvane + 1.5T market turnover environment
    ctx = research_ctx or {}
    catalyst_boost = float(ctx.get("catalyst_boost") or 0.0)
    external_boost = float(ctx.get("external_boost") or 0.0)
    market_depressed = bool(ctx.get("market_depressed"))

    # Unclamped real trend drift bounded ONLY by physical A-share daily price limit (10%/20%/30%)
    limit_pct = _daily_price_limit_pct(code)
    raw_drift = 0.5 * (score * atr_pct) + 0.5 * ret5_daily
    if market_depressed and raw_drift > 0:
        raw_drift *= 0.75  # Depressed market dampens upside expectation, never dampens downside
    daily_drift = max(-limit_pct, min(limit_pct, raw_drift))

    t1_drift = max(-limit_pct, min(limit_pct, daily_drift + catalyst_boost + external_boost))
    t1 = round(max(0.01, close * (1.0 + t1_drift)), 2)
    t2 = round(max(0.01, t1 * (1.0 + max(-limit_pct, min(limit_pct, daily_drift * 0.85)))), 2)
    t3 = round(max(0.01, t2 * (1.0 + max(-limit_pct, min(limit_pct, daily_drift * 0.70)))), 2)

    trend_desc = "站稳5日线" if close >= ma5 else "承压5日线"
    ma_desc = "均线多头" if ma5 >= ma20 else "均线偏弱"
    vol_desc = f"量比{vol_ratio:.2f}"
    cat_ext_pct = (catalyst_boost + external_boost) * 100.0
    mkt_label = str(ctx.get("market_label") or ("低迷" if market_depressed else "正常"))
    breakdown_text = (
        f"预测拆解：量价 {pv_score:+.2f} ｜ 有效因子 {factor_score:+.2f} ｜ "
        f"风险排雷 {risk_score:+.2f} ｜ 隔夜/外围 {cat_ext_pct:+.1f}% ｜ 大盘 {mkt_label}"
    )
    summary = (
        f"综合研判（{direction}）：{trend_desc}、{ma_desc}、{vol_desc}，"
        f"参考支撑 {support_price:.2f} / 压力 {resistance_price:.2f}。{breakdown_text}"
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


def _now_shanghai() -> datetime:
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Shanghai"))


def _is_before_next_open(anchor_date: str, has_subsequent_bar: bool) -> bool:
    """Allow refreshing the forecast for anchor_date only before the next trading session opens (09:30)."""
    if has_subsequent_bar:
        return False
    now = _now_shanghai()
    today_str = now.strftime("%Y-%m-%d")
    if today_str <= anchor_date:
        return True
    # Next calendar day(s) after anchor_date: allow refresh strictly before 09:30
    return (now.hour, now.minute) < (9, 30)


def ensure_frozen_forecast(
    conn: sqlite3.Connection,
    code: str,
    bars: list[dict[str, Any]],
    anchor_date: str,
) -> dict[str, Any] | None:
    """Return frozen forecast for (code, anchor_date).

    Before the next trading session opens (09:30) and while no subsequent bar exists,
    clicking again refreshes and keeps the latest pre-open forecast.
    Once the next session opens or a subsequent bar exists, the record is permanently locked.
    """
    upto = [b for b in bars if b["date"] <= anchor_date]
    if not upto:
        return None
    actual_anchor = upto[-1]["date"]
    has_subsequent = any(b["date"] > actual_anchor for b in bars)

    existing = conn.execute(
        "SELECT * FROM stock_forecast_tracks WHERE code = ? AND anchor_date = ?",
        (code, actual_anchor),
    ).fetchone()

    if existing is not None and not _is_before_next_open(actual_anchor, has_subsequent):
        return dict(existing)

    research_ctx = _load_research_context(conn, code, actual_anchor)
    fc = compute_composite_3d_forecast(upto, code=code, research_ctx=research_ctx)
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if existing is not None:
        conn.execute(
            """
            UPDATE stock_forecast_tracks
            SET created_at = ?, direction = ?, anchor_close = ?,
                target_1d = ?, target_2d = ?, target_3d = ?,
                support_price = ?, resistance_price = ?, summary = ?
            WHERE code = ? AND anchor_date = ?
            """,
            (
                now_iso,
                fc["direction"],
                fc["anchor_close"],
                fc["target_1d"],
                fc["target_2d"],
                fc["target_3d"],
                fc["support_price"],
                fc["resistance_price"],
                fc["summary"],
                code,
                fc["anchor_date"],
            ),
        )
    else:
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

        if anchor_date and not any(b["date"] == effective_anchor for b in bars):
            return {"success": False, "error": "缺少目标交易日日线"}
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

            actual_3d = bars[idx + 3] if (idx is not None and idx + 3 < len(bars)) else None
            predictions.append(
                {
                    "anchor_date": ad,
                    "created_at": rd["created_at"],
                    "direction": rd["direction"],
                    "anchor_close": rd["anchor_close"],
                    "target_1d": rd["target_1d"],
                    "target_2d": rd["target_2d"],
                    "target_3d": rd["target_3d"],
                    "actual_next_date": actual_next["date"] if actual_next else None,
                    "actual_next_close": round(float(actual_next["close"]), 2) if actual_next else None,
                    "actual_3d_date": actual_3d["date"] if actual_3d else None,
                    "actual_3d_close": round(float(actual_3d["close"]), 2) if actual_3d else None,
                    "hit": hit,
                    "error_pct": err_pct,
                }
            )

        from analysis.mine_sweeper import resolve_stock_names
        name_map = resolve_stock_names([clean_code])
        stock_name = name_map.get(clean_code, clean_code)

        available_anchors = [str(r["anchor_date"]) for r in reversed(track_rows)][:15]

        return {
            "success": True,
            "code": clean_code,
            "name": stock_name,
            "available_anchors": available_anchors,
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


def saved_forecast_track_codes(codes: list[str], anchor_date: str) -> list[str] | None:
    """Read already persisted chart-track forecasts without creating or updating rows.

    ``None`` means the archive could not be verified. This is deliberately
    separate from ``get_stock_forecast_track`` because that endpoint may create
    or refresh a pre-open forecast when a chart is opened.
    """
    if not isinstance(codes, list):
        return None
    normalized_codes = sorted({
        str(code or "").strip().upper().removesuffix(".SH").removesuffix(".SZ").removesuffix(".BJ")
        for code in codes
        if re.fullmatch(r"[0-9]{6}(?:\.(?:SH|SZ|BJ))?", str(code or "").strip().upper())
    })
    anchor = _normalize_date(anchor_date)
    if not normalized_codes or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", anchor):
        return []

    candidates = [
        os.environ.get("LUMO_DB_PATH", ""),
        "/data/user/data/lumo_data.sqlite",
        str(Path(__file__).resolve().parent.parent / "data" / "lumo_data.sqlite"),
    ]
    path = next((Path(raw) for raw in candidates if raw and Path(raw).is_file()), None)
    if path is None:
        return []
    try:
        conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5.0)
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_forecast_tracks'"
            ).fetchone()
            if not exists:
                return []
            placeholders = ",".join("?" for _ in normalized_codes)
            rows = conn.execute(
                f"SELECT DISTINCT code FROM stock_forecast_tracks "
                f"WHERE anchor_date = ? AND code IN ({placeholders})",
                (anchor, *normalized_codes),
            ).fetchall()
            return sorted(str(row[0]) for row in rows if row and row[0] in normalized_codes)
        finally:
            conn.close()
    except (OSError, sqlite3.Error, ValueError):
        return None


def _archive_chart_samples(conn, codes, anchor, target, now):
    """Keep the first verified pre-open chart print separate from formal forecasts."""
    from math import isfinite
    from data_store.official_calendar import latest_completed_session, prospective_target_session
    from zoneinfo import ZoneInfo
    local = now.astimezone(ZoneInfo("Asia/Shanghai"))
    if (not codes or latest_completed_session(local) != anchor
            or prospective_target_session(local, after_date=anchor) != target
            or local.strftime("%Y-%m-%d %H:%M") >= target + " 09:30"):
        return []
    conn.execute("""CREATE TABLE IF NOT EXISTS watchlist_chart_samples_v1 (
        code TEXT NOT NULL, anchor_date TEXT NOT NULL, target_date TEXT NOT NULL,
        generated_at TEXT NOT NULL, archived_at TEXT NOT NULL,
        anchor_close REAL NOT NULL, target_1d REAL NOT NULL, target_2d REAL NOT NULL,
        target_3d REAL NOT NULL, direction TEXT NOT NULL, source TEXT NOT NULL,
        PRIMARY KEY(code,anchor_date))""")
    wanted = set(codes)
    rows = conn.execute("""SELECT * FROM stock_forecast_tracks WHERE anchor_date=?
                           AND source='composite_review'""", (anchor,)).fetchall()
    with conn:
        for row in rows:
            if row["code"] not in wanted:
                continue
            values = [row[k] for k in ("anchor_close","target_1d","target_2d","target_3d")]
            try:
                generated = datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=local.tzinfo)
                if (generated > local or latest_completed_session(generated) != anchor
                        or not all(isfinite(v) and v > 0 for v in values)):
                    continue
            except (TypeError, ValueError):
                continue
            conn.execute("""INSERT INTO watchlist_chart_samples_v1 VALUES (?,?,?,?,?,?,?,?,?,?,?)
                            ON CONFLICT(code,anchor_date) DO NOTHING""",
                         (row["code"],anchor,target,generated.isoformat(),local.isoformat(),
                          *values,row["direction"],row["source"]))
    return sorted(r[0] for r in conn.execute(
        "SELECT code FROM watchlist_chart_samples_v1 WHERE anchor_date=? AND target_date=?",
        (anchor,target)) if r[0] in wanted)


def saved_chart_sample_codes(codes, anchor, target):
    from contextlib import closing
    path = _resolve_db_path()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=10.0)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='watchlist_chart_samples_v1'").fetchone():
            return []
        wanted = set(codes)
        return sorted(r[0] for r in conn.execute(
            "SELECT code FROM watchlist_chart_samples_v1 WHERE anchor_date=? AND target_date=?",
            (anchor,target)) if r[0] in wanted)


def _freeze_status_path() -> Path:
    for raw in (os.environ.get("LUMO_WATCHLIST_FREEZE_STATUS", ""), "/data/user/data/watchlist_freeze_status.json"):
        if raw and Path(raw).parent.exists():
            return Path(raw)
    local = Path(__file__).resolve().parent.parent / "data" / "watchlist_freeze_status.json"
    local.parent.mkdir(parents=True, exist_ok=True)
    return local


def get_watchlist_freeze_status() -> dict[str, Any]:
    import json

    today = _now_shanghai().strftime("%Y-%m-%d")
    freeze_hour = int(os.getenv("EOD_WATCHLIST_FREEZE_HOUR", "22"))
    scheduled_label = f"每晚 {freeze_hour:02d}:00"
    p = _freeze_status_path()
    if not p.exists():
        return {
            "success": True,
            "today_ran": False,
            "status_label": f"今日未跑（待 {scheduled_label}）",
            "scheduled_time": scheduled_label,
            "last_run_at": None,
            "anchor_date": None,
            "total": 0,
            "frozen_count": 0,
            "failed_count": 0,
            "last_success": None,
            "dependency_reason": None,
        }
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        last_run = str(data.get("updated_at") or "")
        today_ran = last_run[:10] == today
        frozen_cnt = int(data.get("frozen_count") or 0)
        failed_cnt = int(data.get("failed_count") or 0)
        dep_reason = data.get("dependency_reason") or None
        ok = bool(data.get("success", False)) and failed_cnt == 0
        if today_ran:
            if ok:
                label = "今日已跑 · 成功"
            elif data.get("status") == "waiting_eod_data":
                label = "等待今日日线采集"
            elif frozen_cnt == 0 and failed_cnt > 0:
                label = "今日已跑 · 全部失败"
            else:
                label = "今日已跑 · 部分失败"
        else:
            label = f"今日未跑（待 {scheduled_label}）"
        return {
            "success": True,
            "today_ran": today_ran,
            "status_label": label,
            "scheduled_time": scheduled_label,
            "last_run_at": last_run or None,
            "anchor_date": data.get("anchor_date"),
            "total": int(data.get("total") or 0),
            "frozen_count": frozen_cnt,
            "failed_count": failed_cnt,
            "last_success": ok,
            "dependency_reason": dep_reason,
        }
    except Exception:
        return {
            "success": True,
            "today_ran": False,
            "status_label": f"今日未跑（待 {scheduled_label}）",
            "scheduled_time": scheduled_label,
            "last_run_at": None,
            "anchor_date": None,
            "total": 0,
            "frozen_count": 0,
            "failed_count": 0,
            "last_success": None,
            "dependency_reason": None,
        }


def batch_freeze_watchlist_tracks() -> dict[str, Any]:
    """Batch-freeze latest closed-day composite 3-day forecasts for all watchlist stocks."""
    import json

    codes: list[str] = []
    for p in (
        Path("/data/user/data/watchlist.json"),
        Path("/data/user/config/watchlist.json"),
        Path(__file__).resolve().parent.parent / "data" / "watchlist.json",
    ):
        if p.exists():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                rows = raw if isinstance(raw, list) else (raw.get("items") or raw.get("stocks") or raw.get("watchlist") or [])
                for it in rows:
                    c = it.strip() if isinstance(it, str) else str(it.get("code") or it.get("stock_code") or "").strip()
                    if c and c.isdigit() and len(c) == 6:
                        codes.append(c)
                if codes:
                    break
            except Exception:
                pass
    codes = list(dict.fromkeys(codes))
    from data_store.official_calendar import latest_completed_session, prospective_target_session
    from zoneinfo import ZoneInfo
    now = _now_shanghai()
    anchor = latest_completed_session(now)
    target = prospective_target_session(now, after_date=anchor) if anchor else None
    if not target or now.strftime("%Y-%m-%d %H:%M") >= target + " 09:30":
        return {"success": False, "error": "预测窗口已关闭或日历未核验"}

    # Explicit upstream dependency check: verify how many watchlist stocks have anchor's daily bar in market_daily
    from contextlib import closing
    anchor_compact = anchor.replace("-", "")
    synced_codes: set[str] = set()
    db_latest_date = "未知"
    with closing(_connect()) as conn:
        mrow = conn.execute("SELECT MAX(trade_date) FROM market_daily").fetchone()
        if mrow and mrow[0]:
            db_latest_date = _normalize_date(mrow[0])
        for c in codes:
            has_bar = conn.execute(
                "SELECT 1 FROM market_daily WHERE ts_code IN (?, ?, ?, ?) AND trade_date IN (?, ?) LIMIT 1",
                (c, f"{c}.SH", f"{c}.SZ", f"{c}.BJ", anchor, anchor_compact),
            ).fetchone()
            if has_bar:
                synced_codes.add(c)

    if codes and not synced_codes:
        dep_msg = f"依赖未就绪：今日（{anchor}）盘后日线尚未采集入库（当前库内最新 {db_latest_date}），请先完成「盘后日线采集」后再冻结。"
        result = {
            "success": False,
            "status": "waiting_eod_data",
            "dependency_reason": dep_msg,
            "chart_sample_count": 0,
            "target_date": target,
            "failed_codes": sorted(codes),
            "total": len(codes),
            "frozen_count": 0,
            "failed_count": len(codes),
            "anchor_date": anchor,
            "updated_at": _now_shanghai().strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            sp = _freeze_status_path()
            sp.parent.mkdir(parents=True, exist_ok=True)
            tmp = sp.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, sp)
        except Exception:
            pass
        return result

    saved = set(saved_forecast_track_codes(codes, anchor) or [])
    frozen_count = 0
    failed_count = 0
    latest_anchor = None
    for code in codes:
        if code not in synced_codes:
            failed_count += 1
            continue
        try:
            if code in saved:
                continue
            res = get_stock_forecast_track(code, anchor_date=anchor, days=15)
            if res.get("success"):
                frozen_count += 1
                ad = (res.get("three_day") or {}).get("anchor_date")
                if ad and (latest_anchor is None or ad > latest_anchor):
                    latest_anchor = ad
            else:
                failed_count += 1
        except Exception:
            failed_count += 1
            continue
    with closing(_connect()) as conn:
        samples = _archive_chart_samples(conn, codes, anchor, target, _now_shanghai())
    persisted = set(saved_forecast_track_codes(codes, anchor) or [])
    frozen_count = len(persisted.intersection(codes))
    failed_count = len(codes) - frozen_count
    latest_anchor = anchor
    dep_reason = None
    if len(synced_codes) < len(codes):
        dep_reason = f"部分自选缺少 {anchor} 日线（已入库 {len(synced_codes)}/{len(codes)} 只，库内最新 {db_latest_date}），请先补采盘后日线。"
    result = {
        "success": bool(codes) and not failed_count and len(samples) == len(codes),
        "status": "ok" if (bool(codes) and not failed_count) else "partial_failed",
        "dependency_reason": dep_reason,
        "chart_sample_count": len(samples),
        "target_date": target,
        "failed_codes": sorted(set(codes) - persisted),
        "total": len(codes),
        "frozen_count": frozen_count,
        "failed_count": failed_count,
        "anchor_date": latest_anchor,
        "updated_at": _now_shanghai().strftime("%Y-%m-%d %H:%M:%S"),
    }
    try:
        sp = _freeze_status_path()
        sp.parent.mkdir(parents=True, exist_ok=True)
        tmp = sp.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, sp)
    except Exception:
        pass
    return result
