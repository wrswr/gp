"""Backfill recent Eastmoney issuer notices into the existing news cache.

The source is explicitly labeled as an aggregator. Notice dates are date-only,
and the records are not upgraded to verified positive evidence by this import.
The query is limited to the 45-day review window ending before 2026-11-20 close.
"""
from __future__ import annotations

import csv
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TARGETS = ROOT / "runtime/results/data_audit/mainboard_review_data_gaps_20261122.csv"
DB_PATH = ROOT / "runtime/data/lumo_data.sqlite"
LOG_PATH = ROOT / "runtime/results/data_audit/eastmoney_review_notice_backfill_20261122.jsonl"
SOURCE_LABEL = "东方财富公告 API（个股代码匹配；日期精度为日）"
START_DATE = "2026-10-06"
END_DATE = "2026-11-19"
PAGE_SIZE = 100
PAGE_LIMIT_PER_CHUNK = 2
CHUNK_SIZE = 200
MAX_NEW_NOTICES_PER_CODE = 5
MIN_SECONDS_BETWEEN_REQUESTS = 10.1  # keep Eastmoney traffic at or below 6/min
API_URL = "http://np-anotice-stock.eastmoney.com/api/security/ann"


def _append_log(payload: dict) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


def _codes() -> list[str]:
    with TARGETS.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        result = list(dict.fromkeys(str(row.get("code") or "").strip() for row in rows))
    result = [code for code in result if len(code) == 6 and code.isdigit()]
    if len(result) != 3052:
        raise RuntimeError(f"expected 3052 current-universe codes, got {len(result)}")
    return result


def _parse_date(value: object) -> str:
    text = str(value or "").strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return ""


def _fetch_page(session: requests.Session, codes: list[str], page: int) -> dict:
    params = {
        "sr": "-1",
        "page_size": str(PAGE_SIZE),
        "page_index": str(page),
        "ann_type": "SHA,SZA",
        "client_source": "web",
        "stock_list": ",".join(codes),
        "begin_time": START_DATE,
        "end_time": END_DATE,
    }
    response = session.get(API_URL, params=params, timeout=20)
    response.raise_for_status()
    body = response.json()
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        raise ValueError("eastmoney_notice_response_schema_invalid")
    return data


def main() -> int:
    expected_db = DB_PATH.resolve()
    configured_db = Path(os.environ.get("KRONOS_SQLITE_PATH", expected_db)).resolve()
    if configured_db != expected_db:
        raise RuntimeError(f"refusing unexpected database path: {configured_db}")
    os.environ["KRONOS_SQLITE_PATH"] = str(expected_db)
    os.environ["KRONOS_CONFIG_DIR"] = str((ROOT / "runtime/config").resolve())

    from data_store.source_rights_gate import require_source_rights

    require_source_rights("eastmoney", "news", "current_review", frequency="snapshot")
    require_source_rights("eastmoney", "news", "historical_research", frequency="snapshot")

    from data_store import stock_related_news_repo
    from data_store.connection import get_conn
    from data_store.public_news_adapter import _stable_hash
    from data_store.stock_universe import is_st_security_name

    conn = get_conn()
    actual_db = Path(next(row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main")).resolve()
    if actual_db != expected_db:
        raise RuntimeError(f"refusing to write outside live app database: {actual_db}")

    all_codes = _codes()
    chunks = [all_codes[i:i + CHUNK_SIZE] for i in range(0, len(all_codes), CHUNK_SIZE)]
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://data.eastmoney.com/",
        "Accept": "application/json, text/plain, */*",
    })

    request_count = 0
    row_attempts = 0
    accepted_rows = 0
    unique_codes_written: set[str] = set()
    started = time.monotonic()
    last_request_at = 0.0

    for chunk_index, chunk in enumerate(chunks, start=1):
        counts: dict[str, int] = defaultdict(int)
        seen_by_code: dict[str, set[str]] = defaultdict(set)
        page_counts = []
        for page in range(1, PAGE_LIMIT_PER_CHUNK + 1):
            wait = MIN_SECONDS_BETWEEN_REQUESTS - (time.monotonic() - last_request_at)
            if request_count and wait > 0:
                time.sleep(wait)
            captured_at = datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")
            try:
                data = _fetch_page(session, chunk, page)
                request_count += 1
                last_request_at = time.monotonic()
            except Exception as exc:  # noqa: BLE001
                request_count += 1
                last_request_at = time.monotonic()
                _append_log({
                    "chunk": chunk_index, "page": page, "status": "error",
                    "error": f"{type(exc).__name__}: {exc}", "captured_at": captured_at,
                })
                break

            requested = set(chunk)
            grouped: dict[str, list[dict]] = defaultdict(list)
            for raw in data.get("list", []):
                if not isinstance(raw, dict):
                    continue
                title = str(raw.get("title") or "").strip()
                article_code = str(raw.get("art_code") or "").strip()
                published = _parse_date(raw.get("notice_date"))
                if (len(title) < 5 or any(mark in title for mark in ("演示数据", "模拟新闻", "示例公告"))
                        or "\ufffd" in title or not article_code or not published
                        or not START_DATE <= published <= END_DATE):
                    continue
                for issuer in raw.get("codes") or []:
                    if not isinstance(issuer, dict):
                        continue
                    code = str(issuer.get("stock_code") or "").strip()
                    name = str(issuer.get("short_name") or "").strip()
                    if (code not in requested or is_st_security_name(name)
                            or article_code in seen_by_code[code]
                            or counts[code] >= MAX_NEW_NOTICES_PER_CODE):
                        continue
                    seen_by_code[code].add(article_code)
                    url = f"https://data.eastmoney.com/notices/detail/{code}/{article_code}.html"
                    item = {
                        "title": title,
                        "url": url,
                        "source": SOURCE_LABEL,
                        "published_at": published,
                        "published_at_status": "reported_date_only",
                        "tier": "direct",
                        "relation_reason": "announcement:eastmoney_api_stock_code_match; publication_time=notice_date_only",
                        "sentiment": None,
                        "content_hash": _stable_hash(title, published, "announcement", url),
                    }
                    grouped[code].append(item)
                    counts[code] += 1

            written_this_page = 0
            for code, items in grouped.items():
                written_this_page += stock_related_news_repo.merge_for_code(code, items, captured_at)
                unique_codes_written.add(code)
            row_attempts += sum(len(items) for items in grouped.values())
            accepted_rows += written_this_page
            page_counts.append({
                "page": page, "returned": len(data.get("list", [])),
                "codes_with_new_rows": len(grouped), "rows_attempted": sum(len(v) for v in grouped.values()),
                "stored_attempts": written_this_page, "total_hits": data.get("total_hits"),
            })
            _append_log({
                "chunk": chunk_index, "chunk_count": len(chunks), "page": page,
                "status": "ok", "captured_at": captured_at, **page_counts[-1],
            })
            print(json.dumps({"chunk": chunk_index, "chunks": len(chunks), **page_counts[-1]}, ensure_ascii=False), flush=True)
            if len(data.get("list", [])) < PAGE_SIZE:
                break

    start_iso = START_DATE
    end_iso = END_DATE
    source_coverage = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT code) FROM stock_related_news "
        "WHERE source LIKE ? AND published_at >= ? AND published_at <= ?",
        ("%东方财富公告 API%", start_iso, end_iso),
    ).fetchone()
    summary = {
        "status": "finished_with_recorded_gaps",
        "source": "eastmoney",
        "database": str(actual_db),
        "codes_in_scope": len(all_codes),
        "chunks": len(chunks),
        "pages_per_chunk_max": PAGE_LIMIT_PER_CHUNK,
        "requests": request_count,
        "attempted_rows": row_attempts,
        "unique_codes_with_rows_this_run": len(unique_codes_written),
        "db_source_rows_45d": int(source_coverage[0]),
        "db_source_codes_45d": int(source_coverage[1]),
        "date_start_inclusive": START_DATE,
        "date_end_inclusive": END_DATE,
        "time_precision": "notice_date_only; do not use for same-day intraday backtest cutoffs",
        "accepted_rows_repo_upsert_attempts": accepted_rows,
        "elapsed_seconds": round(time.monotonic() - started, 1),
        "log": str(LOG_PATH),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    _append_log({"summary": summary, "captured_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
