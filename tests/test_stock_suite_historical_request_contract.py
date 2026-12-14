"""A01 contract: historical suite requests must never fall through to live data.

Frozen reproduction evidence lives beside this working copy at
``../fixtures/customer_api_002617/api_stock_suite_with_date_query.json``. It
records a 2026-10-22 date request generated on 2026-10-23 with
``price_basis.source == 'realtime_quote'``. The current route ignores both
``date`` and ``as_of`` and calls the live quote/service path, so the two
historical parametrizations are expected to fail against the frozen baseline.

No-data-query expected behavior: explicit HTTP 422 / ``not_evaluable`` before
either the quote provider or suite/cache is touched. No-date expected behavior:
retain the existing realtime quote-to-service call and successful response.
"""

import importlib
import json
import sys
from pathlib import Path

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
    ("query_params", "is_historical"),
    [
        ({"date": "2026-10-22"}, True),
        ({"as_of": "2026-10-22"}, True),
        ({}, False),
    ],
    ids=("date-is-rejected", "as-of-is-rejected", "realtime-without-date-is-preserved"),
)
def test_historical_stock_suite_request_never_falls_back_to_live_quote(
    robyn_module, monkeypatch, query_params, is_historical
):
    from robyn.testing import TestClient

    fixture_path = (
        Path(__file__).resolve().parents[3]
        / "fixtures"
        / "customer_api_002617"
        / "api_stock_suite_with_date_query.json"
    )
    customer_response = json.loads(fixture_path.read_text(encoding="utf-8"))
    assert customer_response["generated_at"].startswith("2026-10-23")
    assert customer_response["risk_control"]["price_basis"]["source"] == "realtime_quote"

    quote_calls = []
    online_gate_calls = []
    suite_calls = []

    def latest_quote(code):
        quote_calls.append(code)
        return {"price": 5.99, "source": "fixture_quote", "updated_at": "2026-10-23T04:08:00"}

    def verified_online_quote(code):
        online_gate_calls.append(code)
        return ({
            "price": 5.99, "source": "fixture_quote", "online_verified": True,
            "required_date": "2026-10-23",
        }, None)

    class RecordingSuiteService:
        def get_suite(self, code, **kwargs):
            suite_calls.append((code, kwargs))
            return {
                "success": True,
                "stock": {"code": code},
                "risk_control": {
                    "price_basis": {
                        "source": "realtime_quote",
                        "current_price": kwargs.get("current_price"),
                    }
                },
            }

    monkeypatch.setattr(robyn_module.webui_core, "_latest_stock_quote", latest_quote)
    monkeypatch.setattr(robyn_module.webui_core, "_online_quote_for_analysis", verified_online_quote)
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
    if is_historical:
        assert response.status_code == 422
        assert body["success"] is False
        assert body["status"] == "not_evaluable"
        assert body["reason"] == "historical_snapshot_unsupported"
        assert quote_calls == []
        assert online_gate_calls == []
        assert suite_calls == []
    else:
        assert response.status_code == 200
        assert body["success"] is True
        assert quote_calls == []
        assert online_gate_calls == ["002617"]
        assert len(suite_calls) == 1
        assert suite_calls[0][0] == "002617"
        assert suite_calls[0][1]["current_price"] == 5.99


def test_online_st_identity_blocks_local_price_fallback(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    def forbidden_read(*args, **kwargs):
        pytest.fail("ST security must be rejected before reading local history")

    monkeypatch.setattr(robyn_module.webui_core.WATCHLIST_SERVICE, "quotes",
                        lambda codes: {codes[0]: {"name": "*ST 示例"}})
    monkeypatch.setattr("webui.services.first_screen_history_reader.read_local_history", forbidden_read)
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/stock-analysis-suite/600460", query_params={"contract": "2"})
    assert response.status_code == 422
    assert response.json()["universe_reason"] == "st_security"
