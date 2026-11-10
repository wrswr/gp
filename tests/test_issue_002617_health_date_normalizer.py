import json
from datetime import date
from pathlib import Path

from analysis.stock_health import extract_health_metrics


def _frozen_cases():
    fixture_path = (
        Path(__file__).resolve().parents[2]
        / "issue_002617_current_source_rebase_v3"
        / "fixtures.json"
    )
    return json.loads(fixture_path.read_text(encoding="utf-8"))


def test_frozen_invalid_health_date_falls_back_to_report_date():
    frozen = _frozen_cases()
    case = next(
        item for item in frozen["cases"]
        if item["name"] == "invalid_indicator_date_with_report_fallback"
    )
    collected = {"comprehensive": {"fundamental_data": case["input"]}}

    result = extract_health_metrics(
        collected,
        as_of=date.fromisoformat(frozen["as_of"]),
    )

    assert result["data_as_of"] == case["expected"]["data_as_of"] == "2026-09-30"
    assert result["data_as_of_status"] == "invalid_or_future"
    assert result["data_as_of_raw"] == "2612-01-18 21:58:25"
    assert result["data_as_of_selected_from"] == "report"
    assert result["data_as_of_selected_raw"] == "2026-09-30"


def test_frozen_valid_health_date_is_preserved():
    frozen = _frozen_cases()
    case = next(item for item in frozen["cases"] if item["name"] == "valid_indicator_date")
    collected = {"comprehensive": {"fundamental_data": case["input"]}}

    result = extract_health_metrics(
        collected,
        as_of=date.fromisoformat(frozen["as_of"]),
    )

    assert result["data_as_of"] == "2026-10-22"
    assert result["data_as_of_status"] == "valid"
    assert result["data_as_of_selected_from"] == "indicator"
