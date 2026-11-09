# C6 account archive scope and deployment closeout — run-56 (2026-11-07)

## Change

- The read-only account evaluation now reports `total_validated_forecasts`, the newest selected evaluation window, the number evaluated, omitted count, and whether the account archive was truncated. Existing `list_forecasts()` remains a list-returning compatibility wrapper; its scan still validates every committed record and keeps only the bounded newest window in memory.
- Selection ordering now compares timezone-aware `generated_at` instants in UTC, then `forecast_id`, so different ISO offsets cannot make an older forecast appear newer.
- UI copy distinguishes account total from the latest 1,000-row evaluation window. Older responses without scope metadata display that the account total was not supplied; it is not guessed.
- Added regressions for 1,005 total / 1,000 evaluated, empty and exact-limit archives, corrupt omitted old records, mixed UTC offsets, and UI complete/truncated/legacy response cases.

## Review and source identity

The seven-file staged candidate was independently reviewed before merge. Review verified every original and candidate hash (14/14), bounded heap behavior, complete fail-closed validation, compatibility of `list_forecasts()`, and UI fallback behavior. The review also caught and required the mixed-timezone ordering fix and missing Node response fixture; both were fixed before final merge.

| File | SHA-256 after run-56 |
|---|---|
| `data_store/daily_forecast_repo.py` | `1d1292482606324ab48136ecfcf376476e5bbaaba42fc3f9187e90bd287124a9` |
| `webui/services/daily_forecast_evaluation_service.py` | `c454e82b0d71637feca929459e3662fee112ebc84121e3a7da408592b8754249` |
| `webui/static/lumo_c6_daily_forecast.js` | `c8e1cd3fdc9f9851dff1ebf863748082e9f31abe44fa866826d31cf992eeec06` |
| `tests/test_daily_forecast_evaluation_service.py` | `76680b8c25d12d9219a142c1ccee57dd94294dfd31be665cbf8663930c5928dd` |
| `tests/test_daily_forecast_repo.py` | `52c4294fb8325958695587ea8552a65d45b6a70915010f1ab4d220f6d6f39d30` |
| `tests/browser_c6_research_flow_smoke.py` | `c121e0d4fdbbde4c53bc8265251b7b66bf1458aafb5c6ea7ec0b22f4103d0759` |
| `tests/test_c6_daily_forecast_ui.cjs` | `d391ccd0cf4cca771f3d44d4c5985ef818ffc408fbe3d4f4783c392637f86085` |

The exact pre-merge originals are preserved under `lab_tmp/c6_archive_scope_run56_20261107/before/`; the earlier browser fixture before its additional mock fix is also retained under `before-harness-update/`.

## Verification

- Python targeted suite: **75 passed + 10 subtests passed**, zero failures/errors/skips, 31.58 seconds. JUnit denominator: 85 testcases. Includes repository, archive evaluation, F5 evaluator/summary, and daily forecast application tests.
- Node UI contract: **12 scenarios passed** (`C6_DAILY_FORECAST_UI_OK`).
- Chromium synthetic browser regression: **9 scenarios, 13 intercepted synthetic requests**, no page errors, no outside requests. The first attempt is retained as `browser-flow-initial-failed.log`; it exposed the browser harness missing a fixture for the page's F3 summary request. After adding that fixture, the test passed.
- Actual Docker-served Chromium check: **5 requests, all HTTP 200**, no page errors or external requests. Mobile 390px document width stayed 390px; 620px table stayed in its 312px scroll wrapper. Desktop document width stayed 1,440px.
- Rebuilt/recreated only the main `lumo-trade` Compose service with `--no-deps`; the new container is healthy at `127.0.0.1:7070`. Container ID `db83b8a5472903b4b300b83cfb385c21118d88b319e0e660f444ded3f57986aa`, image `sha256:a6bc63ff3ed9d24ca062da06c8422541d979a0ee92a405c30b986dcc8e4418c6`.

## Evidence and limits

Raw logs, JUnit XML, request results, and desktop/mobile screenshots are in this run directory. `run_manifest.json` records source and artifact hashes.

This closes the account archive denominator/window presentation defect for the deployed development build. It is synthetic/local contract and UI evidence only. **F3 remains `not_accepted`; F4 prediction effect remains `not_confirmed`; overall C6 remains not accepted.** No real provider/model request, market collection, production database read, trading action, or archive write was performed.

Next local code audit found two further account-evaluation correctness gaps to address separately: model grouping needs the archived `formula_version` / implementation hash identity, and mature-label scoring should enforce the same strict source/time/trading-status evidence used by the F5 evaluator. F3's R05-to-Qlib profile and P3 timing-adapter gaps are also still open. These are code tasks, not resolved by this run.