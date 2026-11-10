"""A01 v2.1: malformed or conflicting historical selectors return 400 early."""

import importlib
import sys

import pytest


@pytest.fixture
def robyn_module(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("KRONOS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE", "1")
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    yield module
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)


@pytest.mark.parametrize(
    ("query_params", "expected_reason"),
    [
        ({"date": "2026-02-30"}, "invalid_date"),
        ({"date": "2026-10-22", "as_of": "2026-10-23"}, "conflicting_date_parameters"),
    ],
    ids=("invalid-calendar-date", "conflicting-date-and-as-of"),
)
def test_invalid_or_conflicting_historical_selectors_return_400_before_live_access(
    robyn_module, monkeypatch, query_params, expected_reason
):
    from robyn.testing import TestClient

    quote_calls = []
    suite_calls = []

    def latest_quote(code):
        quote_calls.append(code)
        return {"price": 5.99, "source": "fixture_quote"}

    class RecordingSuiteService:
        def get_suite(self, code, **kwargs):
            suite_calls.append((code, kwargs))
            return {"success": True, "stock": {"code": code}}

    monkeypatch.setattr(robyn_module.webui_core, "_latest_stock_quote", latest_quote)
    monkeypatch.setattr(
        robyn_module.webui_core,
        "STOCK_SUITE_SERVICE",
        RecordingSuiteService(),
    )

    with TestClient(robyn_module.app) as client:
        response = client.get(
            "/api/stock-analysis-suite/002617",
            query_params=query_params,
        )

    body = response.json()
    assert response.status_code == 400
    assert body["success"] is False
    assert body["reason"] == expected_reason
    assert quote_calls == []
    assert suite_calls == []
