from analysis.news_data_cleaner import clean_news_rows, normalize_record_date


def test_invalid_date_is_marked_but_original_row_is_preserved():
    report = clean_news_rows(
        [{"title": "士兰微公告", "date": "8471-63-70", "url": "https://example.test/a"}],
        kind="news",
    )

    row = report["rows"][0]
    assert len(report["rows"]) == 1
    assert row["raw_date"] == "8471-63-70"
    assert row["date"] == ""
    assert row["date_status"] == "invalid"
    assert "invalid_calendar_date" in row["cleaning_errors"]
    assert report["stats"]["input"] == 1
    assert report["stats"]["output"] == 1
    assert report["stats"]["invalid_dates"] == 1


def test_duplicate_and_missing_fields_are_retained_with_error_metadata():
    rows = [
        {"title": "同一公告", "date": "2026-11-10", "url": "https://example.test/a"},
        {"title": "同一公告", "date": "2026-11-10", "url": "https://example.test/a"},
        {"date": "2026-11-10", "url": "https://example.test/b"},
    ]
    report = clean_news_rows(rows, kind="announcements")

    assert len(report["rows"]) == 3
    assert report["rows"][1]["duplicate_of"] == 0
    assert "duplicate_row" in report["rows"][1]["cleaning_errors"]
    assert report["rows"][2]["title_status"] == "missing"
    assert "missing_title" in report["rows"][2]["cleaning_errors"]
    assert report["stats"]["duplicates"] == 1
    assert report["stats"]["missing_titles"] == 1


def test_non_mapping_input_is_wrapped_instead_of_dropped():
    report = clean_news_rows(["raw-provider-payload"], kind="news")

    assert len(report["rows"]) == 1
    assert report["rows"][0]["raw_record"] == "raw-provider-payload"
    assert "missing_title" in report["rows"][0]["cleaning_errors"]


def test_normalize_record_date_rejects_future_and_bad_calendar_values():
    from datetime import datetime

    now = datetime(2026, 11, 11, 12, 0, 0)
    assert normalize_record_date("2026-02-30", now=now)[1:] == ("invalid", "invalid_calendar_date")
    assert normalize_record_date("2027-01-01", now=now)[1:] == ("future", "future_date")


def test_collector_keeps_bad_provider_row_and_exposes_cleaning_report(monkeypatch):
    from analysis.news_sentiment_collector import NewsSentimentCollector

    collector = NewsSentimentCollector("600460")
    collector.disable_playwright_news = True
    monkeypatch.setattr(
        collector,
        "_scrape_news",
        lambda limit=20: [{
            "title": "士兰微公告",
            "date": "8471-63-70",
            "source": "fixture",
            "url": "https://example.test/news",
        }],
    )

    rows = collector.get_latest_news(limit=10)

    assert len(rows) == 1
    assert rows[0]["raw_date"] == "8471-63-70"
    assert rows[0]["date_status"] == "invalid"
    assert collector.last_cleaning_report["news"]["stats"]["invalid_dates"] == 1

