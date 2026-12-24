"""Overnight / pre-market industry & overseas catalyst scanner mapped to user's watchlist via DeepSeek-V3."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any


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

    codes: list[str] = []
    wl_candidates = [
        Path("/data/user/data/watchlist.json"),
        Path("/data/user/config/watchlist.json"),
        Path(__file__).resolve().parent.parent / "data" / "watchlist.json",
    ]
    for p in wl_candidates:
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
    if not codes:
        return []
    name_map = resolve_stock_names(codes)
    return [(c, name_map.get(c, c)) for c in codes]


def scan_overnight_catalysts(*, force_refresh: bool = False) -> dict[str, Any]:
    """Scan Jin10 flash news and map industry/overseas catalysts to user's watchlist via DeepSeek-V3."""
    today = datetime.now().strftime("%Y-%m-%d")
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
                    payload["cached"] = True
                    return payload
                except Exception:
                    pass

        news = fetch_jin10_flash_news(limit=25)
        watchlist = _load_watchlist_pairs()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        if not news:
            return {
                "success": False,
                "trade_date": today,
                "updated_at": now_str,
                "news_count": 0,
                "watchlist_count": len(watchlist),
                "matches": [],
                "market_headline": "暂未拉取到最新快讯。",
                "cached": False,
            }

        from analysis.ai_brief_service import _call_deepseek_json, load_llm_config
        cfg = load_llm_config()

        wl_text = "、".join(f"{name}({code})" for code, name in watchlist[:40])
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
            '    {"code": "6位代码", "name": "股票简称", "impact": "利好"或"利空"或"中性观察", '
            '"catalyst": "简短新闻催化点(<=25字)", "logic": "产业链映射逻辑(<=35字)", "time": "快讯时间"}\n'
            "  ]\n"
            "}\n"
            "matches 最多返回 6 条最相关的记录；若无明确关联则返回空数组 []。"
        )

        llm_res, _usage = _call_deepseek_json(cfg, system_prompt, user_prompt, max_tokens=800)
        matches = llm_res.get("matches") if isinstance(llm_res, dict) and isinstance(llm_res.get("matches"), list) else []
        market_headline = str((llm_res or {}).get("market_headline") or "已扫描最新财经快讯。")

        clean_matches = []
        valid_codes = {c for c, _ in watchlist}
        for m in matches[:6]:
            if not isinstance(m, dict):
                continue
            code = str(m.get("code") or "").strip()
            if valid_codes and code not in valid_codes:
                continue
            clean_matches.append({
                "code": code,
                "name": str(m.get("name") or code).strip(),
                "impact": str(m.get("impact") or "中性观察").strip(),
                "catalyst": str(m.get("catalyst") or "").strip(),
                "logic": str(m.get("logic") or "").strip(),
                "time": str(m.get("time") or "").strip(),
            })

        payload = {
            "success": True,
            "trade_date": today,
            "updated_at": now_str,
            "news_count": len(news),
            "watchlist_count": len(watchlist),
            "market_headline": market_headline,
            "matches": clean_matches,
            "cached": False,
        }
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
            (today, now_str, len(news), len(watchlist), json.dumps(payload, ensure_ascii=False)),
        )
        conn.commit()
        return payload
    finally:
        conn.close()
