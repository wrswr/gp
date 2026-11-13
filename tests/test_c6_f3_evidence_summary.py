import hashlib
import importlib
import json
import sys
from pathlib import Path

import pytest

from analysis import c6_f3_evidence_summary as summary_reader
from analysis.c6_f3_evidence_summary import load_c6_f3_evidence_summary


def test_f3_reader_returns_hash_pinned_exploratory_aggregate():
    root = Path(__file__).resolve().parents[1]
    payload = load_c6_f3_evidence_summary(root)

    assert payload["formal_f3_acceptance"] == "not_accepted"
    assert payload["effect_status"] == "not_confirmed"
    assert payload["scope"]["coverage_rows"] == 100 * 261
    assert payload["scope"]["observed_bar_rows"] + payload["scope"]["outside_provider_snapshot_rows"] == 26100
    assert payload["scope"]["missing_member_bars"] == 0
    assert payload["scope"]["snapshot_membership_mismatches"] == 0
    assert payload["adjustments_and_events"]["reconciled_factor_date_categories"] == {
        "cash_dividend_ex_dates": 3,
        "restructuring_or_capital_conversion_resumptions": 2,
        "initial_listings": 2,
    }
    artifact = root / "data_store" / "c6_f3_evidence_summary.json"
    assert payload["summary_sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()


def test_f3_reader_exposes_runner_execution_without_upgrading_acceptance():
    payload = load_c6_f3_evidence_summary(Path(__file__).resolve().parents[1])
    runner = payload["runner_execution"]

    assert runner["status"] == "execution_verified"
    assert runner["qlib_version"] == "0.9.7"
    assert runner["forecast_expected"] == runner["forecast_verified"] == 3866
    assert runner["acceptance_status"] == "not_accepted"
    assert runner["effect_status"] == "not_confirmed"
    assert runner["trading_artifacts_allowed"] is False
    assert runner["result_sha256"] == summary_reader.RUNNER_RESULT_SHA256
    assert runner["receipt_sha256"] == summary_reader.RUNNER_RECEIPT_SHA256
    assert payload["gates"]["r05_qlib_runner_execution"] == "execution_verified"


def test_f3_reader_exposes_run72_raw_intake_audit_with_open_acceptance_gates():
    payload = load_c6_f3_evidence_summary(Path(__file__).resolve().parents[1])
    audit = payload["raw_intake_audit"]

    assert audit["audit_run"] == "run-72"
    assert audit["audit_status"] == "passed_for_selected_exploratory_scope"
    assert audit["checked_artifacts"] == 5815
    assert audit["bar_instrument_files"] == 5252
    assert audit["bar_rows"] == 1_355_877
    assert audit["universe_snapshots"] == 261
    assert audit["universe_snapshot_rows"] == 1_880_509
    assert audit["same_date_membership_gaps"] == 0
    assert audit["provider_data_use_rights"] == "not_independently_confirmed"
    assert audit["historical_point_in_time_completeness"] == "not_proven"
    assert audit["provider_publication_or_knowledge_time"] == "not_provided"
    assert audit["formal_f3_acceptance"] == payload["formal_f3_acceptance"] == "not_accepted"
    assert audit["prospective_forecast_effect"] == payload["effect_status"] == "not_confirmed"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("checked_artifacts", 5814),
        ("same_date_membership_gaps", 1),
        ("provider_data_use_rights", "confirmed"),
        ("historical_point_in_time_completeness", "proven"),
        ("prospective_forecast_effect", "confirmed"),
        ("audit_report_sha256", "0" * 64),
    ],
)
def test_f3_reader_rejects_raw_audit_mismatch_or_gate_upgrade(tmp_path, monkeypatch, field, value):
    source_root = Path(__file__).resolve().parents[1]
    source = source_root / "data_store" / "c6_f3_evidence_summary.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["raw_intake_audit"][field] = value
    mutated = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    target = tmp_path / "data_store" / source.name
    target.parent.mkdir()
    target.write_bytes(mutated)
    monkeypatch.setattr(summary_reader, "SUMMARY_SHA256", hashlib.sha256(mutated).hexdigest())

    with pytest.raises(ValueError, match="contract_invalid"):
        summary_reader.load_c6_f3_evidence_summary(tmp_path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("effect_status", "confirmed"),
        ("acceptance_status", "accepted"),
        ("trading_artifacts_allowed", True),
        ("forecast_verified", 3865),
        ("result_sha256", "0" * 64),
        ("receipt_sha256", "0" * 64),
    ],
)
def test_f3_reader_rejects_runner_contract_upgrade(tmp_path, monkeypatch, field, value):
    source_root = Path(__file__).resolve().parents[1]
    source = source_root / "data_store" / "c6_f3_evidence_summary.json"
    payload = json.loads(source.read_text(encoding="utf-8"))
    payload["runner_execution"][field] = value
    mutated = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    target = tmp_path / "data_store" / source.name
    target.parent.mkdir()
    target.write_bytes(mutated)
    monkeypatch.setattr(summary_reader, "SUMMARY_SHA256", hashlib.sha256(mutated).hexdigest())

    with pytest.raises(ValueError, match="contract_invalid"):
        summary_reader.load_c6_f3_evidence_summary(tmp_path)


def test_f3_reader_fails_closed_when_artifact_changes(tmp_path):
    source_root = Path(__file__).resolve().parents[1]
    source = source_root / "data_store" / "c6_f3_evidence_summary.json"
    target = tmp_path / "data_store" / source.name
    target.parent.mkdir()
    target.write_bytes(source.read_bytes() + b" ")

    with pytest.raises(ValueError, match="integrity_mismatch"):
        load_c6_f3_evidence_summary(tmp_path)


@pytest.fixture
def robyn_module(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("KRONOS_DISABLE_QUANT_RADAR_AUTOSAVE", "1")
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)
    module = importlib.import_module("webui.robyn_app")
    yield module
    sys.modules.pop("webui.robyn_app", None)
    sys.modules.pop("webui.core", None)


def test_f3_api_and_page_expose_pinned_safe_status(robyn_module):
    from robyn.testing import TestClient

    expected = ("GET", "/api/c6/f3-evidence-summary")
    native = {(row["method"], row["route"]) for row in robyn_module.get_native_route_manifest()}
    assert expected in native

    with TestClient(robyn_module.app) as client:
        page = client.get("/research/c6")
        response = client.get("/api/c6/f3-evidence-summary")

    assert page.status_code == 200
    assert "F3 数据源证据状态" in page.text
    assert response.status_code == 200
    payload = response.json()
    assert payload["formal_f3_acceptance"] == "not_accepted"
    assert payload["effect_status"] == "not_confirmed"
    assert payload["raw_intake_audit"]["audit_run"] == "run-72"
    assert payload["raw_intake_audit"]["formal_f3_acceptance"] == "not_accepted"
    assert payload["summary_sha256"] == load_c6_f3_evidence_summary(
        robyn_module.webui_core.PROJECT_ROOT_PATH
    )["summary_sha256"]


def test_f3_api_sanitizes_artifact_path_errors(robyn_module, monkeypatch):
    from robyn.testing import TestClient

    secret_path = r"E:\private\deployment\data_store\c6_f3_evidence_summary.json"

    def missing(_root):
        raise FileNotFoundError(2, "No such file or directory", secret_path)

    monkeypatch.setattr(robyn_module, "load_c6_f3_evidence_summary", missing)
    with TestClient(robyn_module.app) as client:
        response = client.get("/api/c6/f3-evidence-summary")

    assert response.status_code == 503
    assert response.json() == {
        "success": False,
        "error": "c6_f3_evidence_summary_unavailable",
    }
    assert secret_path not in response.text


def test_f3_page_renders_data_only_through_text_content_and_fails_closed():
    root = Path(__file__).resolve().parents[1]
    page = (root / "webui" / "templates" / "c6_research.html").read_text(encoding="utf-8")
    assert "fetch('/api/c6/f3-evidence-summary'" in page
    assert "li.textContent = text" in page
    assert "F3 只读摘要暂不可用；开发环境仍可使用本地已取得的数据，历史回放证据待补。" in page
    assert "开发使用状态：可用；历史时点回放：待核验；预测效果：待成熟样本确认。" in page
    assert "PIT 只表示历史锚点当时能否取得数据；未核验只限制历史回放结论" in page
    assert 'id="c6F3RunnerStatus"' in page
    assert 'id="c6F3RunnerHash"' in page
    assert "setText('c6F3RunnerHash', runner.result_sha256);" in page
    assert 'id="c6F3RawIntakeScope"' in page
    assert 'id="c6F3RawIntakeHash"' in page
    assert "setText('c6F3RawIntakeHash', raw.audit_report_sha256);" in page
    assert "R05 已采集范围审计（非全市场、非随机样本）" in page
    assert "R05 原始采集包审计不可用；未展示未经核验的数据。" in page
    assert "runner.forecast_verified !== 3866" in page
    assert "grid-template-columns:minmax(0,1fr)" in page
    assert "#c6F3EvidenceHash,#c6F3RunnerHash { overflow-wrap:anywhere; word-break:break-all; }" in page


def test_f3_summary_is_packaged_without_bundling_raw_intake():
    root = Path(__file__).resolve().parents[1]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    ignore_rules = {
        line.strip()
        for line in (root / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }

    assert "COPY . /app" in dockerfile
    assert (root / "data_store" / "c6_f3_evidence_summary.json").is_file()
    assert "data_store/" not in ignore_rules
    assert "lab_tmp/" in ignore_rules
