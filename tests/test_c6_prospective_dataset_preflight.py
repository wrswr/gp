from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import sys

from scripts import research_c6_prospective_dataset_preflight as preflight

_TESTS_ROOT = str(Path(__file__).resolve().parent)
if _TESTS_ROOT not in sys.path:
    sys.path.insert(0, _TESTS_ROOT)
from test_c6_prospective_forecast_contract import _manifest, _rows


def _write_package(root: Path) -> tuple[Path, Path]:
    manifest = _manifest()
    rows = _rows(manifest)
    manifest_path = root / "manifest.json"
    rows_path = root / "rows.jsonl"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    rows_path.write_text(
        "".join(json.dumps(row, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":")) + "\n" for row in rows),
        encoding="utf-8",
        newline="",
    )
    return manifest_path, rows_path


def test_preflight_streams_package_and_never_claims_effectiveness(tmp_path):
    manifest_path, rows_path = _write_package(tmp_path)

    report = preflight.build_report(manifest_path, rows_path)

    assert report["validation_status"] == "contract_validated"
    assert report["acceptance_status"] == "not_accepted"
    assert report["effect_status"] == "not_confirmed"
    assert report["execution_performed"] is False
    assert report["network_accessed"] is False
    assert report["denominator"]["requested"] == 12
    assert report["denominator"]["rows"] == 12
    assert report["denominator"]["denominator_conserved"] is True
    assert report["rows_file_sha256"] == hashlib.sha256(rows_path.read_bytes()).hexdigest()


def test_cli_writes_fresh_receipt_and_refuses_to_overwrite(tmp_path):
    manifest_path, rows_path = _write_package(tmp_path)
    report_path = tmp_path / "receipt.json"
    stdout, stderr = io.StringIO(), io.StringIO()

    with redirect_stdout(stdout), redirect_stderr(stderr):
        first = preflight.main([
            "--manifest", str(manifest_path),
            "--rows-jsonl", str(rows_path),
            "--report", str(report_path),
        ])
    assert first == 0
    assert "contract_only=true" in stdout.getvalue()
    assert "effect_status=not_confirmed" in stdout.getvalue()
    saved = report_path.read_bytes()
    decoded = json.loads(saved)
    assert decoded["acceptance_status"] == "not_accepted"

    with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
        second = preflight.main([
            "--manifest", str(manifest_path),
            "--rows-jsonl", str(rows_path),
            "--report", str(report_path),
        ])
    assert second == 2
    assert report_path.read_bytes() == saved


def test_preflight_rejects_duplicate_jsonl_keys_without_receipt(tmp_path):
    manifest_path, rows_path = _write_package(tmp_path)
    text = rows_path.read_text(encoding="utf-8")
    text = text.replace('"security_id":"AAA"',
                        '"security_id":"AAA","security_id":"FAKE"', 1)
    rows_path.write_text(text, encoding="utf-8", newline="")

    try:
        preflight.build_report(manifest_path, rows_path)
    except preflight.contract.ForecastContractError as exc:
        assert exc.code == "jsonl_duplicate_json_key"
    else:
        raise AssertionError("duplicate JSON key was accepted")

