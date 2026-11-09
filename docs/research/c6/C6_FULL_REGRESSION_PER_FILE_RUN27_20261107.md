# C6 full deterministic regression — per-file memory-bounded run-27 (2026-11-07)

## Result

- Status: **PASS for the source-pinned deterministic regression only**.
- Manifest: `lab_tmp/c6_final_regression_20261106/run-27/full-regression/manifest.json`
- Manifest SHA-256: `120e550f60afab5e6a0ed98280fff43c43ed2a6391b2e22d13ddd1bddf66db7e`
- Execution: `lab_tmp/c6_final_regression_20261106/run-27/full-regression/execution.json`
- Original execution JSON SHA-256: `2bc72d39549d5aac86a8acbc163c1d985f28ca02455994eba46f155763f091c9`
- Reconciliation: `lab_tmp/c6_final_regression_20261106/run-27/full-regression/execution-reconciliation.json`
- Reconciliation SHA-256: `1bbae878f636d09b2440966672908d88bf3f0978d40526145d2947c6972ed614`
- Scope: 101 source/test paths; 44 Python test files; each Python file ran in a fresh sequential pytest subprocess; 3 Node UI scripts.
- Python: 483/483 testcases passed, plus 15/15 subtests passed; 0 failures, 0 errors, 0 skipped.
- Node: 25/25 scenarios passed (candidate 9, daily forecast 12, quote snapshot 4).
- Source hashes matched before and after execution: 0 drift.

## Memory-related previous attempt retained

The preceding monolithic run-26 remains preserved as a failed attempt. It reached the BaoStock intake test after 137 passing testcases and 5 passing subtests, then `research/c6_baostock_intake.py::sha256_file` raised `MemoryError` at `os.read(fd, 1 << 20)`; pytest also raised an internal `MemoryError` while formatting the failure. The same test passed 1/1 in a fresh process, and the complete 12-test `tests/test_c6_baostock_intake.py` file passed 12/12 in isolation. The per-file run-27 was introduced to bound process lifetime and avoid cross-file memory accumulation; all 44 files completed successfully.

Run-27's initial `execution.json` aggregation omitted the passed-subtest count (`python_subtests_passed=0`). The original file was retained unchanged. `execution-reconciliation.json` independently rehashed and checked every per-file log/JUnit and corrected the derived count to 15/15; it reports zero verification errors.

## What this proves and does not prove

This run verifies deterministic code contracts across the current C6 candidate snapshot, daily forecast/P3 adapter, quote-safety, F3/F4 evidence pipeline, archive/research summary, and application regression tests in the pinned development source state. It does not admit external market data, prove source-use rights or historical point-in-time membership/knowledge-time, establish adjustment/corporate-action semantics, exercise a real authenticated production deployment, or confirm forecast effectiveness.

BaoStock R02 remains exploratory: its latest crawl summary reports 5,252/5,252 bars but `formal_f3_acceptance=not_accepted`, adjustment-factor files 0, dividend-event files 0, provider knowledge timestamps absent, and historical PIT completeness/source rights unconfirmed. Keep all forecast-effect claims at `not_confirmed`; do not load this bundle into the trusted resolver or product runtime. The user is handling further data collection; no collector was restarted or modified in this run.

## Environment and execution controls

Tests used the local development virtualenv, `KRONOS_OFFLINE_TEST_MODE=1`, and sequential per-file subprocesses. No network collection, production data, live application services, or trading/order functions were used. Raw per-file logs/JUnit and Node logs are retained beside the manifest and execution records.
