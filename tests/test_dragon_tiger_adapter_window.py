from __future__ import annotations

from analysis.investor_sentiment import InvestorSentimentAnalyzer
from data_store import dragon_tiger_coverage_repo
from data_store.dragon_tiger_adapter import _window


def test_dragon_tiger_window_counts_requested_open_sessions(monkeypatch):
    from data_store import calendar_repo

    open_days = [
        "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04",
        "2026-12-07", "2026-12-08",
    ]
    monkeypatch.setattr(calendar_repo, "open_days", lambda: open_days)

    start, end, sessions, deferred = _window({
        "review_day": "2026-12-07",
        "days": 5,
    })

    assert start.isoformat() == "2026-12-01"
    assert end.isoformat() == "2026-12-07"
    assert [day.isoformat() for day in sessions] == open_days[:5]
    assert deferred is False


def test_dragon_tiger_adapter_query_persists_verified_empty_coverage(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "dragon_tiger.sqlite"))

    import data_store.data_acquisition_adapter as acquisition

    query = {
        "status": "empty",
        "records": [],
        "captured_at": "2026-12-08T13:10:00+08:00",
        "providers": [
            {
                "source_id": "eastmoney_lhb",
                "status": "empty",
                "metadata": {
                    "query_start": "2026-11-17",
                    "query_end": "2026-12-07",
                    "query_complete": True,
                    "provider_rows": 80,
                },
                "error": None,
            },
            {
                "source_id": "sina_lhb",
                "status": "empty",
                "metadata": {
                    "query_start": "2026-11-17",
                    "query_end": "2026-12-07",
                    "query_complete": True,
                    "successful_sessions": 15,
                },
                "error": None,
            },
        ],
    }
    monkeypatch.setattr(acquisition, "acquire_dataset", lambda *args, **kwargs: query)

    analyzer = InvestorSentimentAnalyzer.__new__(InvestorSentimentAnalyzer)
    analyzer.stock_code = "600460"
    result = analyzer.get_dragon_tiger_list(days=15, review_day="2026-12-07")

    assert result["data_status"] == "verified_empty"
    assert result["has_records"] is False
    coverage = dragon_tiger_coverage_repo.get_for_review_day("600460", "2026-12-07")
    assert coverage["status"] == "verified_empty"
    assert coverage["query_complete"] == 1
    assert coverage["source_ids"] == ["eastmoney_lhb", "sina_lhb"]

