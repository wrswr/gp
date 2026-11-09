# C6 F3/F4 focused revalidation — 2026-11-07

## Result

Current development-source focused tests completed: **72 passed + 2 subtests passed, 0 failures/errors/skips**, exit code 0, across the nine listed test files. The run used the local project virtual environment and did not contact external hosts, read the production database, start a service/container/collector, or modify data. Before/after source-and-test hash manifests show no drift.

This is deterministic local test evidence only. It verifies source-admission, immutable-input reading, integrity checks, preregistration/statistics helpers, and Qlib replay parsing contracts. It does not verify the provider's real rights, prove historical point-in-time membership/action lineage, admit any downloaded market-data bundle, or confirm actual Lumo forecast performance.

## Exact test denominator

- `tests/test_c6_daily_evidence_resolver.py`
- `tests/test_daily_forecast_input_reader.py`
- `tests/test_c6_daily_input_admission.py`
- `tests/test_c6_f4_verify_public_data.py`
- `tests/test_c6_f4_confirmatory_statistics.py`
- `tests/test_c6_f4_preregistered_slots.py`
- `tests/test_c6_f4_extended_qlib_eval_helpers.py`
- `tests/test_c6_f4_extended_p3_replay.py`
- `tests/test_c6_f4_daily_qlib_probe.py`

Command: `E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest -q` followed by the nine paths above, from `E:\lumo-trade`.

## Preserved raw evidence

- Full pytest log: `lab_tmp/c6_f3_f4_revalidation_20261107_run01/pytest.log`, SHA-256 `2b83d0cb1541ff8353f928af510686d85d6c93c712a55dbd8eec0691ea79a346`
- Execution record: `lab_tmp/c6_f3_f4_revalidation_20261107_run01/execution.json`, SHA-256 `d79966a80a220bd67c4268443c3406cdcd42ae3c6e52985a6fc32946db11f447`
- Before source/test hashes: `source-test-hashes-before.json`, SHA-256 `55fdca580dd8783719c5d2a4381ee4b3c729f2432eb18a2f34fcfdc780246064`
- After source/test hashes: `source-test-hashes-after.json`, SHA-256 `55fdca580dd8783719c5d2a4381ee4b3c729f2432eb18a2f34fcfdc780246064`

## Acceptance state

F3 remains `not_accepted` because source-use rights, point-in-time membership/availability and complete adjustment/corporate-action evidence remain unresolved for the available bundles. F4 remains `not_confirmed`; retrospective Qlib replay is not a contemporaneous Lumo forecast archive or a matured 252-session prospective cohort. No forecast-effect claim is made.