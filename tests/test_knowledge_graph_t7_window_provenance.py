from research.knowledge_graph.view import render_snapshot_report


def test_three_windows_show_source_dates_and_unknown_reasons_safely():
    windows = {}
    for key, source in (("long_term", "source-long"), ("one_year", "source-year"), ("twenty_trading_days", "source-short")):
        windows[key] = {"status": "unknown", "coverage_status": "unknown", "start_date": "2026-01-01", "end_date": "2026-10-31", "source_ids": [source], "unknown_reasons": {"missing_<bar>": 1}}
    html = render_snapshot_report({"payload": {"metadata": {"time_windows": windows}}})
    assert all(source in html for source in ("source-long", "source-year", "source-short"))
    assert html.count("2026-01-01 至 2026-10-31") == 3
    assert html.count("missing_&lt;bar&gt;") == 3
    assert "missing_<bar>" not in html