# C6 current checkpoint — 2026-11-06

## Overall status

- Scope remains forecast-only: no quant buy/sell, portfolio construction, orders, or trade execution.
- Overall C6 is **not accepted**. Genuine forecast effect remains **not confirmed**.
- The implementation is substantially present in the development tree, but code/test completion does not waive external data, authenticated-session, deployment, or prospective-duration gates.
- The preceding checkpoint `C6_CURRENT_CHECKPOINT_20261105.md` remains preserved as the prior-day record.

## Five requested capabilities

| Capability | Current development evidence | Remaining gate |
|---|---|---|
| Candidate-query snapshots | Immutable candidate snapshots, full pre-display-limit matched-member denominator, account-scoped API/UI, synthetic route/browser tests. | Verify deployed authenticated identity/account isolation and trustworthy source/query-time provenance. |
| Daily forecast API/UI and P3/C6 adapter | Versioned adapters, daily API/UI, immutable forecast archive, deterministic/fixed-model smoke and fail-closed evidence resolver. | Run against an admitted trusted market-evidence bundle and a real non-production authenticated session; preserve distinct P3/F2 semantics. |
| Safe after-hours quote display | Quote card and model-input isolation contracts, synthetic browser/API coverage; source date and server receive time displayed separately. | Confirm the configured source actually supplies the intended after-hours quote and freeze session/adjustment semantics. |
| F3/F4 evidence chain | Streaming/hash-verifying import and preflight tools, BaoStock and AlphaDojo intake, Qlib adapters/runners. BaoStock round-robin R02 passed byte/receipt/row structural integrity checks on 2026-11-06, but has coverage exceptions recorded below. | Establish data-use basis, PIT membership and knowledge-time evidence, authoritative price/adjustment/corporate-action semantics, full intended-universe and delisted coverage, and feature availability/receive timestamps. R02 remains exploratory and outside the trusted resolver. |
| Genuine prospective effect | Immutable forecast/label archive, strict evaluator, denominator handling, preregistration and timestamp-integrity code/tests. | No qualifying contemporaneous Lumo forecast cohort with admitted input lineage and mature labels. After F3 admission, observe the registered 252 exchange-session confirmation period; retrospective or synthetic results cannot substitute. |

## Current full deterministic regression — run-22

Run: lab_tmp/c6_final_regression_20261106/run-22/full-regression/.

Run-22 covers two fail-closed F3 intake checks:
1. A trading-day universe snapshot with no nonempty source security code is rejected as UNIVERSE_TRADING_DAY_SNAPSHOT_EMPTY.
2. A selected member in a sample marked as equities must be explicitly classified as security_type_lookup=stock and is_sh_sz_stock_code=1; unknown/non-equity types are rejected as SAMPLE_SELECTION_MEMBER_NOT_EQUITY.

- 43 Python test files: 459 passed, 15 pytest subtests passed, 0 failures/errors/skips.
- Raw JUnit: 459 testcases, 0 failures, 0 errors, 0 skipped.
- 3 Node scripts: 23 scenarios passed (9 candidate-pool, 10 daily-forecast, 4 quote-snapshot).
- 96 source/test paths hashed before execution; 0 missing paths and 0 post-run drift.
- Python duration: 287.82 seconds.
- Manifest SHA-256: 61210dbd6162f42bceaeb580a59bc9af280ae8beb9425682a4d840483c2ac6ba.
- Execution JSON SHA-256: 3360860773848ce27292d78086aed2e6c38ccb29669771b5d00313b1394d8287.
- Pytest log / JUnit XML SHA-256: 7d3166e077933dcd2e45d5d7dc6b64fc5dae5030bfe7f5338a8d1253f9f28918 / 70aecc512745fb30465e5c0039c12788610e9354c15de1df64dbba786216bffc.
- Node log SHA-256: candidate be65665d254e7b77d02354297b0d1277500cda64474dcc071cc5763f8449fec2; daily forecast d98d1e5de5a07ffe0d0731ffb0abf2d226e0b0c812de63a300fe6fe9535bc37f; quote snapshot 247c787f56a3897c0198707173bd729e20db8a9161493072ed4887936847b636.
- Run-21, run-20, and earlier runs remain preserved. Run-22 used local deterministic fixtures; no market collection, production data, live services, or external network.

This confirms the code-level guards and current deterministic C6 regression only. It does not admit the BaoStock R02 bundle, establish source rights or PIT truth, prove real-user deployment behavior, or confirm forecast effect.

## BaoStock R02 intake result

Detailed read-only audit: `C6_F3_BAOSTOCK_ROUNDROBIN_R02_INTAKE_AUDIT_20261106.md` (SHA-256 `92b43d6390c5d0970d9cae99c1aeb8fae9b843a52f90fd4b31e08209828f6a1d`).

- 5,515 manifested artifacts (5,252 bars, 261 daily universe snapshots, 1 calendar, 1 security-basic file); 0 missing, hash, receipt, row-count, or partial-file discrepancies.
- Aggregate 3,234,986 rows: 1,355,877 bars, 1,869,679 universe, 400 calendar, 9,030 security-basic.
- Bar artifact row counts: 5,132 of 5,252 have 261 rows; 120 have fewer (minimum 2). A read-only cross-check against this bundle's security-basic dates and dated universe snapshots reconciles 92 to IPO-after-start coverage and 27 to delisted instruments absent from the outDate membership snapshot; 1 code, sh.516480, remains unclassified (no security-basic row, blank name/type unknown in membership, 3 bars). This is internal consistency only. One universe artifact, 2026-11-04, is zero-row although the calendar marks it open; run-22 rejects such empty trading-day snapshots and rejects selected equity-sample members whose snapshot type is unknown or non-equity.
- The current resume had 317 API calls, 0 error-marker lines, and `logout success!`; 927 retained retryable historical failure records remain preserved.
- `formal_f3_acceptance=not_accepted`; source rights, PIT/knowledge-time, and corporate-action/adjustment gates remain open. Do not load this bundle into the trusted resolver or use it to claim prediction accuracy.

## Next work, in dependency order

1. Classify or exclude sh.516480 from the intended stock universe, then resolve the BaoStock (or replacement) source-admission evidence. The bundle itself is not enough; preserve its exploratory status until rights, PIT/knowledge-time, and price/action semantics are supported.
2. On admission only, run the frozen F3 Linux/Qlib evidence runner and verify the resulting source/feature lineage; use a fresh one-time approval bound to exact current hashes if required.
3. Exercise the development API/UI through an authenticated non-production user/session against that admitted evidence; verify account isolation and quote/input separation.
4. Begin contemporaneous forecast and immutable input snapshots only after steps 1–3. Mature and evaluate preregistered outcomes after the full 252-session period.

The user is handling further data collection. Do not restart or mutate the BaoStock collector or this intake bundle.

## F5 summary error-handling closeout — run-23

- `/api/c6/research-summary` now emits stable safe error codes instead of raw filesystem exception text; the page maps unavailable/integrity errors to a safe Chinese message and remains fail-closed. Details and exact hashes: `C6_F5_SUMMARY_ERROR_HANDLING_RUN23_20261106.md`.
- Targeted F5 summary tests: 7 passed. Full deterministic C6 regression run-23: 43 Python files, 461 testcases passed plus 15 subtests, zero failures/errors/skips; three Node UI scripts (23 scenarios) passed; 96 hashed paths, zero post-run drift.
- Runtime remains behind source: read-only inspection found the active `lumo-trade:local` image on port 7070 was built 2026-10-20, does not contain `/app/data_store/c6_f4_research_summary.json`, and lacks the new API route. The container was not rebuilt/restarted. The separate browser port 18772 was not identified as this container.
- This resolves path disclosure, not summary availability. F5 visual/runtime acceptance still requires a fresh development image and a read-only browser/API check. F3/F4 evidence admission and genuine forecast-effect confirmation remain open.

## Current deterministic regression — run-24 (2026-11-06)

- Evidence report: `C6_F5_DOCKER_PACKAGE_RUN24_20261106.md`.
- 43 Python test files: 462 testcases passed, 15 subtests passed, 0 failures/errors/skips; 3 Node UI scripts / 23 scenarios passed.
- 99 manifest paths; zero post-run source drift. Full Docker package inspection passed for the pinned safe summary artifact and route; scratch/regression folders and dev virtualenv are excluded. The existing local runtime was not restarted.
- F5 code/package checks passed at run-24. Run-25 subsequently passed a read-only offline runtime and visual smoke against a fresh development image; see `C6_F5_OFFLINE_RUNTIME_RUN25_20261106.md`. Authenticated user workflows remain untested. Overall C6 remains not accepted: F3 source/PIT/action gates remain open and F4 forecast-effect status remains `not_confirmed`.


## Current F5 runtime and regression — run-25 (2026-11-06)

- Evidence report: C6_F5_OFFLINE_RUNTIME_RUN25_20261106.md.
- Fresh offline-test image and read-only /research/c6/summary API smoke passed; headless Chrome layout was visually reviewed and retains `not_confirmed`.
- Full deterministic regression: 43 Python files, 464 testcases + 15 subtests; 3 Node scripts / 23 scenarios; 99 hashed paths and zero drift. No failures, errors, or skips.
- This closes the run-24 pending image/page smoke gate only. It does not test a real authenticated workflow, admit F3 market data, or confirm forecast effect. Existing runtime was not restarted or deployed.

## Authenticated browser smoke — run-26 (2026-11-06)

- Evidence report: `C6_F5_AUTHENTICATED_BROWSER_SMOKE_RUN26_20261106.md`.
- Actual AuthService temporary accounts and Robyn TestClient handlers were exercised from Chromium. Candidate snapshot flow passed: denominator 120 = 42 included + 78 excluded + 0 not evaluated; 10 display rows; second account saw zero rows and cross-account detail returned 404 despite spoofed user identity inputs.
- Daily forecast flow passed the UI/auth/evaluation/preview checks and correctly failed closed: formal run 503, `not_confirmed`, with resolver intentionally disabled. Inputs and model response were synthetic/stubbed.
- Both flows had zero page errors and zero blocked-network attempts; desktop/mobile screenshots were captured. Harness-only setup failures are preserved in the run-26 report.
- This is isolated synthetic browser evidence, not a source-frozen package/live deployment test and not proof of market provenance or forecast accuracy. Overall C6 remains not accepted pending F3 evidence admission and F4 prospective confirmation.



## Live HTTP/browser smoke — run-29 (2026-11-06)

- Evidence report: C6_F5_LIVE_HTTP_BROWSER_SMOKE_RUN29_20261106.md.
- 20 live HTTP/browser assertions passed in an isolated development Docker runtime with two temporary AuthService accounts. Candidate denominator was 3 (1 included, 1 excluded, 1 not evaluated); account isolation, logout/session revocation, daily preview, and fail-closed formal-forecast behavior passed. Formal route correctly returned 503 / not_confirmed with the trusted resolver absent.
- Desktop and 390-pixel mobile screenshots were visually reviewed; mobile document width remained 390 pixels. No browser page errors or unexpected browser requests were recorded. The app egress guard denied two attempted DNS resolutions to vip.stock.finance.sina.com.cn; no external response was received.
- Test image ID: sha256:aa78b4ac1a49b60a0ecfb3d7835f1a2916be5193695ce082ce8919c1ef0da02c. Test container, named volume, and host port listener were absent after cleanup.
- The preserved raw result/console retain stale embedded run-27 and Docker-network labels despite residing in the run-29 artifact directory. This traceability defect is documented; raw artifacts were not edited. The functional smoke passed, but it does not prove deployment behavior, real data lineage, or forecast accuracy.
- This improves F5 local live-HTTP evidence only. C6 remains not accepted: F3 source/PIT/adjustment/action admission and F4 real prospective confirmation are still open.

## Quote overlay isolation closeout — run-30 (2026-11-06)

- The browser preview now restores the original provider daily bar whenever KlineService marks a display quote as applied; it fails closed if that original bar is absent or has a different date. This prevents a quote-mutated chart row from crossing the preview request boundary.
- Targeted verification passed: Node daily forecast UI 12 scenarios; Python preview service 12 tests. Details and code/test hashes: `C6_QUOTE_OVERLAY_PREVIEW_ISOLATION_RUN30_20261106.md`.
- This is deterministic code-contract evidence only. Provider closing-price semantics and F3/F4 admission/effect evidence remain open; overall C6 remains not accepted.

## Quote overlay browser smoke — run-31 (2026-11-06)

- Updated the Chromium smoke fixture to simulate `quote.applied=true`, a quote-mutated displayed bar, and a same-date original `provider_last_bar`; the browser must display the quote while submitting only the original bar to the preview endpoint.
- Browser smoke did not start: the local lumo test image lacks Chromium, while the local browser image lacks the Python Playwright module; copying its Chromium binaries into the lumo image still failed on missing `libglib-2.0.so.0`. No network download occurred; the temporary Docker volume was removed and no test container remains. Details: `C6_QUOTE_OVERLAY_BROWSER_SMOKE_RUN31_20261106.md`.
- Run-30 Node UI (12 scenarios) and Python preview-service (12 tests) passed. The new end-to-end browser path remains unverified until a compatible local test image is available. This does not change overall C6 acceptance: F3/F4 remain open.

## Quote overlay source guard — run-32 (2026-11-06)

- Added an assertion that KlineService retains the original same-date provider bar while the display row carries the live quote. `pytest -q tests/test_kline_service.py`: 18 passed.
- Combined with run-30 (Node UI 12 scenarios and preview-service 12 tests passed), deterministic code tests now cover provider raw-bar retention, browser request sanitization, and preview-side substitution/exclusion. The updated browser harness itself remains unexecuted because no compatible local Playwright+Chromium runtime is present; see run-31. No network download was attempted.
- Source/test SHA-256 and scope: `C6_QUOTE_OVERLAY_SERVICE_GUARD_RUN32_20261106.md`. This does not close provider/PIT/action evidence or genuine forecast-effect gates; overall C6 remains `not_accepted`.

## Quote overlay isolated Chrome smoke — run-33 (2026-11-06)

- Installed Chrome 156.0.8078.80 loaded the current development daily-forecast JS and exercised its actual preview button against an in-page stub. With an applied display quote of 99.99 and original provider bar 10, the captured request submitted only the original 10 bar and omitted quote fields; UI anchor stayed at 10 and status remained `not_confirmed`.
- Result: PASS; fixture/output/result hashes and limits are in `C6_QUOTE_OVERLAY_CHROME_SMOKE_RUN33_20261106.md`, artifacts under `lab_tmp/c6_daily_quote_browser_run31/`. No server or external network was used.
- This closes the quote-overlay request-boundary browser smoke for the current JS. It is narrower than a full app/browser run; F3 provenance and F4 prospective effect remain open. Overall C6 remains `not_accepted`.

## Full deterministic regression — memory-bounded per-file run-27 (2026-11-07)

- Result: 44 Python files, 483 testcases + 15 subtests passed; 3 Node scripts / 25 scenarios passed; 101 source/test paths and zero source drift. Each Python test file ran in a fresh sequential process to avoid cross-file memory accumulation.
- Manifest SHA-256: `120e550f60afab5e6a0ed98280fff43c43ed2a6391b2e22d13ddd1bddf66db7e`.
- Execution JSON SHA-256: `2bc72d39549d5aac86a8acbc163c1d985f28ca02455994eba46f155763f091c9`.
- Reconciliation SHA-256: `1bbae878f636d09b2440966672908d88bf3f0978d40526145d2947c6972ed614`. It corrects the execution JSON's omitted subtest-pass aggregate after checking every per-file log/JUnit; the original execution JSON remains unchanged.
- Prior monolithic run-26 is retained as a failed resource-exhaustion attempt: BaoStock intake SHA-256 read and pytest failure formatting raised MemoryError. The same individual test and full 12-test file passed in fresh processes; no product-code defect was found from that failure.
- This is deterministic code regression evidence, not overall C6 acceptance. BaoStock R02 remains `formal_f3_acceptance=not_accepted` due source-rights/PIT/knowledge-time/corporate-action gates; adjustment factor and dividend-event files are both 0. F4 real forecast effect remains `not_confirmed`. No live services or market collection were run.
- Full report: `docs/research/c6/C6_FULL_REGRESSION_PER_FILE_RUN27_20261107.md`.

## Fresh image summary smoke — run-34 (2026-11-07)

- Rechecked the screenshot's missing-summary symptom against the current dev image `lumo-trade:c6-f5-run25-offline-runtime` (`sha256:f144615c2474dd384786db3832b7e8dc4ca71986b8111cf6e8232d5a5f26e4d2`). Under Docker `network=none`, read-only rootfs, UID 10001, no port publishing: `/api/c6/research-summary` returned HTTP 200 with the exact pinned artifact SHA and `effect_status=not_confirmed`; `/research/c6` returned HTTP 200 without disclosing `/app/data_store`.
- Ephemeral container was removed; host ports 7070/18772 had no listener afterward. Current Dockerfile copies the app tree and `.dockerignore` does not exclude the research summary JSON.
- This confirms the current isolated image, not the prior screenshot's unknown runtime; likely stale-image mismatch remains an inference. No rebuild/deploy or market collection was performed.
- Result JSON: `lab_tmp/c6_f5_runtime_validation_20261107/run34-result.json`; report: `docs/research/c6/C6_F5_FRESH_IMAGE_SUMMARY_SMOKE_RUN34_20261107.md`.
- This is F5 package/runtime evidence only. Overall C6 remains `not_accepted`; F3 provenance/PIT/action admission and F4 real prospective effectiveness remain open (`not_confirmed`).

## Five-capability current-state audit — 2026-11-07

- Candidate snapshots, daily forecast/P3-C6 API/UI wiring, and safe quote-to-preview separation are present in development source and covered by current source-pinned regression plus isolated browser evidence.
- Run-27: 483 Python tests + 15 subtests and 25 Node scenarios passed; zero failures/errors/skips and zero source drift. Run-34 fresh read-only Docker image smoke served the pinned research artifact/API/page, while keeping `effect_status=not_confirmed`.
- F3 runner/adapter code is implemented and deterministic tests pass, but BaoStock R02 remains `formal_f3_acceptance=not_accepted`: source rights, PIT methodology/knowledge-time, and corporate-action semantics remain unproven; adjustment/dividend files are absent, and one trading-day universe snapshot is empty with `sh.516480` unclassified.
- F4 evaluator code is implemented, but the current 22-session Qlib retrospective is not a contemporaneous Lumo forecast cohort and does not support effectiveness claims. The 252-session prospective confirmation is still required; status remains `not_confirmed`.
- Details: `docs/research/c6/C6_FIVE_CAPABILITY_STATUS_AUDIT_20261107.md`.
- Environment note for run-34: starting Docker Desktop automatically resumed three pre-existing `unless-stopped` containers (`dockercompose-app-1`, `dockercompose-nginx-1` on 8080, `laravel-mysql` on 3306). They were unrelated to C6 and were not used, stopped, or modified. C6 temp container is removed. Free physical memory was ~0.62 GiB; no further containers were started.

## Forecast-input archive closeout — run-35 (2026-11-07)

- Formal daily-forecast writes now persist normalized model input rows inside the immutable snapshot, bind/verify the input snapshot SHA-256, and record an implementation SHA-256 for B0/B1 baselines. Formal writes require the input snapshot while incomplete research/evaluator fixtures remain loadable for denominator and fail-closed checks.
- Targeted regression: 6 files, **121 passed + 10 subtests**, 0 failures/skips; raw logs and results are in `lab_tmp/c6_f4_immutable_input_closeout_r03_20261107-004120/`. `test-results.json` SHA-256: `EAA39D9820783B2FA3A239295CE2FAF8080E869B5EB3ECEBE80981A3328DDAD7`. Details: `C6_F4_IMMUTABLE_INPUT_ARCHIVE_RUN35_20261107.md`.
- Run-35 improves immutable forecast lineage only. It does not change F3 admission (`not_accepted`), F4 effect (`not_confirmed`), or overall C6 (`not_accepted`). No data collection, Docker, production service, or production database was used.
