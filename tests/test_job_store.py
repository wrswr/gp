from webui.services.job_store import JobStore


def test_create_update_and_load_job(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite", max_logs=3)
    job = store.create(
        {
            "id": "abc123",
            "type": "batch_analysis",
            "status": "queued",
            "created_at": "2026-05-20T10:00:00",
            "params": {"stock_codes": ["600000"]},
            "logs": ["任务已进入队列"],
        }
    )

    assert job["id"] == "abc123"
    loaded = store.get("abc123")
    assert loaded is not None
    assert loaded["params"]["stock_codes"] == ["600000"]

    updated = store.update(
        "abc123",
        status="finished",
        finished_at="2026-05-20T10:05:00",
        result={"rows": 1},
    )
    assert updated is not None
    assert updated["status"] == "finished"
    assert updated["result"] == {"rows": 1}


def test_append_log_keeps_recent_entries(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite", max_logs=3)
    store.create(
        {
            "id": "abc123",
            "type": "pattern_refresh",
            "status": "queued",
            "created_at": "2026-05-20T10:00:00",
            "params": {},
            "logs": [],
        }
    )

    for index in range(5):
        store.append_log("abc123", f"log-{index}")

    loaded = store.get("abc123")
    assert loaded is not None
    assert loaded["logs"] == ["log-2", "log-3", "log-4"]


def test_list_recent_orders_by_created_at(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite")
    store.create(
        {
            "id": "older",
            "type": "batch_analysis",
            "created_at": "2026-05-20T09:00:00",
            "params": {},
        }
    )
    store.create(
        {
            "id": "newer",
            "type": "batch_analysis",
            "created_at": "2026-05-20T10:00:00",
            "params": {},
        }
    )

    jobs = store.list_recent()
    assert [job["id"] for job in jobs] == ["newer", "older"]


def test_list_by_status_filters_active_jobs(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite")
    store.create({"id": "running", "type": "sample", "status": "running", "params": {}})
    store.create({"id": "queued", "type": "sample", "status": "queued", "params": {}})
    store.create({"id": "done", "type": "sample", "status": "finished", "params": {}})

    jobs = store.list_by_status(("queued", "running"))

    assert {job["id"] for job in jobs} == {"queued", "running"}


def test_progress_roundtrip_and_migration(tmp_path):
    """progress 列往返读写;且旧 schema 库(无 progress_json)自动 ALTER 迁移。"""
    import sqlite3

    db = tmp_path / "jobs.sqlite"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE webui_jobs (id TEXT PRIMARY KEY, type TEXT NOT NULL, status TEXT NOT NULL,"
        " created_at TEXT NOT NULL, started_at TEXT, finished_at TEXT, params_json TEXT NOT NULL,"
        " logs_json TEXT NOT NULL, result_json TEXT, error TEXT, updated_at TEXT NOT NULL)"
    )
    conn.commit()
    conn.close()

    store = JobStore(db)
    store.create({"id": "j1", "type": "opportunity_discovery"})
    updated = store.update("j1", progress={"v": 1, "percent": 42.5})
    assert updated["progress"] == {"v": 1, "percent": 42.5}
    assert store.get("j1")["progress"]["percent"] == 42.5

    store.create({"id": "j2", "type": "x"})
    assert store.get("j2")["progress"] is None


def test_watchlist_batches_returns_compact_formal_prediction_progress(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite")
    store.create({
        "id": "watchlist-progress",
        "type": "batch_analysis",
        "status": "running",
        "scope_id": "anonymous",
        "params": {"_eod_review": {"day": "20261223", "codes": ["600000"]}},
        "progress": {
            "kind": "watchlist_daily_forecast", "phase": "formal_prediction",
            "processed_stock_count": 1, "total_stock_count": 1, "last_code": "600000",
        },
        "result": None,
    })

    rows = store.watchlist_batches("20261223", "anonymous")

    assert rows[0]["progress"]["processed_stock_count"] == 1
    assert rows[0]["progress"]["last_code"] == "600000"
    assert rows[0]["receipts"] == {}


def test_recent_summaries_keep_compact_terminal_market_scan_state(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite")
    store.create({
        "id": "market1",
        "type": "stock_push_scan",
        "status": "queued",
        "created_at": "2026-12-14T16:00:00",
        "params": {
            "manual_scan": True,
            "scan_scope": "submitted_batch",
            "stock_codes": ["600460", "600418"],
            "market_expansion_codes": [],
            "market_scan": {
                "scope": "full_market_eod",
                "status": "unavailable",
                "as_of": "2026-12-11",
                "reason": "market source returned no rows",
                "watchlist_count": 2,
            },
        },
        "logs": ["全市场筛选未完成，仅处理名单 2 只"],
    })
    store.update("market1", status="finished", progress={
        "kind": "stock_push_scan",
        "manual_scan": True,
        "scope": "full_market_eod",
        "status": "unavailable",
        "as_of": "2026-12-11",
        "reason": "market source returned no rows",
        "watchlist_count": 2,
        "processed_stock_count": 2,
        "phase": "finished",
    })

    summary = store.list_recent_summaries()[0]

    assert summary["params"]["manual_scan"] is True
    assert summary["params"]["market_scan"]["status"] == "unavailable"
    assert summary["progress"]["processed_stock_count"] == 2
    assert "stock_codes" not in summary["params"]


def test_recent_summary_queries_use_covering_indexes_around_large_results(tmp_path):
    import sqlite3

    db = tmp_path / "jobs.sqlite"
    store = JobStore(db)
    large_payload = "x" * (256 * 1024)
    for index in range(20):
        store.create({
            "id": f"job-{index:02d}",
            "type": "batch_analysis",
            "status": "finished",
            "created_at": f"2026-12-24T03:{index:02d}:00",
            "scope_id": "anonymous",
            "params": {"stock_codes": ["600596", "600699"]},
            "logs": [f"log-{index}"],
            "result": {"payload": large_payload},
        })

    summaries = store.list_recent_summaries(limit=20, scope_id="anonymous")
    assert len(summaries) == 20
    assert summaries[0]["logs"] == ["log-19"]

    query = (
        "SELECT id, type, status, created_at, started_at, finished_at, "
        "params_json, progress_json, logs_json FROM webui_jobs "
        "WHERE scope_id = ? ORDER BY created_at DESC LIMIT ?"
    )
    with sqlite3.connect(db) as connection:
        plan = connection.execute("EXPLAIN QUERY PLAN " + query, ("anonymous", 20)).fetchall()
    details = [str(row[3]) for row in plan]
    assert any(
        "COVERING INDEX idx_webui_jobs_scope_recent_summary" in detail
        for detail in details
    ), details
