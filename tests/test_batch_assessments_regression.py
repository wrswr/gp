"""Batch review diagnostics remain scoped to their own immutable job result."""
import pandas as pd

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
