"""DeepSeek-V3 powered 3-sentence stock brief & hidden announcement mine-sweeper.

Strictly grounded in real local SQLite data (verified QFQ bars, mine-sweeper metrics,
holding rebalance state, and recent 90-day news/announcements). Uses JSON config at
`/data/user/data/llm_config.json` (never hardcoded in source) and caches per-day
results in SQLite to avoid redundant API calls.
"""
from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from analysis.forward_ledger import DEFAULT_DB_PATH, evaluate_holding_rebalance


def _resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path).expanduser()
    from data_store.connection import db_path as shared_db_path

    return shared_db_path()
from analysis.mine_sweeper import _normalize_code, evaluate_stock_mines, resolve_stock_names

DEFAULT_LLM_CONFIG_PATH = Path("/data/user/data/llm_config.json")


class StockResearchAIBlocked(RuntimeError):
    """Third-party directional judgment is disabled in stock-research paths."""
    reason_code = "third_party_ai_judgment_disabled"


def _blocked_stock_research_ai() -> None:
    raise StockResearchAIBlocked("股票研判仅使用 Lumo 自有逻辑；第三方 AI 方向判断及其缓存已停用。")

_CACHE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ai_brief_cache (
    code TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    model TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (code, as_of_date, model)
);
CREATE TABLE IF NOT EXISTS ai_daily_digest_cache (
    as_of_date TEXT NOT NULL,
    model TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (as_of_date, model)
);
CREATE TABLE IF NOT EXISTS ai_news_events_cache (
    code TEXT NOT NULL,
    as_of_date TEXT NOT NULL,
    model TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (code, as_of_date, model)
);
"""


def validate_llm_base_url(raw_url: str) -> str:
    """Enforce HTTPS and block private/loopback/metadata SSRF targets for LLM base_url."""
    import ipaddress
    from urllib.parse import urlparse

    url = str(raw_url or "").strip().rstrip("/")
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme != "https" or not host:
        raise ValueError("LLM base_url 必须使用合法的 https:// 地址")
    allow_private = os.environ.get("LUMO_ALLOW_PRIVATE_LLM_URL", "").strip().lower() in {"1", "true", "yes"}
    if not allow_private:
        if host in {"localhost", "0.0.0.0", "::1"} or host.endswith((".local", ".internal")):
            raise ValueError(f"安全拦截：禁止将 LLM base_url 指向本地/内网地址 ({host})")
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                raise ValueError(f"安全拦截：禁止将 LLM base_url 指向私有/回环 IP ({host})")
        except ValueError as exc:
            if "安全拦截" in str(exc):
                raise
    return url


def load_llm_config(config_path: str | Path = DEFAULT_LLM_CONFIG_PATH) -> dict[str, Any]:
    path = Path(config_path)
    cfg: dict[str, Any] = {}
    if path.exists():
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            cfg = {}
    api_key = str(cfg.get("api_key") or os.environ.get("DEEPSEEK_API_KEY") or os.environ.get("OPENAI_API_KEY") or "").strip()
    raw_base_url = str(cfg.get("base_url") or os.environ.get("OPENAI_BASE_URL") or "https://api.deepseek.com/v1").rstrip("/")
    try:
        base_url = validate_llm_base_url(raw_base_url)
    except ValueError:
        base_url = "https://api.deepseek.com/v1"
        api_key = ""  # Fail-closed: never send existing Bearer key to an untrusted/SSRF base_url
    model = str(cfg.get("model") or os.environ.get("DEEPSEEK_MODEL") or "deepseek-chat").strip()
    provider = str(cfg.get("provider") or "deepseek").strip()
    try:
        timeout_sec = max(5, min(60, int(cfg.get("timeout_sec") or 25)))
    except (TypeError, ValueError):
        timeout_sec = 25
    return {
        "configured": bool(api_key),
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "timeout_sec": timeout_sec,
    }


def get_ai_brief_status(config_path: str | Path = DEFAULT_LLM_CONFIG_PATH) -> dict[str, Any]:
    cfg = load_llm_config(config_path)
    return {
        "configured": cfg["configured"],
        "provider": cfg["provider"],
        "model": cfg["model"],
        "label": f"DeepSeek-V3 ({cfg['model']})" if cfg["configured"] else "未配置大模型",
        "stock_research_decisions_enabled": cfg["configured"],
        "stock_research_decisions_reason": "" if cfg["configured"] else "llm_not_configured",
    }


def _load_recent_news(code: str, db_path: str | Path | None = None, limit: int = 12) -> list[dict[str, str]]:
    conn = sqlite3.connect(str(_resolve_db_path(db_path)), timeout=20.0)
    conn.row_factory = sqlite3.Row
    try:
        has_tbl = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_related_news'"
        ).fetchone()
        if not has_tbl:
            return []
        cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).strftime("%Y-%m-%d")
        rows = conn.execute(
            """
            SELECT title, source, published_at, sentiment
            FROM stock_related_news
            WHERE code = ? AND COALESCE(published_at, '') >= ?
            ORDER BY published_at DESC
            LIMIT ?
            """,
            (code, cutoff, limit),
        ).fetchall()
        return [
            {
                "date": str(r["published_at"] or "")[:10],
                "title": str(r["title"] or "").strip()[:100],
                "source": str(r["source"] or "").strip()[:24],
            }
            for r in rows
            if str(r["title"] or "").strip()
        ]
    finally:
        conn.close()


def _extract_json_block(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if len(lines) >= 3:
            raw = "\n".join(lines[1:-1]).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        raw = raw[start : end + 1]
    return json.loads(raw)


def generate_stock_ai_brief(
    code: str,
    *,
    force: bool = False,
    db_path: str | Path | None = None,
    config_path: str | Path = DEFAULT_LLM_CONFIG_PATH,
) -> dict[str, Any]:
    _blocked_stock_research_ai()
    db_path = _resolve_db_path(db_path)
    norm = _normalize_code(code)
    if not norm or not norm.isdigit() or len(norm) != 6:
        raise ValueError("请输入 6 位有效 A 股代码")

    cfg = load_llm_config(config_path)
    if not cfg["configured"]:
        raise RuntimeError("尚未配置大模型 API Key")

    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")

    conn = sqlite3.connect(str(db_path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_CACHE_SCHEMA_SQL)
        conn.commit()
        if not force:
            cached = conn.execute(
                "SELECT payload_json, created_at FROM ai_brief_cache WHERE code = ? AND as_of_date = ? AND model = ?",
                (norm, today, cfg["model"]),
            ).fetchone()
            if cached:
                data = json.loads(cached["payload_json"])
                data["cached"] = True
                return data
    finally:
        conn.close()

    # Gather 100% real local facts
    name = resolve_stock_names([norm], db_path=db_path).get(norm, "")
    mine = evaluate_stock_mines(norm, name=name, db_path=db_path)
    rb = evaluate_holding_rebalance([norm], db_path=db_path)
    rb_item = (rb.get("items") or [{}])[0]
    news = _load_recent_news(norm, db_path=db_path, limit=12)

    facts = {
        "code": norm,
        "name": name or norm,
        "as_of": rb_item.get("as_of") or today,
        "latest_close": rb_item.get("latest_close") or mine.get("metrics", {}).get("last_close"),
        "risk_score": rb_item.get("risk_score"),
        "fade_blocked": rb_item.get("fade_blocked"),
        "m1_rank_pct": rb_item.get("m1_rank_pct"),
        "rebalance_action": rb_item.get("action_label"),
        "rebalance_triggers": rb_item.get("triggers") or [],
        "mine_severity": mine.get("severity"),
        "mine_reasons": mine.get("reasons") or [],
        "metrics": mine.get("metrics") or {},
        "recent_90d_news": news,
    }

    system_prompt = (
        "你是 Lumo Trade 的 A 股风控与研判简报助手。你只能严格依据用户提供的真实结构化数据与近90天公告标题进行分析，"
        "严禁编造任何未提供的财报数字、股价或公告。不要预测具体涨跌幅百分比。\n"
        "请只输出合法 JSON，字段必须严格包含：\n"
        '{"stance": "偏多跟踪|中性观望|偏空回避|高危排雷", '
        '"one_liner": "不超过28字的一句话核心定调", '
        '"three_points": ["第1句：当前位置与量价强弱", "第2句：财务/排雷与资金风险", "第3句：明确操作边界或观察条件"], '
        '"hidden_risks": ["从近90天新闻/公告或财务指标中发现的隐蔽风险，无则为空数组"], '
        '"catalysts": ["真实存在的正催化，无则为空数组"]}'
    )
    user_prompt = f"以下是该股的真实本地数据快照，请输出简洁直白的中文 JSON 研判简报：\n{json.dumps(facts, ensure_ascii=False)}"

    req = urllib.request.Request(
        f"{cfg['base_url']}/chat/completions",
        data=json.dumps({
            "model": cfg["model"],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.2,
            "max_tokens": 550,
            "response_format": {"type": "json_object"},
        }).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=cfg["timeout_sec"]) as resp:
            raw_resp = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:200]
        raise RuntimeError(f"DeepSeek 接口返回 HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"DeepSeek 请求失败: {exc}") from exc

    content = raw_resp["choices"][0]["message"]["content"]
    parsed = _extract_json_block(content)
    usage = raw_resp.get("usage") or {}
    now_iso = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")

    result = {
        "code": norm,
        "name": name or norm,
        "as_of": facts["as_of"],
        "model": raw_resp.get("model") or cfg["model"],
        "generated_at": now_iso,
        "cached": False,
        "stance": str(parsed.get("stance") or "中性观望"),
        "one_liner": str(parsed.get("one_liner") or "").strip(),
        "three_points": [str(x).strip() for x in (parsed.get("three_points") or []) if str(x).strip()][:3],
        "hidden_risks": [str(x).strip() for x in (parsed.get("hidden_risks") or []) if str(x).strip()][:4],
        "catalysts": [str(x).strip() for x in (parsed.get("catalysts") or []) if str(x).strip()][:3],
        "news_scanned_count": len(news),
        "usage_tokens": int(usage.get("total_tokens") or 0),
    }

    conn = sqlite3.connect(str(db_path), timeout=20.0)
    try:
        conn.executescript(_CACHE_SCHEMA_SQL)
        conn.execute(
            """
            INSERT OR REPLACE INTO ai_brief_cache (code, as_of_date, model, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (norm, today, cfg["model"], json.dumps(result, ensure_ascii=False), now_iso),
        )
        conn.commit()
    finally:
        conn.close()

    return result


def _call_deepseek_json(
    cfg: dict[str, Any],
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 600,
    *,
    temperature: float = 0.15,
) -> tuple[dict[str, Any], dict[str, Any]]:
    req = urllib.request.Request(
        f"{cfg['base_url']}/chat/completions",
        data=json.dumps({
            "model": cfg["model"],
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": float(temperature),
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {cfg['api_key']}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=cfg["timeout_sec"]) as resp:
            raw_resp = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:200]
        raise RuntimeError(f"DeepSeek 接口返回 HTTP {exc.code}: {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"DeepSeek 请求失败: {exc}") from exc
    parsed = _extract_json_block(raw_resp["choices"][0]["message"]["content"])
    return parsed, raw_resp


def classify_stock_news_events(
    code: str,
    *,
    force: bool = False,
    db_path: str | Path | None = None,
    config_path: str | Path = DEFAULT_LLM_CONFIG_PATH,
) -> dict[str, Any]:
    """Semantic classification of recent stock news into bullish/bearish/noise for Tactical Defense Cards."""
    _blocked_stock_research_ai()
    db_path = _resolve_db_path(db_path)
    norm = _normalize_code(code)
    if not norm or not norm.isdigit() or len(norm) != 6:
        raise ValueError("请输入 6 位有效 A 股代码")

    cfg = load_llm_config(config_path)
    if not cfg["configured"]:
        return {"code": norm, "configured": False, "bullish_events": [], "bearish_events": [], "noise_count": 0}

    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    conn = sqlite3.connect(str(db_path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_CACHE_SCHEMA_SQL)
        conn.commit()
        if not force:
            row = conn.execute(
                "SELECT payload_json FROM ai_news_events_cache WHERE code = ? AND as_of_date = ? AND model = ?",
                (norm, today, cfg["model"]),
            ).fetchone()
            if row:
                cached = json.loads(row["payload_json"])
                cached["cached"] = True
                return cached
    finally:
        conn.close()

    news = _load_recent_news(norm, db_path=db_path, limit=15)
    name = resolve_stock_names([norm], db_path=db_path).get(norm, norm)
    if not news:
        empty_res = {
            "code": norm,
            "name": name,
            "configured": True,
            "cached": False,
            "news_scanned_count": 0,
            "bullish_events": [],
            "bearish_events": [],
            "noise_count": 0,
            "usage_tokens": 0,
        }
        return empty_res

    system_prompt = (
        "你是 A 股公告与新闻语义分类器。严格根据输入的新闻标题列表，挑出真正有实质影响的【真利好】和【真利空/隐蔽风险】，"
        "过滤掉无实质意义的日常波动播报/泛行业水文。严禁编造输入中不存在的新闻。\n"
        "只输出合法 JSON：\n"
        '{"bullish_events": [{"date":"YYYY-MM-DD","summary":"不超过26字的利好要点"}], '
        '"bearish_events": [{"date":"YYYY-MM-DD","summary":"不超过26字的利空/风险要点"}], '
        '"noise_count": 0}'
    )
    user_prompt = f"股票：{name}({norm})。近90天真实资讯列表：\n{json.dumps(news, ensure_ascii=False)}"
    parsed, raw_resp = _call_deepseek_json(cfg, system_prompt, user_prompt, max_tokens=450)
    usage = raw_resp.get("usage") or {}
    now_iso = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")

    def _clean_ev(items: Any) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for it in (items or []):
            if isinstance(it, dict) and str(it.get("summary") or "").strip():
                out.append({
                    "date": str(it.get("date") or "")[:10],
                    "summary": str(it.get("summary") or "").strip()[:48],
                })
        return out[:3]

    bullish = _clean_ev(parsed.get("bullish_events"))
    bearish = _clean_ev(parsed.get("bearish_events"))
    noise_cnt = max(0, len(news) - len(bullish) - len(bearish))
    result = {
        "code": norm,
        "name": name,
        "configured": True,
        "cached": False,
        "model": raw_resp.get("model") or cfg["model"],
        "generated_at": now_iso,
        "news_scanned_count": len(news),
        "bullish_events": bullish,
        "bearish_events": bearish,
        "noise_count": noise_cnt,
        "usage_tokens": int(usage.get("total_tokens") or 0),
    }

    conn = sqlite3.connect(str(db_path), timeout=20.0)
    try:
        conn.executescript(_CACHE_SCHEMA_SQL)
        conn.execute(
            "INSERT OR REPLACE INTO ai_news_events_cache (code, as_of_date, model, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
            (norm, today, cfg["model"], json.dumps(result, ensure_ascii=False), now_iso),
        )
        conn.commit()
    finally:
        conn.close()
    return result


def generate_watchlist_daily_digest(
    watchlist_codes: list[str],
    *,
    force: bool = False,
    db_path: str | Path | None = None,
    config_path: str | Path = DEFAULT_LLM_CONFIG_PATH,
) -> dict[str, Any]:
    """Generate a compact post-market AI daily digest for the user's watchlist (focusing only on alerts & top leaders)."""
    _blocked_stock_research_ai()
    db_path = _resolve_db_path(db_path)
    cfg = load_llm_config(config_path)
    if not cfg["configured"]:
        raise RuntimeError("尚未配置大模型 API Key")

    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    conn = sqlite3.connect(str(db_path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(_CACHE_SCHEMA_SQL)
        conn.commit()
        if not force:
            row = conn.execute(
                "SELECT payload_json FROM ai_daily_digest_cache WHERE as_of_date = ? AND model = ?",
                (today, cfg["model"]),
            ).fetchone()
            if row:
                cached = json.loads(row["payload_json"])
                cached["cached"] = True
                return cached
    finally:
        conn.close()

    norm_codes = list(dict.fromkeys(_normalize_code(c) for c in watchlist_codes if _normalize_code(c)))
    if not norm_codes:
        raise ValueError("自选股列表为空，无法生成日报")

    rb = evaluate_holding_rebalance(norm_codes, db_path=db_path)
    items = rb.get("items") or []

    # Local zero-cost triage: pick top alerts (blocked/rebalance/warning/high-risk) + top-3 strongest M1.0 holdings
    alerts = [
        it for it in items
        if it.get("action") == "rebalance" or it.get("mine_blocked") or it.get("mine_severity") == "warning" or (it.get("risk_score") or 0) >= 60
    ]
    alerts.sort(key=lambda x: (not bool(x.get("mine_blocked")), -(x.get("risk_score") or 0), x.get("m1_rank_pct") if x.get("m1_rank_pct") is not None else 999))
    leaders = [
        it for it in items
        if it.get("action") == "hold" and not it.get("mine_blocked") and it.get("m1_rank_pct") is not None
    ]
    leaders.sort(key=lambda x: -(x.get("m1_rank_pct") or 0))

    focus_alerts = alerts[:5]
    focus_leaders = leaders[:3]
    compact_payload = {
        "date": today,
        "watchlist_total": len(norm_codes),
        "hold_count": rb.get("hold_count", 0),
        "rebalance_count": rb.get("rebalance_count", 0),
        "missing_count": rb.get("missing_count", 0),
        "focus_alerts": [
            {
                "code": x["code"], "name": x.get("name") or x["code"],
                "close": x.get("latest_close"), "risk": x.get("risk_score"),
                "m1_pct": x.get("m1_rank_pct"), "action": x.get("action_label"),
                "triggers": x.get("triggers") or [],
            }
            for x in focus_alerts
        ],
        "focus_leaders": [
            {
                "code": x["code"], "name": x.get("name") or x["code"],
                "close": x.get("latest_close"), "risk": x.get("risk_score"),
                "m1_pct": x.get("m1_rank_pct"),
            }
            for x in focus_leaders
        ],
    }

    system_prompt = (
        "你是 Lumo Trade 的盘后自选股巡检助手。严格基于用户提供的自选股体检统计与重点异动清单，写一份极简、直白、可执行的中文盘后日报。"
        "严禁编造未提供的股票或数字。\n"
        "只输出合法 JSON：\n"
        '{"headline":"不超过30字的今日自选总览",'
        '"avoid_list":[{"code":"6位代码","name":"名称","reason":"不超过26字的警惕/调仓原因"}],'
        '"watch_list":[{"code":"6位代码","name":"名称","reason":"不超过26字的强势/跟踪原因"}],'
        '"action_plan":["第1条简明操作建议","第2条简明风控建议"]}'
    )
    user_prompt = f"以下是今日自选股本地规则巡检汇总：\n{json.dumps(compact_payload, ensure_ascii=False)}"
    parsed, raw_resp = _call_deepseek_json(cfg, system_prompt, user_prompt, max_tokens=650)
    usage = raw_resp.get("usage") or {}
    now_iso = datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")

    result = {
        "as_of_date": today,
        "model": raw_resp.get("model") or cfg["model"],
        "generated_at": now_iso,
        "cached": False,
        "watchlist_total": len(norm_codes),
        "hold_count": rb.get("hold_count", 0),
        "rebalance_count": rb.get("rebalance_count", 0),
        "headline": str(parsed.get("headline") or "").strip(),
        "avoid_list": (parsed.get("avoid_list") or [])[:5],
        "watch_list": (parsed.get("watch_list") or [])[:3],
        "action_plan": [str(x).strip() for x in (parsed.get("action_plan") or []) if str(x).strip()][:3],
        "usage_tokens": int(usage.get("total_tokens") or 0),
    }

    conn = sqlite3.connect(str(db_path), timeout=20.0)
    try:
        conn.executescript(_CACHE_SCHEMA_SQL)
        conn.execute(
            "INSERT OR REPLACE INTO ai_daily_digest_cache (as_of_date, model, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (today, cfg["model"], json.dumps(result, ensure_ascii=False), now_iso),
        )
        conn.commit()
    finally:
        conn.close()
    return result

