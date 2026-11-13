import datetime as dt

from analysis.stock_health import extract_health_metrics


AS_OF = dt.date(2026, 10, 23)


def _collected(indicator_date=None, report_date=None, update_time=None):
    return {
        "comprehensive": {
            "fundamental_data": {
                "financial_indicators": {
                    "data_as_of": indicator_date,
                    "data_source": "eastmoney",
                    "pe_ttm": 12.5,
                },
                "financial_reports": {"report_date": report_date},
                "update_time": update_time,
            }
        }
    }


def test_health_date_prefers_valid_indicator_snapshot_date():
    health = extract_health_metrics(
        _collected("2026-10-22 15:00:00", "2026-09-30", "2026-10-23T08:00:00"),
        as_of=AS_OF,
    )

    assert health["data_as_of"] == "2026-10-22"
    assert health["data_as_of_status"] == "valid"
    assert health["data_as_of_selected_from"] == "indicator"
    assert health["data_as_of_raw"] == "2026-10-22 15:00:00"


def test_health_date_falls_back_when_indicator_date_is_future():
    health = extract_health_metrics(
        _collected("2026-10-24", "2026-09-30", "2026-10-23T08:00:00"),
        as_of=AS_OF,
    )

    assert health["data_as_of"] == "2026-09-30"
    assert health["data_as_of_status"] == "invalid_or_future"
    assert health["data_as_of_selected_from"] == "report"
    assert health["data_as_of_selected_raw"] == "2026-09-30"
    assert health["data_as_of_candidates_raw"] == {
        "indicator": "2026-10-24",
        "report": "2026-09-30",
        "update": "2026-10-23T08:00:00",
    }


def test_health_date_keeps_invalid_raw_value_without_fabricating_a_date():
    health = extract_health_metrics(
        _collected("26121015", "not-a-date", "2026-10-24"),
        as_of=AS_OF,
    )

    assert health["data_as_of"] is None
    assert health["data_as_of_status"] == "invalid_or_future"
    assert health["data_as_of_raw"] == "26121015"
    assert health["data_as_of_selected_from"] is None
    assert health["data_as_of_selected_raw"] is None


def test_inconsistent_float_market_cap_is_hidden_and_reported():
    collected = _collected("2026-10-22")
    indicators = collected["comprehensive"]["fundamental_data"]["financial_indicators"]
    indicators.update({"total_market_cap": 100_000_000_000,
                       "circulation_market_cap": 120_000_000_000})
    health = extract_health_metrics(collected, as_of=AS_OF)
    assert health["total_market_cap_yi"] == 1000.0
    assert health["float_market_cap_yi"] is None
    assert any("流通市值高于总市值" in item for item in health["data_quality_warnings"])

