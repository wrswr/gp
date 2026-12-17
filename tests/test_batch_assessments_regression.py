"""Batch review diagnostics remain scoped to their own immutable job result."""
import pandas as pd
from unittest.mock import patch

from webui.services.stock_push_service import (
    normalize_security_identity_batch, summarize_identity_evidence_cutoff,
)

from tests.test_batch_result_links import _patch_review_detail_dependencies
import webui.core as core


def _job_details(job_id, diagnostics_by_code):
    return {
        "daily_reviews": {
            "by_code": {
                code: {
                    "candidate_diagnostics": {"job_id": job_id, "marker": marker},
                }
                for code, marker in diagnostics_by_code.items()
            },
        },
    }


def test_batch_candidate_diagnostics_do_not_leak_between_jobs(monkeypatch):
    _patch_review_detail_dependencies(monkeypatch)
    rows = pd.DataFrame([
        {"股票代码": "600460", "综合评分": 97.0},
        {"股票代码": "600519", "综合评分": 4.0},
    ])

    first, _ = core._stocks_from_result_df(
        rows, details=_job_details("job-a", {"600460": "candidate-a", "600519": "candidate-a2"}),
        stock_names={"600460": "士兰微", "600519": "贵州茅台"},
    )
    second, _ = core._stocks_from_result_df(
        rows.iloc[:1], details=_job_details("job-b", {"600460": "candidate-b"}),
        stock_names={"600460": "士兰微"},
    )

    assert [stock["candidate_diagnostics"] for stock in first] == [
        {"job_id": "job-a", "marker": "candidate-a"},
        {"job_id": "job-a", "marker": "candidate-a2"},
    ]
    assert second[0]["candidate_diagnostics"] == {"job_id": "job-b", "marker": "candidate-b"}
    assert all("decision_score" not in stock for stock in first + second)


def test_identity_evidence_and_batch_freeze_are_attached_to_each_review_row(monkeypatch):
    _patch_review_detail_dependencies(monkeypatch)
    proof = {
        "ts_code": "600460.SH", "identity_as_of": "2026-12-04",
        "identity_status": "verified_non_st", "is_st": False,
        "status_source": "tushare", "status_contract_id": "tushare-pro-stock-st-dated-v1",
        "status_evidence_sha256": "a" * 64,
        "status_available_at": "2026-12-04T16:00:00+08:00",
    }
    rows = pd.DataFrame([{"股票代码": "600460"}])
    stocks, _ = core._stocks_from_result_df(
        rows,
        stock_names={"600460": "士兰微"},
        identity_evidence_by_code={"600460": proof},
        market_observation_cutoff_at="2026-12-04T17:00:00+08:00",
    )
    assert stocks[0]["identity_evidence"] == proof
    assert stocks[0]["market_observation_cutoff_at"] == "2026-12-04T17:00:00+08:00"


def test_51_identity_mapping_survives_batch_assembly_and_cutoff_count(monkeypatch):
    # Synthetic 51-code fixture proves mapping and assembler wiring only; it is not historical acceptance.
    codes = ["600460", "600576", "000001", *[f"600{index:03d}" for index in range(100, 148)]]
    assert len(codes) == 51
    records = []
    expected_digests = {}
    for index, code in enumerate(codes, start=1):
        exchange = "SH" if code[0] in "69" else "SZ"
        digest = f"{index:064x}"
        expected_digests[code] = digest
        records.append({
            "ts_code": f"{code}.{exchange}", "code": code,
            "identity_as_of": "2026-12-14", "is_st": False,
            "source_id": "tushare", "source_contract_id": "tushare-pro-stock-st-dated-v1",
            "received_at": "2026-12-14T17:10:00+08:00", "response_sha256": digest,
        })

    with patch("webui.services.stock_push_service._in_sh_sz_universe", return_value=True):
        evidence, acquisition = normalize_security_identity_batch(
            {"status": "ready", "records": list(reversed(records))},
            requested_codes=list(reversed(codes)), target_day="2026-12-14",
        )
    assert acquisition["adapter_returned_record_count"] == 51
    assert acquisition["contract_valid_record_count"] == 51
    assert acquisition["rejected_record_count"] == 0

    _patch_review_detail_dependencies(monkeypatch)
    rows = pd.DataFrame([{"股票代码": code} for code in codes])
    stocks, _ = core._stocks_from_result_df(
        rows,
        stock_names={code: f"fixture-{code}" for code in codes},
        identity_evidence_by_code=evidence,
        market_observation_cutoff_at="2026-12-14T18:00:00+08:00",
    )
    assert len(stocks) == 51
    by_code = {stock["code"]: stock for stock in stocks}
    assert set(by_code) == set(codes)
    for code in codes:
        proof = by_code[code]["identity_evidence"]
        exchange = "SH" if code[0] in "69" else "SZ"
        assert proof["ts_code"] == f"{code}.{exchange}"
        assert proof["code"] == code
        assert proof["status_evidence_sha256"] == expected_digests[code]
        assert by_code[code]["market_observation_cutoff_at"] == "2026-12-14T18:00:00+08:00"

    cutoff = summarize_identity_evidence_cutoff(
        {code: by_code[code]["identity_evidence"] for code in codes},
        expected_as_of="2026-12-14",
        cutoff_at="2026-12-14T18:00:00+08:00",
    )
    assert cutoff["cutoff_checked_record_count"] == 51
    assert cutoff["accepted_record_count"] == 51
    assert cutoff["accepted_codes"] == sorted(codes)
