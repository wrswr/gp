import re

from analysis.news_sentiment_collector import NewsSentimentCollector


def _collector_without_network():
    return NewsSentimentCollector.__new__(NewsSentimentCollector)


def test_sina_url_invalid_calendar_date_is_marked_missing():
    href = "https://news.example.invalid/5993-53-15/story.shtml"
    match = re.search(r"(\d{4}-\d{1,2}-\d{1,2})", href)

    assert match is not None
    assert match.group(1) == "5993-53-15"
    assert _collector_without_network()._normalize_date_str(match.group(1)) == ""


def test_sina_url_far_future_date_is_marked_missing():
    assert _collector_without_network()._normalize_date_str("5993-05-15") == ""


def test_sina_url_valid_date_is_preserved():
    assert _collector_without_network()._normalize_date_str("2026-10-22") == "2026-10-22"
