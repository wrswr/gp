from __future__ import annotations

import sys
from types import SimpleNamespace

import data_store.turnover_history_adapter as adapter


def _row(day, value, source="baostock"):
    return {
        "code": "600460",
        "trade_date": day,
        "turnover_rate": value,
        "source": source,
        "unit": "pct",
        "as_of": day,
        "received_at": f"{day}T12:00:00+00:00",
        "contract_version": adapter.CONTRACT_VERSION,
    }


def test_fetch_fills_only_missing_required_sessions_without_overwriting(monkeypatch):
    stored = {
        "2026-12-01": _row("2026-12-01", 2.1),
        "2026-12-02": _row("2026-12-02", 2.2),
    }
    inserted = []

    def read_rows(code, start, end, *, source=None):
        return [
            stored[day] for day in sorted(stored)
            if start <= day <= end and (source is None or stored[day]["source"] == source)
        ]

    def fetch_rows(code, start, end, *, purpose):
        return {
            "status": "ready",
            "source": "baostock",
            "rows": [
                _row("2026-12-01", 99.0),
                _row("2026-12-02", 99.0),
                _row("2026-12-03", 2.3),
            ],
        }

    def upsert(rows):
        rows = list(rows)
        inserted.extend(rows)
        stored.update({row["trade_date"]: row for row in rows})
        return {"status": "written", "written": len(rows), "skipped": 0}

    monkeypatch.setattr(adapter, "require_source_rights", lambda *args, **kwargs: None)
    monkeypatch.setattr(adapter, "read_turnover_series", read_rows)
    monkeypatch.setattr(adapter, "fetch_baostock_turnover_history", fetch_rows)
    monkeypatch.setattr(adapter, "upsert_turnover_rows", upsert)

    result = adapter.get_historical_turnover_rate(
        "600460",
        "2026-12-01",
        "2026-12-03",
        allow_fetch=True,
        required_dates=["2026-12-01", "2026-12-02", "2026-12-03"],
    )

    assert [row["trade_date"] for row in inserted] == ["2026-12-03"]
    assert result["status"] == "ready"
    assert result["coverage_status"] == "complete"
    assert result["missing_dates"] == []
    assert result["by_date"] == {
        "2026-12-01": 2.1,
        "2026-12-02": 2.2,
        "2026-12-03": 2.3,
    }


def test_local_read_reports_exact_gap_and_does_not_fetch(monkeypatch):
    stored = {
        "2026-12-01": _row("2026-12-01", 2.1),
        "2026-12-03": _row("2026-12-03", 2.3),
    }

    monkeypatch.setattr(adapter, "require_source_rights", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        adapter,
        "read_turnover_series",
        lambda code, start, end, *, source=None: [
            stored[d] for d in sorted(stored)
            if start <= d <= end and (source is None or stored[d]["source"] == source)
        ],
    )
    monkeypatch.setattr(
        adapter,
        "fetch_baostock_turnover_history",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("unexpected fetch")),
    )

    result = adapter.get_historical_turnover_rate(
        "600460",
        "2026-12-01",
        "2026-12-03",
        allow_fetch=False,
        required_dates=["2026-12-01", "2026-12-02", "2026-12-03"],
    )

    assert result["status"] == "ready"
    assert result["coverage_status"] == "partial"
    assert result["missing_dates"] == ["2026-12-02"]
    assert result["by_date"] == {"2026-12-01": 2.1, "2026-12-03": 2.3}


def test_batch_fetch_uses_one_login_and_preserves_per_stock_validation(monkeypatch):
    calls = {"login": 0, "logout": 0, "queries": []}

    class Result:
        error_code = "0"
        error_msg = ""

        def __init__(self, rows):
            self.rows = rows
            self.index = -1

        def next(self):
            self.index += 1
            return self.index < len(self.rows)

        def get_row_data(self):
            return self.rows[self.index]

    class BaoStock:
        @staticmethod
        def login():
            calls["login"] += 1
            return SimpleNamespace(error_code="0", error_msg="")

        @staticmethod
        def logout():
            calls["logout"] += 1

        @staticmethod
        def query_history_k_data_plus(code, _fields, **_kwargs):
            calls["queries"].append(code)
            rate = "6.4022" if code == "sh.600460" else "0.8724"
            return Result([["2026-12-09", rate, "1", "0"]])

    monkeypatch.setattr(adapter, "require_source_rights", lambda *_args, **_kwargs: None)
    monkeypatch.setitem(sys.modules, "baostock", BaoStock)
    result = adapter.fetch_baostock_turnover_history_batch(
        ["600460", "000591", "600460"], "2026-12-09", "2026-12-09",
    )

    assert calls == {"login": 1, "logout": 1, "queries": ["sh.600460", "sz.000591"]}
    assert result["status"] == "ready"
    assert [row["code"] for row in result["rows"]] == ["600460", "000591"]
    assert result["per_stock"]["600460"]["rows"][0]["turnover_rate"] == 6.4022
    assert all(row["source"] == "baostock" and row["unit"] == "pct"
               and row["as_of"] == "2026-12-09"
               and row["contract_version"] == adapter.CONTRACT_VERSION
               for row in result["rows"])
