"""吸筹识别与统计 —— 主力资金持续净流入 + 量价背离(纯函数,离线可测)。

数据源:``moneyflow_dc`` top_n=0 全市场快照行(取数在 repo/service 层,本模块零 IO)。
判定口径(spec §2.3,三条同时满足):流入持续性(净流入天数占比≥55%)、
流入力度(累计净流入>0 且日均净流入率≥0.2%)、量价背离(窗口涨跌幅在 ±15% 内)。
「疑似」口径:主力净流入为公开数据代理指标,不构成吸筹行为认定与投资建议。
设计 spec: docs/superpowers/specs/2026-07-16-accumulation-ambush-design.md
"""
from __future__ import annotations

import json
import math
from typing import Any, Dict, List, Optional

WINDOWS = (20, 40, 60)

# 判定与评分阈值(集中放置便于调参)
RATIO_MIN = 0.55                 # 净流入天数占比下限
DAILY_RATE_MIN = 0.2             # 日均净流入率下限(%)
PRICE_BAND = 15.0                # 量价背离:窗口区间涨跌幅绝对值上限(%)
KICK_3D_PCT = 5.0                # 疑似启动:近3日累计涨幅(%)
RATE_CAP = 1.0                   # 评分用日均净流入率封顶(%)
ELG_SHARE_INSTITUTIONAL = 0.7    # 超大+大单占比 ≥ 该值记机构型加成


def _num(v: Any) -> Optional[float]:
    try:
        if v in (None, "", "-"):
            return None
        value = float(v)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def flow_source_lineage(rows: List[Dict[str, Any]]) -> tuple[str, str | None, List[str]]:
    """Validate that a moneyflow window has one fully identified provider contract."""
    signatures = []
    sources = set()
    for row in rows or []:
        payload = {}
        raw = row.get("raw_json")
        for part in str(raw or "").splitlines():
            try:
                parsed = json.loads(part)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            if isinstance(parsed, dict):
                payload.update(parsed)
        payload.update({key: value for key, value in row.items()
                        if value not in (None, "") and key != "raw_json"})
        source = str(payload.get("source") or "").strip().lower()
        unit = str(payload.get("amount_unit") or payload.get("_amount_unit") or "").strip()
        basis_fields = ("detail_level", "source_contract_version", "terminal_main_flow_basis", "method")
        basis = tuple(str(payload.get(key) or "").strip() for key in basis_fields)
        if not source or not unit or not any(basis):
            return "unknown", "资金流来源或统计口径元数据缺失", sorted(sources)
        sources.add(source)
        signatures.append((source, unit, *basis))
    if not signatures:
        return "unknown", "资金流历史为空，无法核验来源", []
    if len(set(signatures)) != 1:
        return "incomparable", "窗口内资金流来源、单位或统计口径不一致", sorted(sources)
    return "comparable", None, sorted(sources)


def _clip01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _normalize(rows: List[Dict[str, Any]], window: int) -> List[Dict[str, Any]]:
    """原始行 → 升序、单位归一(万元);所需字段缺失时拒绝整个窗口。"""
    srt = sorted((r for r in rows or [] if r.get("trade_date")),
                 key=lambda r: str(r["trade_date"]))
    srt = srt[-window:]
    dates = [str(row["trade_date"]) for row in srt]
    if len(set(dates)) != len(dates):
        return []
    days: List[Dict[str, Any]] = []
    for r in srt:
        net = _num(r.get("net_amount"))
        rate = _num(r.get("net_amount_rate"))
        elg = _num(r.get("buy_elg_amount"))
        lg = _num(r.get("buy_lg_amount"))
        unit = str(r.get("amount_unit") or r.get("_amount_unit") or "").strip()
        if None in (net, rate, elg, lg) or unit not in {"元", "万元", "万"}:
            return []
        mult = 1e-4 if unit == "元" else 1.0
        days.append({
            "date": str(r["trade_date"]),
            "net": net * mult,
            "rate": rate,
            "elg_lg": (elg + lg) * mult,
            "close": _num(r.get("close")),
            "pct": _num(r.get("pct_change")),
        })
    return days


def detect(rows: Optional[List[Dict[str, Any]]], window: int = 40) -> Optional[Dict[str, Any]]:
    """单只股票吸筹检测:``moneyflow_dc`` 行序列 → 判定 + 时间/量统计 + 埋伏评分。

    覆盖天数 < max(12, window//2) → None(新股/长停牌自然排除)。
    ``qualified`` 与否都返回统计,未通过时 ``reasons`` 为未通过原因。
    """
    window = int(window) if window in WINDOWS else 40
    days = _normalize(rows or [], window)
    coverage = len(days)
    if coverage < max(12, window // 2):
        return None
    if any(d["rate"] is None or d["elg_lg"] is None for d in days):
        return None

    inflow = [d["net"] > 0 for d in days]
    accum_days = sum(inflow)
    accum_ratio = round(accum_days / coverage, 3)
    max_streak = cur = 0
    for flag in inflow:
        cur = cur + 1 if flag else 0
        max_streak = max(max_streak, cur)
    idx = [i for i, flag in enumerate(inflow) if flag]
    span_days = (idx[-1] - idx[0] + 1) if idx else 0
    total_net_wan = round(sum(d["net"] for d in days), 2)
    rates = [d["rate"] for d in days]
    avg_rate = round(sum(rates) / coverage, 3)
    elg_lg_net = sum(d["elg_lg"] for d in days)
    elg_share = round(elg_lg_net / total_net_wan, 3) if total_net_wan > 0 else None

    closes = [d["close"] for d in days]
    pct_values = [d["pct"] for d in days]
    has_closes = all(value is not None and value > 0 for value in closes)
    has_pct = all(value is not None for value in pct_values)
    if has_closes and len(closes) >= 2:
        window_pct_chg = (closes[-1] / closes[0] - 1) * 100
    elif has_pct:
        factor = 1.0
        for value in pct_values:
            factor *= 1.0 + value / 100.0
        window_pct_chg = (factor - 1.0) * 100.0
    else:
        return None
    window_pct_chg = round(window_pct_chg, 2)

    fails: List[str] = []
    if accum_ratio < RATIO_MIN:
        fails.append(f"净流入天数占比 {accum_ratio:.0%} 不足 {RATIO_MIN:.0%}")
    if not (total_net_wan > 0 and avg_rate >= DAILY_RATE_MIN):
        fails.append(f"流入力度不足(日均净流入率 {avg_rate:.2f}%,"
                     f"累计 {total_net_wan:.0f} 万元)")
    if abs(window_pct_chg) > PRICE_BAND:
        fails.append(f"窗口涨跌幅 {window_pct_chg:+.1f}% 超出 ±{PRICE_BAND:.0f}%,"
                     "量价背离不成立(或已拉升)")
    qualified = not fails

    score = (30 * _clip01((accum_ratio - RATIO_MIN) / (1 - RATIO_MIN))
             + 2 * min(max_streak, 10)
             + 25 * _clip01((avg_rate - DAILY_RATE_MIN) / (RATE_CAP - DAILY_RATE_MIN))
             + 15 * _clip01((PRICE_BAND - abs(window_pct_chg)) / PRICE_BAND))
    institutional = elg_share is not None and elg_share >= ELG_SHARE_INSTITUTIONAL
    if institutional:
        score += 10
    score = int(round(max(0.0, min(100.0, score))))

    if all(value is not None for value in pct_values[-3:]):
        kick_factor = 1.0
        for value in pct_values[-3:]:
            kick_factor *= 1.0 + value / 100.0
        kick = (kick_factor - 1.0) * 100.0
    elif has_closes and len(closes) >= 4:
        kick = (closes[-1] / closes[-4] - 1.0) * 100.0
    else:
        return None
    status = ("疑似启动" if kick >= KICK_3D_PCT else "吸筹中") if qualified else ""

    if qualified:
        reasons = [
            f"近{coverage}个交易日 {accum_days} 天主力净流入"
            f"(占比 {accum_ratio:.0%}),最长连续 {max_streak} 天",
            f"累计净流入 {total_net_wan / 1e4:.2f} 亿元,日均净流入率 {avg_rate:.2f}%",
            f"期间股价仅 {window_pct_chg:+.1f}%,资金持续进而价未动,疑似吸筹",
        ]
        if institutional:
            reasons.append(f"超大+大单贡献 {elg_share:.0%},机构型吸筹特征")
        if status == "疑似启动":
            reasons.append(f"近3日累计上涨 {kick:+.1f}%,吸筹后疑似启动")
    else:
        reasons = fails

    return {
        "qualified": qualified,
        "window": window,
        "coverage_days": coverage,
        "accum_days": accum_days,
        "accum_ratio": accum_ratio,
        "max_streak": max_streak,
        "span_days": span_days,
        "total_net_wan": total_net_wan,
        "avg_rate": avg_rate,
        "elg_share": elg_share,
        "window_pct_chg": window_pct_chg,
        "score": score,
        "status": status,
        "reasons": reasons,
        "daily": [{"date": d["date"], "net_wan": round(d["net"], 2), "pct": d["pct"]}
                  for d in days],
    }
