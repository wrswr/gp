"""Cache-first financial statement display. Legacy cache is not PIT evidence."""
from datetime import datetime, time
import json
from zoneinfo import ZoneInfo

from data_store.stock_universe import normalize_stock_code, current_stock_universe_rejection
from data_store.connection import readonly_conn

TYPES = ("balance", "income", "cashflow")


def _empty():
    return {kind: [] for kind in TYPES}


def _read(code):
    from data_store.source_rights_gate import check_source_rights
    result = _empty()
    sources = set()
    blocked = {}
    with readonly_conn() as conn:
        if conn is None:
            return result, sources, blocked
        rows = conn.execute("""SELECT statement_type,report_date,period,source,currency,items_json
            FROM financial_statement WHERE code=? ORDER BY report_date DESC""", (code,)).fetchall()
    for kind, day, period, source, currency, body in rows:
        if kind not in result:
            continue
        provider = {"akshare": "eastmoney", "tushare": "tushare"}.get(source, source)
        if not provider:
            blocked["unknown_source"] = "source_missing"
            continue
        decision = check_source_rights(provider, "financial_statements", "display_history", frequency="report")
        if not decision.allowed:
            blocked[str(provider)] = decision.reason_code
            continue
        try:
            items = json.loads(body or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(items, dict) or not items:
            continue
        result[kind].append(dict(report_date=day, period=period, source=source,
                                 currency=currency, items=items, pit_status="unverified_legacy_cache"))
        sources.add(source)
    return result, sources, blocked


def stock_financial_statements(code, *, force_refresh=False, now=None):
    code = normalize_stock_code(code)
    if not code or current_stock_universe_rejection(code):
        return {"error": "无效或不在当前股票范围内的代码", "statements": _empty(), "cached": False}
    try:
        statements, sources, blocked_sources = _read(code)
    except Exception as exc:
        return {"statements": _empty(), "cached": False, "pit_status": "unavailable",
                "error": "financial_cache_read_failed", "reason": type(exc).__name__}
    out = {"statements": statements, "source": next(iter(sources)) if len(sources) == 1 else None,
           "cached": bool(sources), "as_of": max(
               (r["report_date"] for rows in statements.values() for r in rows), default=None),
           "pit_status": "unverified_legacy_cache" if sources else "unavailable",
           "display_blocked_sources": blocked_sources}
    if not force_refresh:
        return out
    from data_store.official_calendar import latest_completed_session
    from data_store.source_rights_gate import check_source_rights
    local = (now or datetime.now(ZoneInfo("Asia/Shanghai"))).astimezone(ZoneInfo("Asia/Shanghai"))
    if local.time().replace(tzinfo=None) < time(15, 5) or latest_completed_session(local) != local.date().isoformat():
        out["refresh"] = {"status": "blocked", "reason": "requires_completed_session"}
        return out
    # The existing provider's fallback can use paid sources. Restrict this path
    # to the independently authorized Eastmoney adapter.
    decision = check_source_rights("eastmoney", "financial_statements", "current_review", frequency="report")
    if not decision.allowed:
        out["refresh"] = {"status": "blocked", "reason": decision.reason_code}
        return out

    from analysis import financial_statements_provider as provider
    from data_store.financial_statements_repo import save_statements

    details = {kind: {"status": "not_received", "written_count": 0,
                      "visible_written_count": 0, "cached_before": len(statements[kind])}
               for kind in TYPES}
    try:
        data = provider._fetch_em_recent(code, limit=8) or {}
    except Exception as exc:
        data = {}
        for item in details.values():
            item["primary_error"] = type(exc).__name__
    def valid_rows(rows):
        return [r for r in (rows or []) if isinstance(r, dict)
                and str(r.get("report_date") or "").strip()
                and isinstance(r.get("items"), dict) and r["items"]]
    data = {kind: valid_rows(data.get(kind)) for kind in TYPES}
    if any(not data[kind] for kind in TYPES):
        try:
            fallback = provider._fetch_em(code) or {}
        except Exception as exc:
            fallback = {}
            for kind in TYPES:
                if not data.get(kind):
                    details[kind]["fallback_error"] = type(exc).__name__
        data = {kind: data[kind] or valid_rows(fallback.get(kind)) for kind in TYPES}
    saved = {}
    for kind in TYPES:
        rows = [r for r in (data.get(kind) or []) if isinstance(r, dict)
                and str(r.get("report_date") or "").strip()
                and isinstance(r.get("items"), dict) and r["items"]]
        if not rows:
            continue
        try:
            count = save_statements(code, kind, rows, source="akshare")
            details[kind]["written_count"] = count
            if count > 0:
                saved[kind] = rows
                details[kind]["status"] = "awaiting_readback"
            else:
                details[kind]["status"] = "no_valid_rows_written"
        except Exception as exc:
            details[kind].update(status="write_error", reason=type(exc).__name__)
    try:
        statements, sources, blocked_sources = _read(code)
    except Exception as exc:
        # Preserve the previously readable cache; it is not a new refresh.
        for kind in saved:
            details[kind].update(status="readback_error", reason=type(exc).__name__)
    for kind, rows in saved.items():
        if details[kind]["status"] == "readback_error":
            continue
        # An older cache row must not count as a successful refresh.
        visible = {(r["report_date"], json.dumps(r["items"], sort_keys=True, ensure_ascii=False))
                   for r in statements[kind] if r["source"] == "akshare"}
        matches = {(str(r["report_date"]).strip(), json.dumps(r["items"], sort_keys=True, ensure_ascii=False))
                   for r in rows} & visible
        details[kind]["visible_written_count"] = len(matches)
        details[kind]["status"] = "available" if matches else "not_visible_after_write"
    completed = sum(d["status"] == "available" for d in details.values())
    status = "completed" if completed == len(TYPES) else "partial" if completed else "failed"
    out.update(display_blocked_sources=blocked_sources, statements=statements, source=next(iter(sources)) if len(sources) == 1 else None,
               cached=bool(sources), as_of=max((r["report_date"] for rows in statements.values()
                                               for r in rows), default=None),
               pit_status="unverified_legacy_cache" if sources else "unavailable",
               refresh={"status": status, "tables": details})
    return out
