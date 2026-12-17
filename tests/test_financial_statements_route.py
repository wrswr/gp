import sqlite3
from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace

import pytest

from data_store.schema import migrate
from data_store import financial_statements_repo as repo, source_rights_gate
from webui.services import financial_statements_service as service
from analysis import financial_statements_provider as provider


def rows(value=1):
    return [{"report_date": "2026-09-30", "period": "Q3", "currency": "CNY",
             "items": {"fixture": value}}]


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    conn = sqlite3.connect(tmp_path / "financial.sqlite", isolation_level=None)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    @contextmanager
    def read():
        yield conn
    monkeypatch.setattr(service, "readonly_conn", read)
    monkeypatch.setattr(repo, "get_conn", lambda: conn)
    monkeypatch.setattr(source_rights_gate, "check_source_rights",
                        lambda *a, **k: SimpleNamespace(allowed=True, reason_code="approved"))
    monkeypatch.setattr(provider, "_fetch_em_recent", lambda *a, **k: pytest.fail("unexpected acquisition"))
    monkeypatch.setattr(provider, "_fetch_em", lambda *a, **k: pytest.fail("unexpected fallback"))
    monkeypatch.setattr("data_store.official_calendar.latest_completed_session",
                        lambda now: now.date().isoformat())
    yield conn
    conn.close()


def refresh(monkeypatch, payload, fallback=None):
    monkeypatch.setattr(provider, "_fetch_em_recent", lambda *a, **k: payload)
    monkeypatch.setattr(provider, "_fetch_em", lambda *a, **k: fallback or {})
    return service.stock_financial_statements(
        "600460", force_refresh=True, now=datetime.fromisoformat("2026-12-15T16:00:00+08:00"))


def test_refresh_requires_three_visible_written_tables(isolated, monkeypatch):
    repo.save_statements("600460", "income", rows(99), source="akshare")
    out = refresh(monkeypatch, {"balance": rows(2), "income": [], "cashflow": []})
    assert out["refresh"]["status"] == "partial"
    details = out["refresh"]["tables"]
    assert details["balance"]["visible_written_count"] == 1
    assert details["income"]["cached_before"] == 1
    assert details["income"]["written_count"] == 0
    assert out["statements"]["income"][0]["items"]["fixture"] == 99
    assert out["pit_status"] == "unverified_legacy_cache"
    complete = refresh(monkeypatch, {k: rows(3) for k in service.TYPES})
    assert complete["refresh"]["status"] == "completed"
    assert all(d["visible_written_count"] == 1 for d in complete["refresh"]["tables"].values())


def test_zero_write_and_failed_write_do_not_count_old_cache(isolated, monkeypatch):
    for kind in service.TYPES:
        repo.save_statements("600460", kind, rows(99), source="akshare")
    real_save = repo.save_statements
    def save(code, kind, data, **kw):
        if kind == "balance":
            return 0
        if kind == "income":
            raise OSError("fixture")
        return real_save(code, kind, data, **kw)
    monkeypatch.setattr(repo, "save_statements", save)
    out = refresh(monkeypatch, {k: rows(2) for k in service.TYPES})
    assert out["refresh"]["status"] == "partial"
    assert out["refresh"]["tables"]["balance"]["status"] == "no_valid_rows_written"
    assert out["refresh"]["tables"]["income"]["status"] == "write_error"
    assert out["statements"]["income"][0]["items"]["fixture"] == 99


def test_read_denied_or_mismatched_does_not_complete(isolated, monkeypatch):
    monkeypatch.setattr(source_rights_gate, "check_source_rights",
        lambda source, dataset, purpose, **kw: SimpleNamespace(
            allowed=purpose != "display_history", reason_code="display_denied"))
    out = refresh(monkeypatch, {k: rows() for k in service.TYPES})
    assert out["refresh"]["status"] == "failed"
    assert all(d["status"] == "not_visible_after_write" for d in out["refresh"]["tables"].values())


def test_fallback_only_fills_missing_and_invalid_rows(isolated, monkeypatch):
    out = refresh(monkeypatch, {"balance": rows(1), "income": [{"items": {}}]},
                  {"balance": rows(99), "income": rows(2), "cashflow": rows(3)})
    assert out["refresh"]["status"] == "completed"
    assert out["statements"]["balance"][0]["items"]["fixture"] == 1
    assert out["statements"]["income"][0]["items"]["fixture"] == 2


def test_route_cache_refresh_and_validation(isolated, monkeypatch, tmp_path):
    import importlib
    import sys
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "financial.sqlite"))
    sys.modules.pop("webui.robyn_app", None)
    app_module = importlib.import_module("webui.robyn_app")
    from robyn.testing import TestClient
    class AfterClose(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat("2026-12-15T16:00:00+08:00").astimezone(tz)
    monkeypatch.setattr(service, "datetime", AfterClose)
    calls = []
    monkeypatch.setattr(provider, "_fetch_em_recent",
                        lambda code, **kw: calls.append(code) or {k: rows() for k in service.TYPES})
    repo.save_statements("600460", "balance", rows(8), source="akshare")
    with TestClient(app_module.app) as client:
        assert client.get("/api/stock/financial-statements").status_code == 400
        bad = client.get("/api/stock/financial-statements", query_params={'code': '300750'})
        assert bad.status_code == 422, (bad.status_code, bad.text)
        assert client.get("/api/stock/financial-statements", query_params={'code': '600460', 'force': '1'}).status_code == 405
        cached = client.get("/api/stock/financial-statements", query_params={'code': '600460'}).json()
        empty = client.get("/api/stock/financial-statements", query_params={'code': '600576'}).json()
        assert cached["cached"] and cached["statements"]["balance"][0]["items"]["fixture"] == 8
        assert not empty["cached"] and not calls
        assert client.post("/api/stock/financial-statements/refresh").status_code == 400
        assert client.post("/api/stock/financial-statements/refresh", query_params={'code': '300750'}).status_code == 422
        result = client.post("/api/stock/financial-statements/refresh", query_params={'code': '600576'}).json()
        assert result["refresh"]["status"] == "completed" and calls == ["600576"]
        monkeypatch.setattr(source_rights_gate, "check_source_rights",
                            lambda *a, **k: SimpleNamespace(allowed=False, reason_code="pending"))
        blocked = client.post("/api/stock/financial-statements/refresh", query_params={'code': '600460'}).json()
        assert blocked["refresh"]["status"] == "blocked" and calls == ["600576"]
    sys.modules.pop("webui.robyn_app", None)

def test_refresh_readback_failure_preserves_previous_cache(isolated, monkeypatch):
    repo.save_statements("600460", "balance", rows(9), source="akshare")
    actual_read = service._read
    reads = []
    def read(code):
        reads.append(code)
        if len(reads) > 1:
            raise OSError("fixture")
        return actual_read(code)
    monkeypatch.setattr(service, "_read", read)
    out = refresh(monkeypatch, {k: rows(2) for k in service.TYPES})
    assert out["refresh"]["status"] == "failed"
    assert all(d["status"] == "readback_error" for d in out["refresh"]["tables"].values())
    assert out["statements"]["balance"][0]["items"]["fixture"] == 9


def test_provider_failures_do_not_claim_refresh(isolated, monkeypatch):
    def fail(*a, **kw):
        raise TimeoutError("fixture")
    monkeypatch.setattr(provider, "_fetch_em_recent", fail)
    monkeypatch.setattr(provider, "_fetch_em", fail)
    out = service.stock_financial_statements(
        "600460", force_refresh=True, now=datetime.fromisoformat("2026-12-15T16:00:00+08:00"))
    assert out["refresh"]["status"] == "failed"
    assert all(d["primary_error"] == "TimeoutError" and d["fallback_error"] == "TimeoutError"
               for d in out["refresh"]["tables"].values())
