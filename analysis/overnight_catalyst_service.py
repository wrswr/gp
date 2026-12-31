"""Overnight / pre-market industry & overseas catalyst scanner mapped to user's watchlist via DeepSeek-V3."""
from __future__ import annotations

import json
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


def _now_shanghai() -> datetime:
    return datetime.now(_SHANGHAI_TZ)

CATALYST_SCHEMA_VERSION = "overnight-catalyst-v2"
CATALYST_STRENGTH_BOOST = {"强": 0.025, "中": 0.015, "弱": 0.008}

def normalize_catalyst_strength(raw: Any) -> str | None:
    """Normalize catalyst strength into canonical tier: 强 / 中 / 弱, or None if missing/invalid (Fail-Closed).

    Compound Chinese qualifiers are matched before single-character fallbacks so
    "中性偏弱" -> "弱" and "中强"/"偏强" -> "中" instead of mis-escalating.
    """
    text = str(raw or "").strip().lower()
    if not text:
        return None
    if any(k in text for k in ("中性偏弱", "偏弱", "中弱", "较弱", "微弱", "mild", "slight")):
        return "弱"
    if any(k in text for k in ("中强", "偏强", "中等", "medium", "moderate", "mid")):
        return "中"
    if any(k in text for k in ("强", "重", "高", "high", "strong")):
        return "强"
    if "中" in text:
        return "中"
    if any(k in text for k in ("弱", "轻", "低", "low", "weak")):
        return "弱"
    return None

def parse_catalyst_payload_for_code(payload: Any, code: str) -> dict[str, Any]:
    """Shared P0-1 contract reader used by forecast_track_service.

    Never silently returns 0 or fabricates a default strength boost on malformed/missing
    contract fields: returns status="unknown" with an explicit warning reason instead.
    """
    clean = re.sub(r"\D", "", str(code or "")).zfill(6)
    if not isinstance(payload, dict):
        return {
            "status": "unknown",
            "catalyst_boost": 0.0,
            "catalyst_label": "催化未知(负载非对象)",
            "catalyst_strength": None,
            "catalyst_headline": "",
            "catalyst_logic": "",
            "warning": "catalyst_payload_not_dict",
        }
    items = None
    for key in ("matches", "catalysts", "items"):
        val = payload.get(key)
        if isinstance(val, list):
            items = val
            break
    if items is None:
        return {
            "status": "unknown",
            "catalyst_boost": 0.0,
            "catalyst_label": "催化未知(缺少合同字段)",
            "catalyst_strength": None,
            "catalyst_headline": "",
            "catalyst_logic": "",
            "warning": "catalyst_payload_missing_matches_list",
        }
    for it in items:
        if not isinstance(it, dict):
            continue
        it_code = re.sub(r"\D", "", str(it.get("code") or "")).zfill(6)
        if it_code != clean:
            continue
        impact = str(it.get("impact") or it.get("direction") or "").strip()
        headline = str(it.get("catalyst") or it.get("headline") or "").strip()
        logic = str(it.get("logic") or it.get("reason") or "").strip()
        raw_strength = it.get("strength") if it.get("strength") is not None else it.get("level")
        strength = normalize_catalyst_strength(raw_strength)
        # Strict polarity matching (avoid false hits on "非利好"/"无利空")
        is_negated = any(n in impact for n in ("非利好", "无利好", "非利空", "无利空", "中性", "neutral"))
        is_pos = (not is_negated) and any(k in impact for k in ("利好", "正向", "偏多", "positive", "bullish"))
        is_neg = (not is_negated) and any(k in impact for k in ("利空", "负向", "偏空", "negative", "bearish"))
        if is_pos or is_neg:
            if strength is None:
                return {
                    "status": "unknown",
                    "catalyst_boost": 0.0,
                    "catalyst_label": "催化未知(缺少强度字段)",
                    "catalyst_strength": None,
                    "catalyst_headline": headline,
                    "catalyst_logic": logic,
                    "warning": "catalyst_strength_missing_or_invalid",
                }
            mag = CATALYST_STRENGTH_BOOST[strength]
            if is_pos:
                label = "强利好" if strength == "强" else ("偏利好" if strength == "弱" else "利好")
                return {
                    "status": "ok",
                    "catalyst_boost": mag,
                    "catalyst_label": label,
                    "catalyst_strength": strength,
                    "catalyst_headline": headline,
                    "catalyst_logic": logic,
                    "warning": None,
                }
            label = "强利空" if strength == "强" else ("偏利空" if strength == "弱" else "利空")
            return {
                "status": "ok",
                "catalyst_boost": -mag,
                "catalyst_label": label,
                "catalyst_strength": strength,
                "catalyst_headline": headline,
                "catalyst_logic": logic,
                "warning": None,
            }
        return {
            "status": "matched",
            "catalyst_boost": 0.0,
            "catalyst_label": impact or "中性事件",
            "catalyst_strength": strength,
            "catalyst_headline": headline,
            "catalyst_logic": logic,
            "warning": None,
        }
    scanned_codes = payload.get("scanned_codes")
    if isinstance(scanned_codes, list) and scanned_codes:
        norm_scanned = {re.sub(r"\D", "", str(x or "")).zfill(6) for x in scanned_codes}
    else:
        # Legacy cache without scanned_codes: only watchlist codes were scanned; non-watchlist stocks are unverified.
        try:
            norm_scanned = {c for c, _ in _load_watchlist_pairs()}
        except Exception:
            norm_scanned = set()
    if norm_scanned and clean not in norm_scanned:
        return {
            "status": "unverified",
            "catalyst_boost": 0.0,
            "catalyst_label": "未覆盖/未核验(不在自选扫描池)",
            "catalyst_strength": None,
            "catalyst_headline": "",
            "catalyst_logic": "",
            "warning": "code_not_in_scanned_codes",
        }
    return {
        "status": "scanned_none",
        "catalyst_boost": 0.0,
        "catalyst_label": "已扫描确认无催化",
        "catalyst_strength": None,
        "catalyst_headline": "",
        "catalyst_logic": "",
        "warning": None,
    }



def _db_path() -> Path:
    from data_store.connection import db_path

    return db_path()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(_db_path()), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS overnight_catalyst_cache (
            trade_date TEXT PRIMARY KEY,
            updated_at TEXT NOT NULL,
            news_count INTEGER NOT NULL DEFAULT 0,
            watchlist_count INTEGER NOT NULL DEFAULT 0,
            payload_json TEXT NOT NULL
        )
        """
    )
    conn.commit()
    return conn


def _strip_html(text: str) -> str:
    clean = re.sub(r"<[^>]+>", " ", str(text or ""))
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean


def fetch_jin10_flash_news(limit: int = 25) -> list[dict[str, str]]:
    url = "https://flash-api.jin10.com/get_flash_list?channel=-8200&vip=1"
    req = urllib.request.Request(
        url,
        headers={
            "x-app-id": "bVBF4FyRTn5NJF5n",
            "x-version": "1.0.0",
            "User-Agent": "Mozilla/5.0",
        },
    )
    items: list[dict[str, str]] = []
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        for row in (data.get("data") or []):
            content = _strip_html((row.get("data") or {}).get("content") or "")
            if len(content) < 12:
                continue
            items.append({
                "time": str(row.get("time") or "")[:19],
                "content": content[:220],
            })
            if len(items) >= limit:
                break
    except Exception:
        pass
    return items


def _load_watchlist_pairs() -> list[tuple[str, str]]:
    from analysis.mine_sweeper import resolve_stock_names
    from webui.core import WATCHLIST_SERVICE

    codes = [str(item.get("code") or "").strip() for item in WATCHLIST_SERVICE.list_items()]
    codes = [code for code in codes if code.isdigit() and len(code) == 6]
    codes = list(dict.fromkeys(codes))
    if not codes:
        return []
    name_map = resolve_stock_names(codes)
    return [(c, name_map.get(c, c)) for c in codes]


def _llm_config_path() -> Path:
    """Resolve the single-user config below this runtime's data root."""
    from webui.services.paths import user_root

    return Path(user_root()) / "data" / "llm_config.json"


def _failed_scan(today: str, now_str: str, watchlist_count: int, reason_code: str,
                 message: str, *, news_count: int | None = None) -> dict[str, Any]:
    return {
        "success": False,
        "status": "not_configured" if reason_code == "llm_config_missing" else "failed",
        "reason_code": reason_code,
        "message": message,
        "trade_date": today,
        "updated_at": now_str,
        "news_count": news_count,
        "watchlist_count": watchlist_count,
        "matches": [],
        "market_headline": message,
        "cached": False,
    }


def scan_overnight_catalysts(*, force_refresh: bool = False) -> dict[str, Any]:
    """Scan Jin10 flash news and map industry/overseas catalysts to user's watchlist via DeepSeek-V3."""
    today = _now_shanghai().strftime("%Y-%m-%d")
    conn = _connect()
    try:
        if not force_refresh:
            cached = conn.execute(
                "SELECT payload_json, updated_at FROM overnight_catalyst_cache WHERE trade_date = ?",
                (today,),
            ).fetchone()
            if cached is not None:
                try:
                    payload = json.loads(cached["payload_json"])
                    if isinstance(payload, dict) and payload.get("success") is True:
                        payload["cached"] = True
                        return payload
                    # Ignore failed/partial cache entries without mutating the read path.
                except Exception:
                    pass

        watchlist = _load_watchlist_pairs()
        now_str = _now_shanghai().strftime("%Y-%m-%d %H:%M:%S")

        from analysis.ai_brief_service import _call_deepseek_json, load_llm_config
        cfg = load_llm_config(_llm_config_path())
        if not isinstance(cfg, dict) or cfg.get("configured") is not True:
            return _failed_scan(
                today, now_str, len(watchlist), "llm_config_missing",
                "隔夜催化未扫描，当前单用户数据目录未配置 DeepSeek。",
            )

        news = fetch_jin10_flash_news(limit=60)

        if not news:
            return _failed_scan(
                today, now_str, len(watchlist), "news_source_unavailable",
                "隔夜催化扫描失败，未获取到可核验的快讯；本次不能判断暂无强催化。",
                news_count=0,
            )

        wl_text = "、".join(f"{name}({code})" for code, name in watchlist[:100])
        news_text = "\n".join(f"{i+1}. [{n['time']}] {n['content']}" for i, n in enumerate(news))

        system_prompt = (
            "你是A股盘前隔夜催化映射助手。你的任务是从最新财经快讯中筛选出对用户自选股有真实"
            "【行业/海外产业链/政策】催化或利空冲击的消息，即使新闻标题里没有出现股票名字，也要通过主营业务与产业链映射识别。"
            "严格要求：必须基于提供的快讯原文，绝不编造；没有明确关联的股票不要强行凑数。只输出合法JSON。"
        )
        user_prompt = (
            f"用户自选股列表（共{len(watchlist)}只）：\n{wl_text}\n\n"
            f"最新财经快讯（共{len(news)}条）：\n{news_text}\n\n"
            "请返回严格JSON：\n"
            "{\n"
            '  "market_headline": "1句话总结当前快讯里最值得A股关注的海外/宏观/行业主线",\n'
            '  "matches": [\n'
            '    {"code": "6位代码", "name": "股票简称", "impact": "利好"或"利空"或"中性观察", "strength": "强"或"中"或"弱", '
            '"catalyst": "简短新闻催化点(<=25字)", "logic": "产业链映射逻辑(<=35字)", "time": "快讯时间"}\n'
            "  ]\n"
            "}\n"
            "matches 最多返回 20 条最相关的记录；若无明确关联则返回空数组 []。"
        )

        try:
            llm_res, _usage = _call_deepseek_json(
                cfg, system_prompt, user_prompt, max_tokens=1600, temperature=0.0,
            )
        except Exception as exc:
            cause = exc if isinstance(exc, urllib.error.HTTPError) else getattr(exc, "__cause__", None)
            if isinstance(cause, urllib.error.HTTPError):
                status_code = cause.code
                if status_code in (401, 403):
                    return _failed_scan(
                        today, now_str, len(watchlist), "llm_authentication_failed",
                        f"隔夜催化扫描失败，DeepSeek 认证未通过（HTTP {status_code}）；未完成扫描，不能判断暂无强催化。",
                        news_count=len(news),
                    )
                return _failed_scan(
                    today, now_str, len(watchlist), "llm_request_failed",
                    f"隔夜催化扫描失败，DeepSeek 请求未完成（HTTP {status_code}）；未完成扫描，不能判断暂无强催化。",
                    news_count=len(news),
                )
            # Exception text can contain request details. Keep diagnostics redacted.
            return _failed_scan(
                today, now_str, len(watchlist), "llm_request_failed",
                f"隔夜催化扫描失败，DeepSeek 请求未完成（{type(exc).__name__}）；未完成扫描，不能判断暂无强催化。",
                news_count=len(news),
            )
        matches = llm_res.get("matches") if isinstance(llm_res, dict) and isinstance(llm_res.get("matches"), list) else []
        market_headline = str((llm_res or {}).get("market_headline") or "已扫描最新财经快讯。")

        clean_matches = []
        valid_codes = {c for c, _ in watchlist}
        for m in matches[:20]:
            if not isinstance(m, dict):
                continue
            code = str(m.get("code") or "").strip()
            if valid_codes and code not in valid_codes:
                continue
            clean_matches.append({
                "code": code,
                "name": str(m.get("name") or code).strip(),
                "impact": str(m.get("impact") or "中性观察").strip(),
                "strength": normalize_catalyst_strength(m.get("strength") or m.get("level")),
                "catalyst": str(m.get("catalyst") or "").strip(),
                "logic": str(m.get("logic") or "").strip(),
                "time": str(m.get("time") or "").strip(),
            })

        completed_str = _now_shanghai().strftime("%Y-%m-%d %H:%M:%S")
        payload = {
            "schema_version": CATALYST_SCHEMA_VERSION,
            "source": "jin10_deepseek",
            "model": str(cfg.get("model") or ""),
            "generated_at": completed_str,
            "success": True,
            "trade_date": today,
            "updated_at": completed_str,
            "news_count": len(news),
            "watchlist_count": len(watchlist),
            "scanned_codes": [c for c, _ in watchlist[:100]],
            "market_headline": market_headline,
            "matches": clean_matches,
            "cached": False,
        }
        pre_open_cutoff = f"{today} 09:20:00"
        existing_row = conn.execute(
            "SELECT updated_at FROM overnight_catalyst_cache WHERE trade_date = ?",
            (today,),
        ).fetchone()
        existing_upd = str(existing_row[0] or "")[:19].replace("T", " ") if existing_row else ""
        # Preserve pre-open (<= 09:20) evidence row: intraday rescans must not overwrite it.
        if existing_upd and existing_upd <= pre_open_cutoff and completed_str > pre_open_cutoff:
            payload["preserved_pre_open_snapshot"] = True
            payload["pre_open_updated_at"] = existing_upd
            return payload

        conn.execute(
            """
            INSERT INTO overnight_catalyst_cache (trade_date, updated_at, news_count, watchlist_count, payload_json)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(trade_date) DO UPDATE SET
                updated_at=excluded.updated_at,
                news_count=excluded.news_count,
                watchlist_count=excluded.watchlist_count,
                payload_json=excluded.payload_json
            """,
            (today, completed_str, len(news), len(watchlist), json.dumps(payload, ensure_ascii=False)),
        )
        conn.commit()
        return payload
    finally:
        conn.close()
