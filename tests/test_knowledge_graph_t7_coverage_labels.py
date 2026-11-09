from research.knowledge_graph.view import render_snapshot_report


def test_window_coverage_status_labels_remain_distinct():
    windows = {
        "long_term": {"status": "available", "coverage_status": "complete"},
        "one_year": {"status": "available", "coverage_status": "partial"},
        "twenty_trading_days": {"status": "unknown", "coverage_status": "unknown"},
    }
    html = render_snapshot_report({"payload": {"metadata": {"time_windows": windows}}})
    assert "覆盖：覆盖完整" in html
    assert "覆盖：覆盖不完整" in html
    assert "覆盖：数据未知 / 尚无可信证据" in html