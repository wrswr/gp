"""I01-I08 runner. Default is preflight only; tests require coordinator authorization."""
from __future__ import annotations
import argparse, csv, hashlib, json, os, subprocess, sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1]
COORD = PACKAGE.parents[1]
WORKING = COORD / "intraday" / "working"
MANIFEST = PACKAGE / "t0_manifest.csv"
PATCH_MANIFEST = PACKAGE / "tests" / "intraday_i01_i08_patch_manifest_20261023.csv"
TEST_MAP = WORKING / "tests" / "fixtures" / "intraday_i01_i08_test_map.json"
PROVENANCE = "webui/services/intraday_data_provenance.py"
JOURNAL = "webui/services/intraday_forecast_journal.py"
PREDICTION = "webui/services/intraday_prediction_service.py"
CALIBRATED = "analysis/intraday_calibrated_model.py"
DB = "data_store/connection.py"
EXPECTED_T0 = {
    PROVENANCE: "7008D4D4959B343BD61E7DFBCCF161FD285DD8FFA5C125F1EAD2EE8D1E8AF770",
    JOURNAL: "5824B64471189C78F7EA7C5BEAF595880EF05C0F9A385CC4A49DF0ADFEF6C190",
    PREDICTION: "34D267D1C46743958E636C2891CF62C4F6E38EB355C232F5148D611E9482B053",
    CALIBRATED: "1912F71836B9FE08EEE52978143A28EC2B878DAC46148AA0A723EC81ABEDD91E",
}
T0_MANIFEST_PATHS = {
    PROVENANCE: "implementation/" + PROVENANCE,
    JOURNAL: "implementation/" + JOURNAL,
    PREDICTION: "implementation/" + PREDICTION,
    CALIBRATED: "dependencies/" + CALIBRATED,
}


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest().upper()


def read_manifest(path: Path) -> dict[str, str]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row["relative_path"].replace("\\", "/"): row["sha256"].upper()
                for row in csv.DictReader(stream)}


def preflight(treatment: bool) -> list[str]:
    errors: list[str] = []
    if not WORKING.is_dir():
        return [f"working root missing: {WORKING}"]
    t0_rows = read_manifest(MANIFEST)
    patch_rows: dict[str, str] = {}
    if treatment:
        if not PATCH_MANIFEST.is_file():
            errors.append(f"treatment patch manifest missing: {PATCH_MANIFEST}")
        else:
            patch_rows = read_manifest(PATCH_MANIFEST)
            for relative, expected_hash in patch_rows.items():
                candidate = WORKING / Path(relative)
                if not candidate.is_file():
                    errors.append(f"treatment manifest file missing: {relative}")
                elif sha(candidate) != expected_hash:
                    errors.append(f"treatment manifest hash mismatch: {relative}")
    for rel, expected_t0 in EXPECTED_T0.items():
        manifest_path = T0_MANIFEST_PATHS[rel]
        t0_path = PACKAGE / Path(manifest_path)
        if (not t0_path.is_file() or sha(t0_path) != expected_t0
                or t0_rows.get(manifest_path) != expected_t0):
            errors.append(f"read-only T0 source/manifest mismatch: {manifest_path}")
        working_path = WORKING / Path(rel)
        if not working_path.is_file():
            errors.append(f"required working module missing: {rel}")
            continue
        expected_working = patch_rows.get(rel, expected_t0) if treatment else expected_t0
        if expected_working is None:
            errors.append(f"working file absent from selected manifest: {rel}")
        else:
            actual = sha(working_path)
            if actual != expected_working:
                errors.append(f"working hash mismatch {rel}: expected={expected_working} actual={actual}")
    for rel in (DB, "webui/services/__init__.py"):
        if not (WORKING / Path(rel)).is_file():
            errors.append(f"missing import isolation dependency: {rel}")
    try:
        mapping = json.loads(TEST_MAP.read_text(encoding="utf-8-sig"))
        fixture = WORKING / "tests" / "fixtures" / "intraday_i01_i08_fixtures.json"
        if not fixture.is_file():
            errors.append(f"I01-I08 fixture missing from working tree: {fixture}")
        for case in mapping.get("tests", []):
            test_file = WORKING / case.get("module", "")
            if not test_file.is_file():
                errors.append(f"mapped test module missing: {case.get('id')} {test_file}")
                continue
            source = test_file.read_text(encoding="utf-8-sig")
            for fn in case.get("functions", []):
                if f"def {fn}(" not in source:
                    errors.append(f"mapped test function missing: {case.get('id')}::{fn}")
    except Exception as exc:
        errors.append(f"test map/fixture preflight failed: {type(exc).__name__}: {exc}")
    probe = r'''import importlib, pathlib
mods=['webui.services.intraday_data_provenance','webui.services.intraday_forecast_journal','webui.services.intraday_prediction_service','analysis.intraday_calibrated_model','data_store.connection']
root=pathlib.Path.cwd().resolve()
for name in mods:
 m=importlib.import_module(name); p=pathlib.Path(m.__file__).resolve()
 if not p.is_relative_to(root): raise SystemExit(f'IMPORT_ESCAPE {name} {p} root={root}')
 print(f'IMPORT_OK {name} {p}')
'''
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    proc = subprocess.run([sys.executable, "-c", probe], cwd=WORKING, env=env, text=True, capture_output=True)
    if proc.returncode:
        errors.append("module import-origin check failed: " + proc.stderr.strip())
    else:
        print(proc.stdout, end="")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--treatment", action="store_true", help="validate patched working files against patch manifest")
    args = parser.parse_args()
    errors = preflight(args.treatment)
    if errors:
        print(json.dumps({"preflight": "failed", "errors": errors}, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    mapping = json.loads(TEST_MAP.read_text(encoding="utf-8-sig"))
    cases = mapping.get("tests", [])
    ids = [case.get("id") for case in cases]
    if len(ids) != 8 or sorted(ids) != [f"I{i:02d}" for i in range(1, 9)]:
        print("test map must contain each I01-I08 exactly once", file=sys.stderr)
        return 3
    for case in cases:
        if not case.get("functions") or not case.get("fixture_case_id") or not case.get("expected"):
            print(f"incomplete mapping: {case.get('id')}", file=sys.stderr)
            return 3
    mode = "treatment" if args.treatment else "baseline"
    if not args.execute:
        print(json.dumps({"preflight": "passed", "mode": mode + "_no_tests_run", "working_root": str(WORKING),
            "cases": [{"id": c["id"], "expected": c["expected"], "actual": "NOT_RUN",
                       "reason": "test execution has not been authorized/run", "exit_code": None} for c in cases]},
            ensure_ascii=False, indent=2))
        return 0
    if os.environ.get("INTRADAY_SERIAL_WINDOW") != "1":
        print("refusing test execution: coordinator serial window not authorized", file=sys.stderr)
        return 4
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    env["TUSHARE_TOKEN"] = ""
    env["PYTHONPATH"] = str(WORKING)
    failures = []
    results = []
    for case in cases:
        test_file = WORKING / case["module"]
        for function in case["functions"]:
            command = [sys.executable, "-m", "pytest", "-q", f"{test_file}::{function}"]
            proc = subprocess.run(command, cwd=WORKING, env=env, text=True, capture_output=True)
            actual = "PASS" if proc.returncode == 0 else "FAIL"
            reason = "all assertions passed" if proc.returncode == 0 else (proc.stderr.strip() or proc.stdout.strip() or "test process exited nonzero")
            results.append({"id": case["id"], "function": function, "expected": case["expected"],
                            "actual": actual, "reason": reason, "exit_code": proc.returncode,
                            "stdout": proc.stdout, "stderr": proc.stderr})
            if proc.returncode:
                failures.append(f"{case['id']}::{function} exit={proc.returncode}")
    covered = {row["id"] for row in results if row["exit_code"] == 0}
    print(json.dumps({"mode": mode, "coverage_executed_ids": sorted(covered), "cases": results, "failures": failures},
                     ensure_ascii=False, indent=2))
    return 1 if failures or covered != set(ids) else 0

if __name__ == "__main__":
    raise SystemExit(main())
