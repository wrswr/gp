import json

import pandas as pd

from analysis.batch_processor import BatchProcessor


def test_saved_batch_details_bind_job_request_market_pulse_and_score_states(tmp_path):
    evidence = {
        "version": "review-evidence-v2-source-verification",
        "stock_code": "002617",
        "valid_count": 0,
        "support_count": 0,
        "items": [{
            "id": "candidate-1", "title": "002617 事项待核",
            "original_text": "离线冻结摘要", "source": "Sina",
            "url": "https://example.invalid/item/1", "date": "1644-98-36",
            "published_raw": "1644-98-36", "provider": "sina-crawler",
            "collected_at": "2026-10-23T10:00:00+08:00",
            "direction": "neutral", "exclusion_reasons": ["日期格式异常"],
            "counted": False,
        }],
    }
    rows = pd.DataFrame([
        {"股票代码": "002617", "综合评分": None, "评分状态": "incomplete"},
        {"股票代码": "000001", "综合评分": 0, "评分状态": "complete"},
    ])
    details = {"passed": {"000001": {}}, "failed": {
        "002617": {"full_result": {"review_evidence": evidence}},
    }}
    context = {
        "job_id": "job-002617-test", "started_at": "2026-10-23T10:00:00+08:00",
        "request": {"stock_codes": ["002617", "000001"], "data_types": ["comprehensive"],
                    "filter_strategy": "balanced", "api_key": "must-not-be-saved"},
        "submitted_codes": ["002617", "000001"],
        "normalized_requested_codes": ["002617", "000001"],
        "executable_codes": ["002617", "000001"],
        "market_pulse": {
            "level": "unknown", "index_status": "partial",
            "index_coverage": {"available": 1, "expected": 4},
            "as_of": {"index": "2026-10-22"}, "degraded": {"index": False},
            "indices": [{"symbol": "sh000001", "pulse": "range", "close": 3000,
                         "records": [{"large_unneeded_payload": True}] }],
        },
    }

    _, json_path = BatchProcessor(enable_progress_bar=False).save_results(
        rows, details, output_dir=str(tmp_path), run_context=context,
    )
    saved = json.loads(json_path.read_text(encoding="utf-8"))

    assert json_path.name.endswith("_job-002617-test.json")
    assert saved["run_audit"]["job_id"] == "job-002617-test"
    assert saved["run_audit"]["schema_version"] == "batch-audit-v2"
    assert len(saved["run_audit"]["request_sha256"]) == 64
    assert saved["run_audit"]["code_flow"]["result_complete_after_exclusions"] is True
    assert saved["run_audit"]["code_flow"]["end_to_end_complete"] is True
    assert saved["run_audit"]["code_flow"]["counts"]["executable"] == 2
    assert saved["run_audit"]["code_flow"]["result_codes"] == ["002617", "000001"]
    assert saved["run_audit"]["request"].get("api_key") is None
    pulse = saved["run_audit"]["market_pulse"]
    assert pulse["index_status"] == "partial"
    assert pulse["index_coverage"] == {"available": 1, "expected": 4}
    assert pulse["as_of"]["index"] == "2026-10-22"
    assert "records" not in pulse["indices"][0]
    assert saved["rows"][0]["评分状态"] == "incomplete"
    assert saved["rows"][0]["综合评分"] is None
    assert saved["rows"][1]["评分状态"] == "complete"
    assert saved["rows"][1]["综合评分"] == 0
    item = saved["review_evidence"]["002617"]["items"][0]
    assert item["published_raw"] == "1644-98-36"
    assert item["provider"] == "sina-crawler"
    assert item["collected_at"] == "2026-10-23T10:00:00+08:00"


def _save_code_flow(
    tmp_path, rows, *, requested, executable, excluded=None, unverified=None,
    normalized=None, preflight_reasons=None, unverified_reasons=None,
    postprocess_excluded=None, postprocess_reasons=None, submitted=None,
):
    excluded_codes = [] if excluded is None else excluded
    unverified_codes = [] if unverified is None else unverified
    postprocess_codes = [] if postprocess_excluded is None else postprocess_excluded
    if preflight_reasons is None:
        preflight_reasons = {
            code: "outside_sh_sz_mainboard" for code in excluded_codes
        }
    if unverified_reasons is None:
        unverified_reasons = {
            code: "security_name_unverified" for code in unverified_codes
        }
    if postprocess_reasons is None:
        postprocess_reasons = {
            code: "duplicate_or_invalid_postprocess_row" for code in postprocess_codes
        }
    _, path = BatchProcessor(enable_progress_bar=False).save_results(
        pd.DataFrame([{"股票代码": code} for code in rows]),
        {},
        output_dir=str(tmp_path),
        run_context={
            "job_id": "code-flow-test",
            "request": {"stock_codes": requested},
            "submitted_codes": requested if submitted is None else submitted,
            "normalized_requested_codes": requested if normalized is None else normalized,
            "executable_codes": executable,
            "excluded_codes": excluded_codes,
            "preflight_exclusion_reasons": preflight_reasons,
            "unverified_codes": unverified_codes,
            "unverified_reasons": unverified_reasons,
            "postprocess_excluded_codes": postprocess_codes,
            "postprocess_exclusion_reasons": postprocess_reasons,
        },
    )
    return json.loads(path.read_text(encoding="utf-8"))["run_audit"]["code_flow"]


def test_code_flow_rejects_duplicate_result_rows(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460", "600460", "000001", None],
        requested=["600460", "000001"], executable=["600460", "000001"],
    )

    assert flow["result_row_count"] == 4
    assert flow["result_code_rows"] == ["600460", "600460", "000001", ""]
    assert flow["blank_result_rows"] == 1
    assert flow["result_codes"] == ["600460", "000001"]
    assert flow["duplicate_result_codes"] == ["600460"]
    assert flow["result_complete_after_exclusions"] is False
    assert flow["end_to_end_complete"] is False


def test_code_flow_fails_when_requested_code_has_no_execution_or_exclusion(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460"], requested=["600460", "000001"],
        executable=["600460"],
    )

    assert flow["unaccounted_requested_codes"] == ["000001"]
    assert flow["result_complete_after_exclusions"] is True
    assert flow["end_to_end_complete"] is False


def test_code_flow_accepts_explicitly_excluded_requested_code(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460"], requested=["600460", "000001"],
        executable=["600460"], excluded=["000001"],
    )

    assert flow["unaccounted_requested_codes"] == []
    assert flow["preflight_excluded_codes"] == ["000001"]
    assert flow["preflight_exclusion_reasons"] == {"000001": "outside_sh_sz_mainboard"}
    assert flow["result_complete_after_exclusions"] is True
    assert flow["end_to_end_complete"] is True


def test_code_flow_accepts_explicitly_unverified_requested_code(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460"], requested=["600460", "000002"],
        executable=["600460"], unverified=["000002"],
    )

    assert flow["unaccounted_requested_codes"] == []
    assert flow["unverified_reasons"] == {"000002": "security_name_unverified"}
    assert flow["end_to_end_complete"] is True


def test_code_flow_rejects_preflight_exclusion_without_reason(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460"], requested=["600460", "000001"],
        executable=["600460"], excluded=["000001"], preflight_reasons={},
    )

    assert flow["preflight_exclusion_reasons"] == {"000001": None}
    assert flow["preflight_exclusion_reason_missing_codes"] == ["000001"]
    assert flow["unaccounted_requested_codes"] == ["000001"]
    assert flow["end_to_end_complete"] is False


def test_code_flow_rejects_blank_or_unavailable_exclusion_reason(tmp_path):
    for index, reason in enumerate(("   ", "route_reason_unavailable")):
        flow = _save_code_flow(
            tmp_path / str(index), ["600460"],
            requested=["600460", "000001"], executable=["600460"],
            excluded=["000001"],
            preflight_reasons={"000001": reason},
        )

        assert flow["preflight_exclusion_reason_missing_codes"] == ["000001"]
        assert flow["end_to_end_complete"] is False


def test_code_flow_rejects_postprocess_exclusion_without_reason(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460"], requested=["600460", "000001"],
        executable=["600460", "000001"], postprocess_excluded=["000001"],
        postprocess_reasons={},
    )

    assert flow["postprocess_exclusion_reason_missing_codes"] == ["000001"]
    assert flow["missing_result_codes"] == ["000001"]
    assert flow["result_complete_after_exclusions"] is False
    assert flow["end_to_end_complete"] is False


def test_code_flow_accepts_postprocess_exclusion_with_reason(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460"], requested=["600460", "000001"],
        executable=["600460", "000001"], postprocess_excluded=["000001"],
        postprocess_reasons={"000001": "duplicate_result_removed_after_scoring"},
    )

    assert flow["postprocess_exclusion_reasons"] == {
        "000001": "duplicate_result_removed_after_scoring"
    }
    assert flow["missing_result_codes"] == []
    assert flow["result_complete_after_exclusions"] is True
    assert flow["end_to_end_complete"] is True


def test_code_flow_rejects_submitted_code_missing_from_normalized_request(tmp_path):
    flow = _save_code_flow(
        tmp_path, ["600460"], requested=["600460", "000001"],
        submitted=["600460", "000001"], normalized=["600460"],
        executable=["600460"],
    )

    assert flow["submitted_to_normalized_unaccounted_codes"] == ["000001"]
    assert flow["counts"]["submitted_to_normalized_unaccounted"] == 1
    assert flow["end_to_end_complete"] is False
