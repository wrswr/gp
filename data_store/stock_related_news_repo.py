"""个股关联新闻缓存：每次刷新整体替换该 code 的记录（缓存优先+按需刷新）。"""
from __future__ import annotations

import hashlib
import json
import re
import datetime as _dt
from typing import Any, Dict, List

from data_store.connection import get_conn

_TIER_ORDER = {"direct": 0, "board": 1, "peer": 2, "theme": 3, "orbit": 4}
_VALID_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")
_INVALID_SOURCE_RE = re.compile(r"^(unknown|unavailable|none|nan|n/a)$", re.IGNORECASE)


def _clean_source_chain(raw: Any) -> str:
    parts = [
        p.strip() for p in str(raw or "").split("/")
        if p.strip() and not _INVALID_SOURCE_RE.match(p.strip())
    ]
    return " / ".join(dict.fromkeys(parts))


def is_clean_news_item(item: Dict[str, Any]) -> bool:
    """Reject undated, URL-less, empty-title, or unknown-source clutter before DB persistence."""
    if not isinstance(item, dict):
        return False
    title = str(item.get("title") or "").strip()
    url = str(item.get("url") or "").strip()
    published_at = str(item.get("published_at") or "").strip()
    source = _clean_source_chain(item.get("source"))
    if not title or not source:
        return False
    if not (url.startswith("http://") or url.startswith("https://")):
        return False
    if not _VALID_DATE_RE.match(published_at):
        return False
    return True


def _parse_fetch_time(value: Any) -> _dt.datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parsed = _dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.astimezone()
        return parsed.astimezone(_dt.timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _received_time(item: Dict[str, Any], fallback: str) -> str | None:
    """Normalize an explicit aware receipt time; never invent a zone for naive values."""
    raw = item.get("received_at") if item.get("received_at") not in (None, "") else fallback
    try:
        value = _dt.datetime.fromisoformat(str(raw or "").strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None
    if value.tzinfo is None:
        return None
    return value.astimezone(_dt.timezone.utc).isoformat()


def _source_metadata(item: Dict[str, Any]) -> str | None:
    raw_metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    value = {
        "source_ids": [str(source).strip() for source in item.get("source_ids", [])
                       if str(source).strip()]
        if isinstance(item.get("source_ids"), (list, tuple, set)) else [],
        "event_type": str(item.get("event_type") or "").strip() or None,
        "event_category": str(item.get("event_category") or "").strip() or None,
        "published_at_status": str(item.get("published_at_status") or "").strip() or None,
        "metadata": raw_metadata,
        "source_metadata_by_id": item.get("source_metadata_by_id")
        if isinstance(item.get("source_metadata_by_id"), dict) else {},
    }
    if not any((value["source_ids"], value["event_type"], value["event_category"],
                value["published_at_status"], raw_metadata)):
        return None
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _merge_source_metadata(existing_json: str | None, incoming_json: str | None) -> str | None:
    if not existing_json:
        return incoming_json
    if not incoming_json:
        return existing_json
    try:
        previous = json.loads(existing_json)
        current = json.loads(incoming_json)
    except (TypeError, ValueError):
        return incoming_json
    if not isinstance(previous, dict) or not isinstance(current, dict):
        return incoming_json
    previous_sources = previous.get("source_ids") if isinstance(previous.get("source_ids"), list) else []
    current_sources = current.get("source_ids") if isinstance(current.get("source_ids"), list) else []
    merged = dict(previous)
    merged["source_ids"] = list(dict.fromkeys([*previous_sources, *current_sources]))
    previous_by_source = previous.get("source_metadata_by_id") if isinstance(previous.get("source_metadata_by_id"), dict) else {}
    current_by_source = current.get("source_metadata_by_id") if isinstance(current.get("source_metadata_by_id"), dict) else {}

    def merge_provider_metadata(old: Any, new: Any) -> dict:
        old = old if isinstance(old, dict) else {}
        new = new if isinstance(new, dict) else {}
        result = dict(old)
        result.update({key: value for key, value in new.items() if value not in (None, "")})
        try:
            body_text_chars = int(old.get("body_text_chars") or 0)
        except (TypeError, ValueError, OverflowError):
            body_text_chars = 0
        old_pdf_verified = (
            old.get("body_status") == "extracted"
            and bool(re.fullmatch(r"[0-9a-fA-F]{64}", str(old.get("body_text_sha256") or "")))
            and body_text_chars >= 120
            and bool(old.get("issuer_stock_code"))
            and bool(old.get("official_url") or old.get("url"))
        )
        if old_pdf_verified and new.get("body_status") not in (None, "", "extracted"):
            # A failed retry cannot invalidate an already verified immutable
            # disclosure PDF whose extracted text remains stored. Keep the
            # original proof fields and expose the latest attempt separately.
            for key in (
                "body_status", "body_bytes", "body_text_sha256", "body_text_chars",
                "issuer_stock_code", "official_url", "url", "title", "publisher",
            ):
                if old.get(key) not in (None, ""):
                    result[key] = old[key]
            result["latest_attempt_body_status"] = new.get("body_status")
            if new.get("captured_at"):
                result["latest_attempt_at"] = new["captured_at"]
        return result

    merged_by_source = dict(previous_by_source)
    for source_id, value in current_by_source.items():
        merged_by_source[source_id] = merge_provider_metadata(previous_by_source.get(source_id), value)
    merged["source_metadata_by_id"] = merged_by_source
    for key in ("event_type", "event_category", "published_at_status"):
        if current.get(key):
            merged[key] = current[key]
    merged["metadata"] = merge_provider_metadata(previous.get("metadata"), current.get("metadata"))
    return json.dumps(merged, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def replace_for_code(code: str, items: List[Dict[str, Any]], fetched_at: str) -> int:
    """Deprecated compatibility name; merge without deleting earlier disclosures."""
    return merge_for_code(code, items, fetched_at)



def merge_for_code(code: str, items: List[Dict[str, Any]], fetched_at: str) -> int:
    """Append new messages and merge duplicate-source provenance; never erase history."""
    conn = get_conn()
    conn.execute("BEGIN")
    written = 0
    try:
        for item in items or []:
            if not is_clean_news_item(item):
                continue
            title = str(item.get("title") or "").strip()
            content_hash = str(item.get("content_hash") or "").strip()
            if not title or not content_hash:
                continue
            existing = conn.execute(
                "SELECT source, source_excerpt, source_excerpt_kind, source_metadata_json FROM stock_related_news WHERE code=? AND content_hash=?",
                (code, content_hash),
            ).fetchone()
            previous_source = _clean_source_chain(existing[0]) if existing else ""
            new_source = _clean_source_chain(item.get("source"))
            source = _clean_source_chain(" / ".join(value for value in (previous_source, new_source) if value))
            metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
            source_excerpt = str(item.get("source_excerpt") or item.get("summary") or "").strip()[:4000] or None
            source_excerpt_kind = str(item.get("source_excerpt_kind") or "").strip() or None
            source_metadata_json = _merge_source_metadata(
                existing[3] if existing else None, _source_metadata(item)
            )
            received_at = _received_time(item, fetched_at)
            reason = str(item.get("relation_reason") or "")
            publication_status = str(item.get("published_at_status") or "missing")
            reason = f"{reason}; publication_time={publication_status}" if reason else f"publication_time={publication_status}"
            conn.execute(
                """INSERT INTO stock_related_news
                   (code,tier,title,url,source,published_at,relation_reason,sentiment,content_hash,fetched_at,
                    source_excerpt,source_excerpt_kind,source_metadata_json,first_received_at,last_received_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(code,content_hash) DO UPDATE SET
                     tier=CASE WHEN excluded.tier='direct' THEN excluded.tier ELSE stock_related_news.tier END,
                     url=COALESCE(stock_related_news.url,excluded.url),
                     source=excluded.source,
                     published_at=COALESCE(stock_related_news.published_at,excluded.published_at),
                     relation_reason=COALESCE(excluded.relation_reason,stock_related_news.relation_reason),
                     sentiment=COALESCE(stock_related_news.sentiment,excluded.sentiment),
                     source_excerpt=CASE
                       WHEN excluded.source_excerpt_kind='cninfo_pdf_text' THEN excluded.source_excerpt
                       WHEN excluded.source_excerpt_kind='eastmoney_search_excerpt_unverified'
                            AND COALESCE(stock_related_news.source_excerpt_kind,'')<>'cninfo_pdf_text'
                         THEN excluded.source_excerpt
                       ELSE COALESCE(stock_related_news.source_excerpt,excluded.source_excerpt) END,
                     source_excerpt_kind=CASE
                       WHEN excluded.source_excerpt_kind='cninfo_pdf_text' THEN excluded.source_excerpt_kind
                       WHEN excluded.source_excerpt_kind='eastmoney_search_excerpt_unverified'
                            AND COALESCE(stock_related_news.source_excerpt_kind,'')<>'cninfo_pdf_text'
                         THEN excluded.source_excerpt_kind
                       ELSE COALESCE(stock_related_news.source_excerpt_kind,excluded.source_excerpt_kind) END,
                     source_metadata_json=COALESCE(excluded.source_metadata_json,stock_related_news.source_metadata_json),
                     last_received_at=CASE
                       WHEN excluded.last_received_at IS NULL THEN stock_related_news.last_received_at
                       WHEN stock_related_news.last_received_at IS NULL THEN excluded.last_received_at
                       WHEN julianday(excluded.last_received_at)>=julianday(stock_related_news.last_received_at)
                         THEN excluded.last_received_at
                       ELSE stock_related_news.last_received_at END,
                     fetched_at=CASE
                       WHEN julianday(excluded.fetched_at)>=julianday(stock_related_news.fetched_at)
                         THEN excluded.fetched_at
                       ELSE stock_related_news.fetched_at END""",
                (code,item.get("tier") or "direct",title,item.get("url"),source,item.get("published_at"),
                 reason,item.get("sentiment"),content_hash,fetched_at,
                 source_excerpt,source_excerpt_kind,source_metadata_json,received_at,received_at),
            )
            _archive_news_input_version(conn, code, content_hash, item, received_at)
            written += 1
        conn.execute("COMMIT")
        return written
    except Exception:
        conn.execute("ROLLBACK")
        raise


def _archive_news_input_version(
    conn, code: str, event_id: str, incoming: Dict[str, Any], received_at: str | None,
) -> None:
    """Archive this observed payload only; never snapshot fields merged from later receipts."""
    reason = str(incoming.get("relation_reason") or "")
    publication_status = str(incoming.get("published_at_status") or "missing")
    reason = f"{reason}; publication_time={publication_status}" if reason else f"publication_time={publication_status}"
    payload = {
        "code": code,
        "content_hash": event_id,
        "tier": incoming.get("tier") or "direct",
        "title": str(incoming.get("title") or "").strip(),
        "url": incoming.get("url"),
        "source": _clean_source_chain(incoming.get("source")),
        "published_at": incoming.get("published_at"),
        "relation_reason": reason,
        "sentiment": incoming.get("sentiment"),
        "source_excerpt": str(incoming.get("source_excerpt") or incoming.get("summary") or "").strip()[:4000] or None,
        "source_excerpt_kind": str(incoming.get("source_excerpt_kind") or "").strip() or None,
        "source_metadata_json": _source_metadata(incoming),
    }
    item_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(item_json.encode("utf-8")).hexdigest()
    conn.execute(
        """INSERT INTO stock_related_news_version
           (code,event_id,version_sha256,item_json,first_received_at,last_received_at)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(code,event_id,version_sha256) DO UPDATE SET
             first_received_at=COALESCE(stock_related_news_version.first_received_at,
                                        excluded.first_received_at),
             last_received_at=CASE
               WHEN excluded.last_received_at IS NULL THEN stock_related_news_version.last_received_at
               WHEN stock_related_news_version.last_received_at IS NULL THEN excluded.last_received_at
               WHEN julianday(excluded.last_received_at)>=julianday(stock_related_news_version.last_received_at)
                 THEN excluded.last_received_at
               ELSE stock_related_news_version.last_received_at END""",
        (code, event_id, digest, item_json, received_at, received_at),
    )


def _merge_pit_news_version(previous: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild only evidence observed by the requested cutoff, in receipt-time order."""
    merged = dict(previous)
    old_source = str(merged.get("source") or "")
    new_source = str(incoming.get("source") or "")
    merged["source"] = _clean_source_chain(" / ".join(v for v in (old_source, new_source) if v))
    merged["source_metadata_json"] = _merge_source_metadata(
        merged.get("source_metadata_json"), incoming.get("source_metadata_json")
    )
    current_kind = merged.get("source_excerpt_kind")
    incoming_kind = incoming.get("source_excerpt_kind")
    if incoming_kind == "cninfo_pdf_text":
        merged["source_excerpt"] = incoming.get("source_excerpt")
        merged["source_excerpt_kind"] = incoming_kind
    elif incoming_kind == "eastmoney_search_excerpt_unverified" and current_kind != "cninfo_pdf_text":
        merged["source_excerpt"] = incoming.get("source_excerpt")
        merged["source_excerpt_kind"] = incoming_kind
    elif not current_kind and incoming_kind:
        merged["source_excerpt"] = incoming.get("source_excerpt")
        merged["source_excerpt_kind"] = incoming_kind
    if incoming.get("tier") == "direct":
        merged["tier"] = "direct"
    for key in ("url", "published_at", "relation_reason", "sentiment"):
        if incoming.get(key) not in (None, ""):
            if key in {"url", "published_at", "sentiment"}:
                merged[key] = merged.get(key) or incoming[key]
            else:
                merged[key] = incoming[key]
    merged["available_at"] = incoming.get("available_at") or merged.get("available_at")
    return merged


def latest_for_code(code: str, *, received_at_cutoff: str | None = None,
                    conn=None) -> Dict[str, Any]:
    """Read latest events or a strict receipt-time snapshot when a cutoff is supplied.

    Historical reads use immutable event/evidence versions. Legacy canonical rows
    and versions without a timezone-aware receipt time are intentionally excluded.
    """
    conn = conn if conn is not None else get_conn()
    if received_at_cutoff is None:
        rows = conn.execute(
            "SELECT * FROM stock_related_news WHERE code=? ", (code,)
        ).fetchall()
        if not rows:
            return {"items": [], "fetched_at": None}
        items = [dict(r) for r in rows]
        items.sort(key=lambda r: _TIER_ORDER.get(r.get("tier"), 9))
        latest_fetch = max(
            (item.get("fetched_at") for item in items
             if _parse_fetch_time(item.get("fetched_at")) is not None),
            key=lambda value: _parse_fetch_time(value),
            default=None,
        )
        return {"items": items, "fetched_at": latest_fetch}

    normalized_cutoff = _received_time({"received_at": received_at_cutoff}, "")
    if normalized_cutoff is None:
        return {
            "items": [], "fetched_at": None, "as_of_cutoff": None,
            "pit_status": "blocked_invalid_cutoff", "ambiguous_event_ids": [],
        }
    cutoff_dt = _dt.datetime.fromisoformat(normalized_cutoff)
    table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_related_news_version'"
    ).fetchone()
    if not table:
        return {
            "items": [], "fetched_at": None, "as_of_cutoff": normalized_cutoff,
            "pit_status": "blocked_version_archive_missing", "ambiguous_event_ids": [],
        }
    rows = conn.execute(
        """SELECT event_id,version_sha256,item_json,first_received_at,last_received_at
           FROM stock_related_news_version WHERE code=?""",
        (code,),
    ).fetchall()
    eligible: dict[str, list[dict[str, Any]]] = {}
    unknown_count = 0
    invalid_version_count = 0
    for raw in rows:
        row = dict(raw)
        received = _received_time({"received_at": row.get("first_received_at")}, "")
        if received is None:
            unknown_count += 1
            continue
        received_dt = _dt.datetime.fromisoformat(received)
        if received_dt > cutoff_dt:
            continue
        raw_item_json = str(row.get("item_json") or "")
        if hashlib.sha256(raw_item_json.encode("utf-8")).hexdigest() != row.get("version_sha256"):
            invalid_version_count += 1
            continue
        try:
            item = json.loads(raw_item_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(item, dict) or item.get("content_hash") != row["event_id"]:
            continue
        item["available_at"] = received
        eligible.setdefault(row["event_id"], []).append({
            "received_at": received_dt, "sha256": row["version_sha256"], "item": item,
        })

    selected: list[dict[str, Any]] = []
    ambiguous: list[str] = []
    for event_id, versions in eligible.items():
        versions.sort(key=lambda version: (version["received_at"], version["sha256"]))
        body_versions_by_time: dict[_dt.datetime, set[str]] = {}
        for version in versions:
            item = version["item"]
            if item.get("source_excerpt_kind") == "cninfo_pdf_text" and item.get("source_excerpt"):
                body_versions_by_time.setdefault(version["received_at"], set()).add(
                    hashlib.sha256(item["source_excerpt"].encode("utf-8")).hexdigest()
                )
        if any(len(digests) > 1 for digests in body_versions_by_time.values()):
            ambiguous.append(event_id)
            continue
        current = dict(versions[0]["item"])
        for version in versions[1:]:
            current = _merge_pit_news_version(current, version["item"])
        selected.append(current)
    selected.sort(key=lambda item: _TIER_ORDER.get(item.get("tier"), 9))
    fetched_at = max(
        (item["available_at"] for item in selected),
        key=lambda value: _dt.datetime.fromisoformat(value),
        default=None,
    )
    pit_status = "available" if selected else "empty_no_verified_pre_cutoff_version"
    if invalid_version_count:
        pit_status = "partial_integrity_failure" if selected else "blocked_invalid_version_archive"
    elif ambiguous:
        pit_status = "partial_ambiguous_event_versions" if selected else "blocked_ambiguous_event_versions"
    return {
        "items": selected, "fetched_at": fetched_at,
        "as_of_cutoff": normalized_cutoff,
        "pit_status": pit_status,
        "unknown_received_version_count": unknown_count,
        "invalid_version_count": invalid_version_count,
        "ambiguous_event_ids": sorted(ambiguous),
    }


def record_acquisition_for_code(
    code: str,
    *,
    started_at: str,
    completed_at: str,
    requested_as_of: str | None,
    status: str,
    provider_status: str | None,
    record_count: int,
    written_count: int,
    source_status: Dict[str, Any] | None = None,
    source_errors: Dict[str, Any] | None = None,
    excluded_by_validity: Dict[str, Any] | None = None,
    error: str | None = None,
) -> int:
    """Persist one completed adapter attempt, including empty and failed sources."""
    conn = get_conn()
    cursor = conn.execute(
        """INSERT INTO stock_related_news_acquisition
           (code,requested_as_of,started_at,completed_at,status,provider_status,
            record_count,written_count,source_status_json,source_errors_json,
            excluded_by_validity_json,error)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            str(code), requested_as_of, started_at, completed_at, status,
            provider_status, max(0, int(record_count or 0)), max(0, int(written_count or 0)),
            json.dumps(source_status or {}, ensure_ascii=False, sort_keys=True),
            json.dumps(source_errors or {}, ensure_ascii=False, sort_keys=True),
            json.dumps(excluded_by_validity or {}, ensure_ascii=False, sort_keys=True),
            str(error)[:1000] if error else None,
        ),
    )
    return int(cursor.lastrowid)


def latest_acquisition_for_code(code: str) -> Dict[str, Any] | None:
    """Return the most recent completed acquisition attempt for a stock."""
    conn = get_conn()
    row = conn.execute(
        """SELECT id,code,requested_as_of,started_at,completed_at,status,
                  provider_status,record_count,written_count,source_status_json,
                  source_errors_json,excluded_by_validity_json,error
           FROM stock_related_news_acquisition
           WHERE code=? ORDER BY id DESC LIMIT 1""",
        (str(code),),
    ).fetchone()
    if not row:
        return None
    result = dict(row)
    for column, target in (
        ("source_status_json", "source_status"),
        ("source_errors_json", "source_errors"),
        ("excluded_by_validity_json", "excluded_by_validity"),
    ):
        try:
            result[target] = json.loads(result.pop(column) or "{}")
        except (TypeError, ValueError):
            result[target] = {}
    return result
