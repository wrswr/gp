import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from research.ashare_condition_interval_audit import audit, digest, interval_metrics


def fixture():
    cases, rows = [], []
    for index, day in enumerate(("02", "02", "03", "03")):
        code = ("600000", "000001", "600000", "000001")[index]
        anchor = f"2026-11-{day}T10:00:00+08:00"
        target = f"2026-11-{day}T10:30:00+08:00"
        cases.append({"case_id": str(index), "code": code, "anchor_at": anchor,
                      "target_at": target, "conditions": {"regime": "neutral"}})
        rows.append({"case_id": str(index), "status": "scored", "actual_pp": 0.,
                     "forecast_created_at": anchor, "candidate_available_at": anchor,
                     "baseline_available_at": anchor, "conditions_available_at": anchor,
                     "label_available_at": target,
                     "candidate_interval_pp": [-1., 1.], "baseline_interval_pp": [-2., 2.]})
    protocol = {"schema_version": "ashare-condition-interval-v1", "alpha": .2, "data_kind": "synthetic",
                "registered_at": "2026-11-01T00:00:00+08:00",
                "evaluated_at": "2026-11-04T00:00:00+08:00",
                "hypothesis": "Synthetic fixture only; narrower intervals may lose coverage.",
                "target_definition": "30 trading minute endpoint return, percentage points",
                "price_basis": "unadjusted", "candidate_version": "fixture-c1",
                "baseline_version": "fixture-b0", "condition_names": ["regime"], "cases": cases}
    return protocol, rows


def run(protocol, rows):
    return audit(protocol, rows, expected_protocol_sha256=digest(protocol))


def test_interval_score_penalizes_wide_and_undercover_intervals():
    assert interval_metrics(0, [-1, 1], .2)["interval_score_pp"] == 2
    assert interval_metrics(3, [-1, 1], .2)["interval_score_pp"] == 22
    assert interval_metrics(0, [-10, 10], .2)["interval_score_pp"] == 20


def test_day_weighting_and_missing_denominator():
    p, rows = fixture()
    rows[2]["candidate_interval_pp"] = [-4, 4]
    result = run(p, rows[:3])
    group = result["groups"][0]
    assert group["requested_count"] == 4
    assert group["paired_count"] == 3
    assert group["paired_coverage"] == .75
    assert group["state_counts"]["observation_missing"] == 1
    # Day gains are +2 and -4, so equal-day gain is -1; row mean would be 0.
    assert group["equal_day_means"]["paired_score_gain_pp"] == -1
    assert result["effect_status"] == "not_confirmed"
    assert not result["claims_trading_effect"]


@pytest.mark.parametrize("field,value", [
    ("forecast_created_at", "2026-11-02T10:30:00+08:00"),
    ("conditions_available_at", "2026-11-02T10:01:00+08:00"),
    ("candidate_available_at", "2026-11-02T10:01:00+08:00"),
    ("baseline_available_at", "2026-11-02T10:01:00+08:00"),
    ("label_available_at", "2026-11-02T10:29:00+08:00"),
    ("actual_pp", True), ("candidate_interval_pp", [2, -2]),
    ("candidate_interval_pp", [-1e308, 1e308]),
])
def test_invalid_rows_stay_in_denominator(field, value):
    p, rows = fixture()
    rows[0][field] = value
    group = run(p, rows)["groups"][0]
    assert group["requested_count"] == 4
    assert group["paired_count"] == 3
    assert sum(group["state_counts"].values()) == 4


def test_missing_baseline_does_not_give_candidate_a_different_sample():
    p, rows = fixture()
    del rows[0]["baseline_interval_pp"]
    assert run(p, rows)["groups"][0]["paired_count"] == 3


def test_missing_condition_bucket_is_visible():
    p, rows = fixture()
    p["cases"][3]["conditions"]["regime"] = "unknown"
    rows[3] = {"case_id": "3", "status": "source_missing"}
    group = next(g for g in run(p, rows)["groups"] if g["value"] == "unknown")
    assert group["requested_count"] == 1
    assert group["equal_day_means"] is None


def test_duplicate_and_unexpected_cases_rejected():
    p, rows = fixture()
    with pytest.raises(ValueError, match="unexpected_or_duplicate"):
        run(p, rows + [rows[0]])
    bad = copy.deepcopy(p)
    bad["cases"][1] = {**bad["cases"][0], "case_id": "another-id"}
    with pytest.raises(ValueError, match="duplicate_stock_anchor_target"):
        run(bad, rows)


def test_changed_protocol_and_nonfinite_input_rejected():
    p, rows = fixture()
    pin = digest(p)
    p["alpha"] = .1
    with pytest.raises(ValueError, match="protocol_hash_mismatch"):
        audit(p, rows, expected_protocol_sha256=pin)
    rows[0]["actual_pp"] = float("nan")
    with pytest.raises(ValueError):
        run(p, rows)


def test_cli_does_not_overwrite_and_marks_synthetic_result_unconfirmed(tmp_path):
    p, rows = fixture()
    (tmp_path / "p.json").write_text(json.dumps(p), encoding="utf-8")
    (tmp_path / "r.json").write_text(json.dumps(rows), encoding="utf-8")
    output = tmp_path / "result.json"
    script = Path(__file__).resolve().parents[1] / "scripts/audit_ashare_condition_intervals.py"
    command = [sys.executable, str(script), "--protocol", str(tmp_path / "p.json"),
               "--observations", str(tmp_path / "r.json"), "--protocol-sha256", digest(p),
               "--output", str(output)]
    subprocess.run(command, check=True, capture_output=True)
    original = output.read_bytes()
    assert json.loads(original)["effect_status"] == "not_confirmed"
    assert subprocess.run(command, capture_output=True).returncode != 0
    assert output.read_bytes() == original
