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
        "request": {"stock_codes": ["002617"], "data_types": ["comprehensive"],
                    "filter_strategy": "balanced", "api_key": "must-not-be-saved"},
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
    assert len(saved["run_audit"]["request_sha256"]) == 64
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
