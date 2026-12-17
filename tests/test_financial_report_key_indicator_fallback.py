from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3

import pytest

from analysis.fundamental_data_collector import FundamentalDataCollector
from data_store import connection
from data_store.schema import migrate


@pytest.fixture
def db(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "financial.sqlite"), isolation_level=None)
    conn.row_factory = sqlite3.Row
    migrate(conn)
    yield conn
    conn.close()


def test_financial_report_fallback_reads_matching_key_indicator_row(db, monkeypatch):
    db.execute(
        """INSERT INTO financial_statement(
             code, statement_type, report_date, source, items_json, created_at)
           VALUES(?,?,?,?,?,?)""",
        (
            "600460", "key_indicators", "2026-09-30", "eastmoney_f10_zyzb",
            json.dumps({
                "debt_ratio": 53.92,
                "net_profit": 5.34,
                "cash_flow": 8.76,
                "cash_flow_report_date": "2026-09-30",
                "cash_flow_source": "eastmoney_rpt_dmsk_fn_cashflow",
                "cash_flow_received_at": "2026-12-05T01:20:55+00:00",
                "published_at": "2026-10-31",
                "received_at": "2026-12-04T22:08:34+00:00",
                "source_url": "https://data.eastmoney.com/bbsj/600460.html",
            }),
            "2026-12-04T20:15:55+00:00",
        ),
    )
    # Explicit versioned fixture; legacy mutable rows alone are not PIT evidence.
    from data_store.financial_report_pit_repo import append_financial_observation
    append_financial_observation(db, code="600460", statement_type="key_indicators",
        report_date="2026-09-30", source="eastmoney_f10_zyzb", contract_version="fixture-v1",
        source_url="https://data.eastmoney.com/bbsj/600460.html",
        published_at="2026-10-31T10:00:00+08:00", received_at="2026-12-05T02:00:00+00:00",
        payload={"debt_ratio": 53.92, "cash_flow": 8.76, "cash_flow_report_date": "2026-09-30",
                 "cash_flow_source": "eastmoney_rpt_dmsk_fn_cashflow",
                 "cash_flow_published_at": "2026-10-31T10:00:00+08:00",
                 "cash_flow_received_at": "2026-12-05T01:20:55+00:00"})
    # Newer same-period raw statement rows must not shadow normalized indicators.
    db.execute(
        """INSERT INTO financial_statement(
             code, statement_type, report_date, source, items_json, created_at)
           VALUES(?,?,?,?,?,?)""",
        ("600460", "cashflow", "2026-09-30", "akshare",
         json.dumps({"经营活动现金流量净额": 875833398.09}),
         "2026-12-06T16:22:43"),
    )

    @contextmanager
    def readonly_conn():
        yield db

    monkeypatch.setattr(connection, "readonly_conn", readonly_conn)

    class Response:
        def json(self):
            return {"success": True, "result": {"data": [{
                "REPORTDATE": "2026-09-30",
                "NOTICE_DATE": "2026-10-31",
                "TOTAL_OPERATE_INCOME": 1_000_000_000,
                "PARENT_NETPROFIT": 534_000_000,
            }]}}

    collector = FundamentalDataCollector("600460", minimal_api_mode=True)
    monkeypatch.setattr(collector, "_request_get", lambda *args, **kwargs: Response())

    reports = collector.get_financial_reports()

    assert reports["debt_ratio"] == 53.92
    assert reports["cash_flow"] == 8.76
    assert reports["cash_flow_report_date"] == "2026-09-30"
    assert reports["cash_flow_source"] == "eastmoney_rpt_dmsk_fn_cashflow"
    assert reports["local_key_indicators_provenance"]["source"] == "eastmoney_f10_zyzb"


def test_financial_report_fallback_does_not_use_latest_other_period(db, monkeypatch):
    db.execute(
        """INSERT INTO financial_statement(
             code, statement_type, report_date, source, items_json, created_at)
           VALUES(?,?,?,?,?,?)""",
        ("600460", "key_indicators", "2026-06-30", "eastmoney_f10_zyzb",
         json.dumps({
             "debt_ratio": 51.0, "cash_flow": -1.0,
             "published_at": "2026-08-01",
             "received_at": "2026-08-02T00:00:00+00:00",
             "source_url": "https://data.eastmoney.com/bbsj/600460.html",
         }),
         "2026-08-02T00:00:00+00:00"),
    )

    @contextmanager
    def readonly_conn():
        yield db

    monkeypatch.setattr(connection, "readonly_conn", readonly_conn)

    class Response:
        def json(self):
            return {"success": True, "result": {"data": [{
                "REPORTDATE": "2026-09-30",
                "NOTICE_DATE": "2026-10-31",
            }]}}

    collector = FundamentalDataCollector("600460", minimal_api_mode=True)
    monkeypatch.setattr(collector, "_request_get", lambda *args, **kwargs: Response())

    reports = collector.get_financial_reports()

    assert reports["debt_ratio"] is None
    assert reports["cash_flow"] is None


def test_health_display_keeps_financial_source_separate_from_quote_source():
    from datetime import date

    from analysis.stock_health import extract_health_metrics

    metrics = extract_health_metrics({
        "comprehensive": {"fundamental_data": {
            "financial_indicators": {
                "data_source": "tencent", "data_as_of": "2026-12-08", "pe_ttm": 57.26,
            },
            "financial_reports": {
                "report_date": "2026-09-30", "roe": 4.38, "debt_ratio": 53.92,
                "net_profit": 5.34, "cash_flow": 8.76,
                "cash_flow_report_date": "2026-09-30",
                "cash_flow_source": "eastmoney_rpt_dmsk_fn_cashflow",
                "cash_flow_received_at": "2026-12-05 09:20:55",
                "local_key_indicators_provenance": {
                    "source": "eastmoney_f10_zyzb",
                    "source_url": "https://data.eastmoney.com/bbsj/600460.html",
                    "report_date": "2026-09-30", "published_at": "2026-10-31",
                    "received_at": "2026-12-05 06:08:34",
                },
            },
        }}}, as_of=date(2026, 12, 8))

    assert metrics["data_source"] == "腾讯行情"
    assert metrics["financial_report_source"] == "东方财富 F10 主要指标"
    assert metrics["financial_report_date"] == "2026-09-30"
    assert metrics["debt_ratio_pct"] == 53.92
    assert metrics["financial_cashflow_source"] == "东方财富经营现金流接口"
