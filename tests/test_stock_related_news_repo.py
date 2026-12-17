import sqlite3
import pytest
from data_store.schema import migrate


@pytest.fixture
def conn(tmp_path, monkeypatch):
    c = sqlite3.connect(tmp_path / "t.sqlite", isolation_level=None)
    c.row_factory = sqlite3.Row
    migrate(c)
    from data_store import connection, stock_related_news_repo
    monkeypatch.setattr(connection, "get_conn", lambda: c)
    monkeypatch.setattr(stock_related_news_repo, "get_conn", lambda: c)
    yield c
    c.close()


def _item(h, tier="direct"):
    return {"tier": tier, "title": f"t{h}", "url": f"http://x/{h}", "source": "金十",
            "published_at": "2026-06-20T10:00:00", "relation_reason": "名称命中",
            "sentiment": "neutral", "content_hash": h}


def test_legacy_replace_name_is_now_append_only_and_preserves_prior_versions(conn):
    from data_store import stock_related_news_repo as repo
    assert repo.replace_for_code("601702", [_item("a"), _item("b")], "2026-06-20T10:00:00") == 2
    # Compatibility caller must not erase previously archived disclosure rows.
    assert repo.replace_for_code("601702", [_item("c")], "2026-06-20T11:00:00") == 1
    snap = repo.latest_for_code("601702")
    assert snap["fetched_at"] == "2026-06-20T11:00:00"
    assert {i["content_hash"] for i in snap["items"]} == {"a", "b", "c"}


def test_latest_for_unknown_code_returns_empty(conn):
    from data_store import stock_related_news_repo as repo
    snap = repo.latest_for_code("000000")
    assert snap == {"items": [], "fetched_at": None}


def test_latest_for_code_uses_max_fetch_time_not_first_tier_row(conn):
    from data_store import stock_related_news_repo as repo
    repo.merge_for_code("601702", [_item("old")], "2026-06-20T10:00:00+00:00")
    repo.merge_for_code("601702", [_item("new")], "2026-06-20T11:00:00+00:00")
    snap = repo.latest_for_code("601702")
    assert snap["fetched_at"] == "2026-06-20T11:00:00+00:00"


def test_news_first_and_last_receipt_are_preserved_per_content_version(conn):
    from data_store import stock_related_news_repo as repo

    first = _item("same")
    first["received_at"] = "2026-06-20T10:00:00+08:00"
    second = {**first, "received_at": "2026-06-20T11:00:00+08:00"}
    repo.merge_for_code("601702", [first], "2026-06-20T10:00:01+08:00")
    repo.merge_for_code("601702", [second], "2026-06-20T11:00:01+08:00")

    revised = {**_item("revised"), "received_at": "2026-06-20T11:05:00+08:00"}
    repo.merge_for_code("601702", [revised], "2026-06-20T11:05:01+08:00")
    rows = {item["content_hash"]: item for item in repo.latest_for_code("601702")["items"]}
    assert rows["same"]["first_received_at"] == "2026-06-20T02:00:00+00:00"
    assert rows["same"]["last_received_at"] == "2026-06-20T03:00:00+00:00"
    assert rows["revised"]["first_received_at"] == "2026-06-20T03:05:00+00:00"
    assert rows["revised"]["last_received_at"] == rows["revised"]["first_received_at"]


def test_news_receipt_migration_recovers_from_partially_applied_v49(tmp_path):
    c = sqlite3.connect(tmp_path / "partial-migration.sqlite", isolation_level=None)
    try:
        c.execute("CREATE TABLE schema_version(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)")
        c.execute("INSERT INTO schema_version(version,applied_at) VALUES(48,'fixture')")
        c.execute("""CREATE TABLE stock_related_news (
            id INTEGER PRIMARY KEY, code TEXT NOT NULL, tier TEXT NOT NULL, title TEXT NOT NULL,
            url TEXT, source TEXT, published_at TEXT, relation_reason TEXT, sentiment TEXT,
            content_hash TEXT NOT NULL, fetched_at TEXT NOT NULL)""")
        # Simulate a process interruption after adding the first column but
        # before adding the second column or recording migration version 49.
        c.execute("ALTER TABLE stock_related_news ADD COLUMN first_received_at TEXT")
        assert migrate(c) == 51
        assert migrate(c) == 51
        columns = {row[1] for row in c.execute("PRAGMA table_info(stock_related_news)")}
        assert {"first_received_at", "last_received_at"} <= columns
        assert c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='stock_related_news_version'"
        ).fetchone()
    finally:
        c.close()


def test_same_event_body_revision_is_hidden_until_its_receipt_cutoff(conn):
    from data_store import stock_related_news_repo as repo

    headline = {
        "tier": "direct", "title": "士兰微公告", "url": "https://www.cninfo.com.cn/notices/1",
        "source": "巨潮资讯", "published_at": "2026-12-15T09:00:00+08:00",
        "relation_reason": "代码匹配", "sentiment": "neutral", "content_hash": "stable-event-1",
    }
    repo.merge_for_code("600460", [headline], "2026-12-15T10:00:00+08:00")
    pdf = {
        **headline,
        "received_at": "2026-12-15T11:00:00+08:00",
        "source_excerpt_kind": "cninfo_pdf_text",
        "source_excerpt": "核验正文：" + ("真实公告内容。" * 60),
        "metadata": {
            "body_status": "extracted", "body_text_chars": 600,
            "body_text_sha256": "a" * 64, "issuer_stock_code": "600460",
            "official_url": "https://www.cninfo.com.cn/notices/1",
        },
    }
    repo.merge_for_code("600460", [pdf], "2026-12-15T11:00:01+08:00")

    before = repo.latest_for_code("600460", received_at_cutoff="2026-12-15T10:30:00+08:00")
    assert len(before["items"]) == 1
    assert before["items"][0]["source_excerpt"] is None
    assert before["items"][0]["source_excerpt_kind"] is None
    assert "body_status" not in (before["items"][0].get("source_metadata_json") or "")

    after = repo.latest_for_code("600460", received_at_cutoff="2026-12-15T11:30:00+08:00")
    assert len(after["items"]) == 1
    assert after["items"][0]["source_excerpt_kind"] == "cninfo_pdf_text"
    assert "body_status" in after["items"][0]["source_metadata_json"]


def test_out_of_order_insert_does_not_backdate_later_pdf_evidence(conn):
    from data_store import stock_related_news_repo as repo

    event = {
        "tier": "direct", "title": "同一公告", "url": "https://www.cninfo.com.cn/notices/2",
        "source": "巨潮资讯", "published_at": "2026-12-15T09:00:00+08:00",
        "relation_reason": "代码匹配", "sentiment": "neutral", "content_hash": "stable-event-2",
    }
    pdf = {
        **event, "received_at": "2026-12-15T11:00:00+08:00",
        "source_excerpt_kind": "cninfo_pdf_text", "source_excerpt": "已核验正文" * 100,
        "metadata": {
            "body_status": "extracted", "body_text_chars": 600,
            "body_text_sha256": "b" * 64, "issuer_stock_code": "600460",
            "official_url": event["url"],
        },
    }
    headline = {**event, "received_at": "2026-12-15T10:00:00+08:00"}
    repo.merge_for_code("600460", [pdf], "2026-12-15T11:00:01+08:00")
    repo.merge_for_code("600460", [headline], "2026-12-15T10:00:01+08:00")

    before = repo.latest_for_code("600460", received_at_cutoff="2026-12-15T10:30:00+08:00")
    assert len(before["items"]) == 1
    assert before["items"][0]["source_excerpt"] is None
    assert before["items"][0]["source_excerpt_kind"] is None
    assert "body_status" not in (before["items"][0].get("source_metadata_json") or "")
    after = repo.latest_for_code("600460", received_at_cutoff="2026-12-15T11:30:00+08:00")
    assert after["items"][0]["source_excerpt_kind"] == "cninfo_pdf_text"


def test_legacy_canonical_pdf_without_receipt_is_not_injected_into_pit_version(conn):
    from data_store import stock_related_news_repo as repo

    url = "https://www.cninfo.com.cn/notices/3"
    conn.execute(
        """INSERT INTO stock_related_news
           (code,tier,title,url,source,published_at,relation_reason,sentiment,content_hash,fetched_at,
            source_excerpt,source_excerpt_kind,source_metadata_json)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        ("600460", "direct", "旧公告", url, "巨潮资讯", "2026-12-15",
         "代码匹配", "neutral", "legacy-event", "2026-12-15T11:00:00+08:00",
         "旧缓存正文" * 100, "cninfo_pdf_text",
         '{"metadata":{"body_status":"extracted","issuer_stock_code":"600460"}}'),
    )
    headline = {
        "tier": "direct", "title": "旧公告", "url": url, "source": "巨潮资讯",
        "published_at": "2026-12-15", "relation_reason": "代码匹配",
        "sentiment": "neutral", "content_hash": "legacy-event",
        "received_at": "2026-12-15T10:00:00+08:00",
    }
    repo.merge_for_code("600460", [headline], "2026-12-15T10:00:01+08:00")
    historical = repo.latest_for_code("600460", received_at_cutoff="2026-12-15T10:30:00+08:00")
    assert len(historical["items"]) == 1
    assert historical["items"][0]["source_excerpt"] is None
    assert historical["items"][0]["source_excerpt_kind"] is None
    assert historical["unknown_received_version_count"] == 0


def test_same_news_version_out_of_order_refetch_never_moves_receipt_watermarks_back(conn):
    from data_store import stock_related_news_repo as repo

    item = _item("stable")
    item["received_at"] = "2026-12-15T12:00:00+08:00"
    repo.merge_for_code("600460", [item], "2026-12-15T12:00:00+08:00")
    older = {**item, "received_at": "2026-12-15T10:00:00+08:00"}
    repo.merge_for_code("600460", [older], "2026-12-15T10:00:00+08:00")

    canonical = conn.execute(
        "SELECT first_received_at,last_received_at FROM stock_related_news WHERE code='600460'"
    ).fetchone()
    version = conn.execute(
        "SELECT first_received_at,last_received_at FROM stock_related_news_version WHERE code='600460'"
    ).fetchone()
    expected = ("2026-12-15T04:00:00+00:00", "2026-12-15T04:00:00+00:00")
    assert tuple(canonical) == expected
    assert tuple(version) == expected


def test_news_without_aware_receipt_time_is_not_backfilled_into_pit_history(conn):
    from data_store import stock_related_news_repo as repo

    repo.merge_for_code("600460", [_item("legacy-unknown")], "2026-12-15T10:00:00")
    snapshot = repo.latest_for_code("600460", received_at_cutoff="2026-12-15T11:00:00+08:00")
    assert snapshot["items"] == []
    assert snapshot["pit_status"] == "empty_no_verified_pre_cutoff_version"
    assert snapshot["unknown_received_version_count"] == 1


def test_pit_reader_rejects_changed_version_payload_without_matching_digest(conn):
    from data_store import stock_related_news_repo as repo

    item = {**_item("tamper"), "received_at": "2026-12-15T10:00:00+08:00"}
    repo.merge_for_code("600460", [item], "2026-12-15T10:00:01+08:00")
    conn.execute(
        "UPDATE stock_related_news_version SET item_json=? WHERE code='600460'",
        ('{"code":"600460","content_hash":"tamper","source_excerpt":"changed"}',),
    )
    snapshot = repo.latest_for_code("600460", received_at_cutoff="2026-12-15T11:00:00+08:00")
    assert snapshot["items"] == []
    assert snapshot["pit_status"] == "blocked_invalid_version_archive"
    assert snapshot["invalid_version_count"] == 1
