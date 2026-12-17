import hashlib
import json
import sqlite3

import pytest

from data_store import connection
from data_store.daily_valuation_repo import read_daily_valuation, upsert_daily_valuation_rows


@pytest.fixture
def valuation_db(tmp_path, monkeypatch):
    path = tmp_path / "valuation.sqlite"
    monkeypatch.setattr(connection, "db_path", lambda: path)
    monkeypatch.setattr(connection, "readonly_db_path", lambda: path)
    connection.reset_for_testing()
    yield path
    connection.reset_for_testing()


def _valuation_row(received_at, payload, *, trade_date="2026-12-14"):
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {
        "code": "600460", "trade_date": trade_date, "source": "baostock",
        "contract_version": "valuation-test-v1", "pe_ttm": payload["pe"],
        "pb_mrq": 2.0, "ps_ttm": 2.5, "turnover_rate": 2.1,
        "turnover_unit": "pct", "as_of": trade_date,
        "received_at": received_at, "source_url": "https://example.invalid/source",
        "raw_payload_sha256": digest,
    }


def test_valuation_reader_selects_latest_version_received_by_explicit_cutoff(valuation_db):
    result = upsert_daily_valuation_rows([
        _valuation_row("2026-12-14T08:30:00+00:00", {"pe": 10}),
        _valuation_row("2026-12-14T09:00:00+00:00", {"pe": 20}),
    ])
    assert result["written"] == 2

    latest = read_daily_valuation("600460", "2026-12-14", "2026-12-14")
    frozen = read_daily_valuation(
        "600460", "2026-12-14", "2026-12-14",
        received_at_cutoff="2026-12-14T16:40:00+08:00",
    )
    assert latest[0]["pe_ttm"] == 20
    assert frozen[0]["pe_ttm"] == 10
    assert frozen[0]["received_at"] == "2026-12-14T08:30:00+00:00"


def test_valuation_cutoff_rejects_invalid_or_naive_receipt_times(valuation_db):
    upsert_daily_valuation_rows([
        _valuation_row("2026-12-14T07:00:00", {"pe": 11}, trade_date="2026-12-11"),
    ])
    assert read_daily_valuation(
        "600460", "2026-12-11", "2026-12-11",
        received_at_cutoff="2026-12-14T16:40:00+08:00",
    ) == []
    assert read_daily_valuation(
        "600460", "2026-12-11", "2026-12-11",
        received_at_cutoff="2026-12-14 16:40:00",
    ) == []
