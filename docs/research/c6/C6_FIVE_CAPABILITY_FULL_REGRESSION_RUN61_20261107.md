# C6 five-capability current-source regression — run 61

Date: 2026-11-07 (Asia/Shanghai)

## Result

The serial, memory-bounded current-source regression passed:

- Python: 45 test files, **550/550 testcases passed**, zero failures, errors, or skips.
- Node UI contracts: 3 scripts, **25/25 scenarios passed** (candidate pool 9, daily forecast 12, after-hours quote 4).
- Hash verification: 102 source/test paths, zero missing files and zero before/after hash drift.
- Environment: offline test mode; fresh pytest subprocess per Python file; no market collection, live service, or production database access.

The earlier attempt-01 was aborted after 18/45 files because the harness omitted `tests/` from `PYTHONPATH`; that caused one sibling-fixture import error. Its logs and status record are retained. Attempt-02 adds the path and correctly aggregates child JUnit suites; it is the only valid run result.

## Evidence

- Manifest: `lab_tmp/c6_five_capability_regression_run61_20261107/attempt-02/manifest.json`, SHA-256 `237bb6da884f6024f7946ffdb1cb7dfb882889422cef254cdb79117492af9f3f`.
- Execution: `lab_tmp/c6_five_capability_regression_run61_20261107/attempt-02/execution.json`, SHA-256 `389d483fc088ed88950c9421e4ed02ece1588a6d5745fa82565342da28287afa`.
- Harness: `lab_tmp/c6_five_capability_regression_run61_20261107/run_manifest.py`, SHA-256 `16230e3261c9086909057bd347fe772d48e08a35141a44aed62547d3fefba0ba`.
- Aborted attempt record: `lab_tmp/c6_five_capability_regression_run61_20261107/attempt-01-status.json`, SHA-256 `c73769fab7f29f186e23df781d522a902afa1a14add6067692ecbb9d67882f25`.

## Acceptance boundary

This is current-code regression evidence for candidate snapshot retention, daily forecast/P3 adaptation, safe quote preview, and the F3/F4/F5 research contracts. It does not prove external source rights, full historical PIT/knowledge-time completeness, complete corporate-action lineage, or a genuine mature 252-session contemporaneous Lumo forecast cohort. F3 remains `not_accepted`; F4 effectiveness remains `not_confirmed`.

The post-run Chrome visual check was not completed: the Windows Computer Use helper stopped because it could not determine the current browser URL with sufficient confidence. The live app remains healthy at `127.0.0.1:7070`; the earlier run-60 API/page HTTP checks and this run's API/UI contract tests remain valid, but they do not substitute for a fresh visual rendering check.

After the regression, the live `/api/c6/research-summary` endpoint returned HTTP 200 and the container contained `data_store/c6_f4_research_summary.json`; the earlier missing-summary screenshot does not reproduce on the current `7070` deployment. The displayed summary is still explicitly retrospective (22 sessions, Qlib 0.9.5) and `not_confirmed`, not a current Lumo forecast cohort.
