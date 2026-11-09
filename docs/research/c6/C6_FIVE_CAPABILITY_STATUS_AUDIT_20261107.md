# C6 five-capability status audit (2026-11-07)

This audit maps the active forecast-only C6 objective to current development source and preserved test evidence. It does not treat a green code regression as data admission or forecast-effect confirmation.

| Capability | Current development evidence | Status |
|---|---|---|
| Candidate query snapshot retention | c6_candidate_snapshot_service.py; authenticated save/list/detail routes; candidate-pool UI. Run-27 service/route/UI regression and isolated authenticated browser run-26 verified immutable account-scoped behavior and cross-account denial. | Implemented and locally verified. Current source is deployed at 7070; run-41 rechecked source hashes. Run-41 did not repeat the logged-in account flow. |
| Daily forecast API/UI and P3/C6 adaptation | Preview/run/evaluation routes, daily_forecast_application_service.py, P3 adapter and lumo_c6_daily_forecast.js. Run-27 regression passed; authenticated isolated browser run-26 confirmed preview and fail-closed formal run. | Implemented and locally verified. Current source is deployed at 7070; run-41 rendered the daily forecast UI and checked local assets. Formal forecast remains fail-closed/503 when the trusted resolver is absent. |
| Safe after-hours quote display | KlineService retains the original provider bar; UI restores it for preview input when an after-hours quote is applied, and preview service excludes provisional rows. Run-30/32 targeted tests and run-33 Chrome request-boundary smoke passed; full run-27 regression also passed. | **Implemented and verified with synthetic/browser boundary evidence.** Live provider price semantics still depend on F3 source admission. |
| F3/F4 real-data evidence chain | BaoStock R05 selected-scope package: 5,252/5,252 current-order bars, 261 daily universe snapshots, 100 adjustment-factor artifacts, and 200 sampled dividend artifacts; the prepared 100 × 261 bundle audit has 0 member-bar gaps and 0 snapshot membership mismatches. Run-48 classified the seven factor dates lacking sampled dividend rows as 3 cash-dividend ex-dates, 2 restructuring/capital-conversion resumptions, and 2 IPO listings using official issuer PDFs. Run-49 confirmed the 2026-11-04 snapshot is non-empty (7,448 rows) and sh.516480 is a terminated ETF, not a stock-sample bar gap. | **Code path implemented; R05 remains exploratory and is not admitted to the trusted resolver.** Provider-use rights, historical PIT completeness, publication/knowledge-time and full action-ledger evidence remain open. F4 remains not_confirmed. |
| Actual prospective forecast-effect confirmation | Preregistered slot/archive/evaluator and F4 statistics code exist and passed deterministic regression. Current pinned research summary is retrospective Qlib replay, 22 sessions (2024-01-02 to 2024-01-31), not archived Lumo forecasts. One/two/three-session mean Rank IC values are -0.0292/-0.0415/-0.0689; normalized MAE is not better than its zero-score baseline, and the uncertainty interval includes zero. | **Not confirmed.** Need admitted PIT/action data, contemporaneous immutable Lumo forecast/input snapshots, and a fully matured 252-session confirmation period. |

## Current regression and runtime evidence

- Source-pinned run-27: 44 Python files, 483 testcases + 15 subtests; three Node scripts / 25 scenarios; zero failures/errors/skips and zero source drift. Manifest SHA-256: `120e550f60afab5e6a0ed98280fff43c43ed2a6391b2e22d13ddd1bddf66db7e`.
- Run-34 fresh-image smoke: offline, read-only image served `/api/c6/research-summary` and `/research/c6` with HTTP 200; exact summary hash matched and effect remained `not_confirmed`. The ephemeral container was removed. This diagnoses the earlier missing-file screen as consistent with an old image, but that exact historical runtime was not running for identification.
- Full reports: `C6_FULL_REGRESSION_PER_FILE_RUN27_20261107.md`, `C6_F5_FRESH_IMAGE_SUMMARY_SMOKE_RUN34_20261107.md`, `C6_F3_BAOSTOCK_ROUNDROBIN_R02_INTAKE_AUDIT_20261106.md`.

## Work still required

1. R05 intake reconciles the formerly carried-forward empty-snapshot and sh.516480 classification issues (run-49), but formal F3 admission still requires independently evidenced BaoStock data-use rights, historical PIT membership methodology/completeness, provider publication/knowledge-time provenance, and a complete corporate-action/announcement/revision ledger beyond the 100-factor/200-sampled-dividend scope.
2. After the trusted source is admitted, exercise a real non-production authenticated user workflow against that data and preserve exact source/model/input snapshots.
3. Accumulate and evaluate the preregistered 252-session prospective cohort after its outcomes mature. Until then, forecast effectiveness stays `not_confirmed`.

No quantitative buy/sell or order/portfolio execution was added, and no production data was accessed. Starting Docker Desktop for run-34 automatically resumed three unrelated pre-existing `unless-stopped` containers; they were not used, stopped, or manually modified. See `C6_F5_FRESH_IMAGE_SUMMARY_SMOKE_RUN34_20261107.md`.


## Forecast-input archive closeout — run-35

Formal daily-forecast writes now retain and verify the normalized model-input snapshot and implementation hash. Six targeted test files passed (121 tests + 10 subtests; zero failures/skips). Full evidence: `C6_F4_IMMUTABLE_INPUT_ARCHIVE_RUN35_20261107.md`. This narrows the F4 lineage gap but does not admit F3 data or change F4 `not_confirmed` / overall C6 `not_accepted`.

## F3 adjustment/action evidence check — 2026-11-07

Read-only package check reconfirmed 5,252/5,252 bars complete, but adjustment-factor artifacts=0 and dividend-event artifacts=0. The bundled BaoStock collector has serial/resumable `factors` and bounded `dividends` phases; paired stream auditors are already present. BaoStock API docs describe the relevant factor and dividend fields, but those interfaces alone do not establish complete corporate-action/knowledge-time evidence or data-use permission. Exact remaining intake criteria: `C6_F3_BAOSTOCK_ADJUSTMENT_ACTION_REQUIREMENTS_20261107.md`. No collection was started; F3 remains `not_accepted` and F4 `not_confirmed`.

## F5 current-source isolated route smoke — run-38

- Current development source was mounted read-only into an isolated cached Robyn environment; network disabled, read-only rootfs, non-root UID 10001, memory capped at 1 GiB, no port publishing and only disposable tmpfs for user data.
- Direct `TestClient` smoke passed: summary API HTTP 200 with the exact current artifact SHA and `effect_status=not_confirmed`; `/research/c6` HTTP 200; no filesystem path disclosure. Before/after source hashes were identical.
- Run-36/37 environment setup failures are retained and described in `C6_F5_CURRENT_SOURCE_ISOLATED_SMOKE_RUN38_20261107.md`; neither executed route assertions.
- This is not a rebuild/deployment; the active `lumo-trade:local` image remains stale. Overall C6 status is unchanged: not accepted; F3 admission and F4 prospective-effect gates remain open.

## F5 packaged-image smoke — run-39

- The cached `lumo-trade:c6-f5-live-http-run27` image was tested without mounting the source tree; the packaged app, summary reader, template, and summary artifact hashes all match the current development source.
- Isolated TestClient requests passed: summary API HTTP 200 with exact pinned SHA and `effect_status=not_confirmed`; research page HTTP 200 with no filesystem-path disclosure. Network disabled, read-only rootfs, non-root, memory capped, no ports; ephemeral container removed.
- This confirms the development image package for these F5 routes. It does not update the separate active `lumo-trade:local` runtime, which remains old and returns 404 for the summary route. No running container was changed.
- Full evidence: `C6_F5_PACKAGED_IMAGE_CURRENT_SOURCE_SMOKE_RUN39_20261107.md`. Overall C6 remains not accepted due F3/F4 gates.

## Current-source Docker candidate — run-40

- Built lumo-trade:c6-source-current-20261107-r01 from the repository Dockerfile without changing the active lumo-trade:local tag.
- All 18 selected C6 runtime source hashes matched; isolated network-none/read-only/non-root packaged smoke registered the 9 C6 routes and returned HTTP 200 for the C6 page and summary API. Summary correctly remains not_confirmed.
- The active 7070 container is still the 2026-10-20 lumo-trade:local image with only the runtime-data bind mount; it was not restarted or replaced. This confirms the user's suspicion that current development code had not reached that running container.
- Run-40 proves package freshness and focused runtime behavior only. F3 data admission and F4 genuine prospective-effect confirmation remain open. Details and raw hashes: C6_CURRENT_SOURCE_IMAGE_BUILD_SMOKE_RUN40_20261107.md.

## Current-source container replacement and browser smoke — run-41

- At the user's request, replaced the old 2026-10-20 lumo-trade:local container with the current-source candidate. The new container is healthy on loopback 127.0.0.1:7070; E:\lumo-trade\runtime remains the sole user-data bind mount.
- Preserved the old image under lumo-trade:rollback-20261107-r01. Compose used --no-deps; the unrelated Natapp container was left untouched.
- Host HTTP checks for /, /research/c6, and /api/c6/research-summary returned 200. Desktop/mobile Chrome browser smoke passed: all observed local requests returned 200, summary hash matched, no console/page errors or horizontal overflow, and effect remains not_confirmed.
- Run-41 does not change F3 source/PIT/action admission or F4 genuine prospective-effect status. Those gates remain open. Full evidence: C6_CURRENT_SOURCE_CONTAINER_REDEPLOY_BROWSER_RUN41_20261107.md.
## Post-deploy regression for source drift — run-45

The full run-27 manifest differed from the deployed/current source in three daily-forecast modules and two test files. Seven focused dependent test files were rerun in isolated pytest processes: **146 passed + 10 subtests passed**, 0 failures/errors/skips; source/test hashes had zero drift, and selected deployed source hashes still match. Two setup/path failures are retained and documented: run-42 executed zero tests because of wrong CWD; run-43 Robyn file lacked the tests directory on PYTHONPATH and could not import its shared helper; corrected run-44 passed 38/38. Evidence: `lab_tmp/c6_postdeploy_regression_closeout_run45_20261107-020212/closeout.md` and `execution.json`. This does not alter F3=`not_accepted` or F4=`not_confirmed`.

## F3 AlphaDojo source and license scope — 2026-11-07

Read-only review of the public Hugging Face card and platform terms records `apache-2.0` as the card's declared license, but does not confirm the upstream market-data rights chain or point-in-time membership/publication-time lineage. The frozen local artifact still records rights `not_confirmed`, PIT `not_proven`, and product source acceptance `not_accepted`; integrity anomalies remain. F3 stays `not_accepted` and F4 `not_confirmed`. Details and source links: `C6_F3_HUGGINGFACE_ALPHA_DOJO_LICENSE_SCOPE_AUDIT_20261107.md`. No data or production state changed; no test or collector was run.
## F3/F4 current-source focused tests — run-01 (2026-11-07)

Nine focused test files completed with 72 passed + 2 subtests passed, zero failures/errors/skips, and no source/test hash drift. This is synthetic/local contract evidence only; it does not admit public market data or confirm forecast effectiveness. Exact denominator, raw log hashes, and limitations: `C6_F3_F4_TARGETED_REVALIDATION_RUN01_20261107.md`. F3 remains `not_accepted`; F4 remains `not_confirmed`.
## F3 BaoStock source terms review — 2026-11-07

Official platform/API, access-rule and factor-method pages were reviewed. They document API access, rate limits and local adjustment-factor analysis examples, but the reviewed pages did not provide an explicit data-use/redistribution grant. This bounded review does not claim no terms exist elsewhere. BaoStock R02 still lacks factor/dividend artifacts and provider knowledge-time evidence; F3 remains `not_accepted`. Details: `C6_F3_BAOSTOCK_PUBLIC_TERMS_REVIEW_20261107.md`.

## F3 BaoStock R05 selected-scope audits — run-46 (2026-11-07)

The later R05 intake now includes 5,252 source bar artifacts, 100 sampled adjustment-factor artifacts, and 200 sampled dividend artifacts. Local audits verified the prepared 100 × 261 denominator and raw snapshot membership lineage (26,100 coverage rows; 25,734 observed bars; 0 member-bar gaps; 0 snapshot membership mismatches), verified all 200 dividend artifacts (173 rows; 0 missing operation dates), and cross-checked 106 adjustment-factor rows against 173 sampled dividend rows (99 date overlaps; 7 factor dates without a dividend row; 0 dividend dates without a factor row). The package passes integrity checks for this selected exploratory scope, but F3 remains `not_accepted`: source rights, historical PIT completeness, provider knowledge-time, and reconciliation of those 7 dates are unresolved. F4 remains `not_confirmed`; this bundle contains no contemporaneous Lumo forecast snapshots. Details and SHA-256 receipts: `C6_F3_R05_AUDIT_CLOSEOUT_RUN46_20261107.md`.

Run-46 also fixed fail-fast resume scope checks and updated the local auditors for current receipt-v2 security masters, selected-subset bar receipts, and date-scoped dividend years. Targeted verification passed 25/25 tests. The R06 mixed-scope run remains preserved and was rejected by the new preflight before provider login; no new provider collection was performed.

## Current-source container refresh — run-47

The active `lumo-trade:local` image was rebuilt from the current `E:\lumo-trade` source and only the main `lumo-trade` container was force-recreated. The new container is healthy; `/`, `/research/c6`, and `/api/c6/research-summary` returned HTTP 200. Selected C6 source/artifact hashes match the development tree. `E:\lumo-trade\runtime` remained mounted at `/data/user`. This does not change F3=`not_accepted` or F4=`not_confirmed`. The separate 18772 browser port was not identified as this Compose service. Full evidence: `C6_CURRENT_SOURCE_CONTAINER_REFRESH_RUN47_20261107.md`.

## F3 R05 factor-date classification supplement — run-48 (2026-11-07)

Downloaded and SHA-256-bound seven official issuer disclosures for the seven factor dates previously lacking matching sampled dividend operation rows. The dates classify as 3 cash-dividend ex-dates, 2 restructuring/capital-conversion resumption events, and 2 initial listings. The original run-46 cross-audit and its count of 7 were preserved unchanged; the supplement explains event categories but does not verify factor calculations, rights, full PIT completeness, or provider knowledge-time. F3 remains not_accepted; F4 remains not_confirmed. Evidence: C6_F3_R05_FACTOR_EVENT_RECONCILIATION_RUN48_20261107.md; receipt SHA-256 5ED75047F8149ACA21C3D27EF41FD7D16066097CE0C6A8AFD85368595EA31E4B.

## F3 R05 universe exception reconciliation — run-49 (2026-11-07)

Verified that R05 universe/day=2026-11-04 contains 7,448 rows (SHA-256 BF7E91A225409A43F1B230836D0BBA2223DC4FB2AABAFCC90B989533E0AD97FD), so the old empty-snapshot carry-forward is stale for R05. Official SSE evidence identifies sh.516480 as an ETF terminated from listing on 2025-10-14; its preserved three R05 rows are zero-volume halted observations and it is absent from the 2026-11-03/04 snapshots. The raw artifact was retained, not deleted. F3 remains not_accepted and F4 remains not_confirmed for rights/PIT/knowledge-time/action-ledger and forecast-cohort gates. Evidence: C6_F3_R05_UNIVERSE_EXCEPTION_RECONCILIATION_RUN49_20261107.md; receipt SHA-256 FD779E3DF403F8E6FCD52209D47D6113A25FC733DE64900A0C4C1E1207A25E74.

## Current-source container refresh — run-50

See C6_CURRENT_SOURCE_CONTAINER_REFRESH_RUN50_20261107.md. The prior app container was force-recreated from the current source build context; container is healthy at 127.0.0.1:7070, selected source hashes match, and the runtime data bind is preserved. Port 18772 is not serving this Compose app. Runtime smoke passed, but no full test suite was run; F3/F4 acceptance states are unchanged.

## Current-source container refresh — run-51

See C6_CURRENT_SOURCE_CONTAINER_REFRESH_RUN51_20261107.md. The old main app container was replaced from current source; new lumo-trade is healthy on 127.0.0.1:7070 and the evidence API returns HTTP 200 with the pinned summary SHA. The focused API/UI regression passed 14/14. Desktop card rendering is verified; mobile visual acceptance remains open due horizontal clipping. F3 remains not_accepted and F4 remains not_confirmed.

## Current-source mobile-layout refresh — run-52

See C6_CURRENT_SOURCE_CONTAINER_REFRESH_RUN52_20261107.md. Mobile width bounds were tightened and the focused two-file regression passed 14/14. The only lumo-trade app container was rebuilt from current source and is healthy on 127.0.0.1:7070; both the page and F3 summary API returned HTTP 200. Post-fix mobile visual inspection could not be completed, so mobile visual acceptance remains open. F3 remains not_accepted; F4 remains not_confirmed.

## Mobile layout CSS contract regression — run-54

See C6_MOBILE_LAYOUT_CSS_CONTRACT_RUN54_20261107.md. Added static regression checks for mobile width containment and wrapping; the two focused C6 page/API test files pass 14/14. This is not a browser-rendered mobile acceptance; that visual check remains open. F3 remains not_accepted; F4 remains not_confirmed.

### Run-54 rendered mobile closeout

The previously open research-page mobile visual check is now verified by Chromium: 390px viewport and document width both 390px; F3 card ends at 372px; the 620px results table scrolls only inside its 312px wrapper. The extended isolated browser route passed 14 API requests with zero non-loopback Python socket attempts and no page errors. See C6_MOBILE_LAYOUT_CSS_CONTRACT_RUN54_20261107.md. This closes the C6 research page mobile-overflow item; it does not change F3 
ot_accepted or F4 
ot_confirmed.

## F3 official terms search supplement — 2026-11-07

Exact-domain search and read-only review of the official BaoStock API knowledge base, access-rules, factor-method, and factor-introduction pages did not produce explicit data-use/retention/redistribution permission. Direct HTML page retrieval exposed only the site shell, so this bounded search is not proof that no separate grant exists. R05 remains exploratory/outside the trusted resolver; F3 remains not_accepted. Exact scope and required written evidence are recorded in C6_F3_BAOSTOCK_TERMS_SEARCH_SUPPLEMENT_20261107.md. F4 independently remains not_confirmed.

## Actual deployed-container desktop/mobile verification — run-55

Chromium verified the live Docker page at 127.0.0.1:7070/research/c6: five page/script/summary requests all HTTP 200, no page errors or external browser requests. Mobile viewport/document width both 390px; the historical table scrolls inside its own wrapper. Current container remains healthy. This provides actual deployed-runtime rendering evidence beyond run-54's TestClient harness. Details and artifact hashes: `C6_LIVE_CONTAINER_BROWSER_RUN55_20261107.md`. F3 remains `not_accepted`; F4 remains `not_confirmed`.

## Account archive scope correction and latest-source deployment — run-56 (2026-11-07)

Run-56 fixed the account archive evaluation window count and its UTC-aware newest-row ordering, added explicit omitted-row UI text and legacy-response fallback, and retained bounded-memory scanning. Independent static review passed all seven source/test file hashes. Focused Python tests passed 75 + 10 subtests; Node UI 12 scenarios; Chromium synthetic page 9 scenarios/13 requests. The first browser attempt failed because its fixture omitted the new F3 summary request; the failed log is preserved, the fixture was corrected, and the rerun passed. Only the main `lumo-trade` Compose app was rebuilt/recreated; it is healthy and the actual loopback page passed five HTTP-200 browser requests with zero external requests/page errors. Evidence: `C6_ARCHIVE_SCOPE_DEPLOYMENT_CLOSEOUT_RUN56_20261107.md` and `lab_tmp/c6_archive_scope_run56_20261107/`.

This closes that deployed account-scope defect. It does **not** complete all C6 work: F3 remains `not_accepted`, F4 remains `not_confirmed`, and overall C6 remains not accepted. Additional local code gaps recorded for follow-up are model/version/implementation grouping, strict mature-label source and timing checks, the R05 Qlib runner profile, and P3 timing-adapter compatibility. No provider/model call, collection, production access, trade, or archive write occurred.
## Account evaluation identity/maturity closeout — run-57

Run-57 closes the local account-diagnostics code gaps around model implementation/runtime grouping and strict mature-label evidence. Independent static review passed. The focused Python suite passed 140 tests + 10 subtests (JUnit denominator 150), the authenticated/account-scoped Robyn route passed 1/1, and the Node UI contract passed 12 scenarios. Only the main development app was rebuilt/recreated; it is healthy and the in-container source SHA matches the merged development tree. Initial test import-path failures and corrected reruns are retained. Full evidence: `C6_ACCOUNT_EVAL_IDENTITY_AND_MATURE_LABEL_CLOSEOUT_RUN57_20261107.md` (SHA-256 f9ebbc5156be58880b2589d5e166d9e3b067ab27a37fd1409b0b8b073db14ac9) and `lab_tmp/c6_account_eval_run57_20261107/run-manifest.json` (SHA-256 47125830911613e148fd85bd52bddc2fde44d3053fa140fc5f7ea8beef68dfd6). F3 remains `not_accepted`, F4 remains `not_confirmed`, and overall C6 remains `not_accepted`.

## P3/F2 declared-timing crosswalk closeout — run-58 (2026-11-07)

Run-58 closes the local P3/F2 timing-diagnostic code gap noted in run-56. The crosswalk now checks timezone-aware P3 generation time, input as-of, feature-availability timestamps, and the declared decision cutoff. Late/malformed declarations report temporal incompatibility; missing or date-only evidence remains unconfirmed. This is structural chronology validation only: caller evidence remains unauthenticated, no F2 rows are created, and forecast quality is not claimed. Focused P3 adapter, daily forecast service, and preview-service regression passed 59/59. Only `lumo-trade` was rebuilt/recreated; container source SHA matched the working tree, health was healthy, and `/`, `/research/c6`, `/api/c6/research-summary`, and `/api/c6/f3-evidence-summary` returned HTTP 200. Chromium visual interaction for this refresh was not completed. Details and source/test hashes: `C6_P3_TIMING_ADAPTER_CLOSEOUT_RUN58_20261107.md`.

## R05 one-use runner approval — current stop point

The current R05 approval request is `6da4f085-428f-48c5-8c5c-6fbda28de1ed`; payload SHA-256 is `6b429afb66c29e3e2e0a864b451a9c80f7380882008f7aef60c613c6ad618274`, expiry `2026-11-07T05:44:43Z`. At the latest check (`2026-11-07T04:49:43Z`), the signature file was absent, so no container run was started. The scope is offline exploratory Qlib plumbing only; approval itself explicitly keeps data rights `not_independently_confirmed`, PIT `not_proven`, and effect `not_confirmed`. A successful run alone will not admit R05 to the trusted resolver or confirm forecast quality. The runner remains one of the remaining external execution gates; F3 source-rights/PIT/action completeness and the mature prospective F4 cohort remain open.

## F3 R05 offline Qlib runner execution — run-59 (2026-11-07)

The fresh one-use approval was signed and verified under the user's prior full-operation delegation, then consumed by the Linux Docker runner. The immutable Qlib 0.9.7 image executed offline/non-root/read-only with the frozen four-file input and six-file source lock. Runner exit code was 0; it emitted exactly 3,866 forecasts. Independent post-run audit verified 3,866 unique (code, session) keys exactly equal to the frozen forecast split, finite predictions, four input hashes and six source hashes. The disposable runner container was removed; the main app stayed healthy and returned HTTP 200. This closes the R05 Qlib runner execution/integrity step only. F3 remains not_accepted; rights remain not_independently_confirmed; PIT/publication knowledge-time remains not_proven; corporate-action lineage remains incomplete; F4 remains not_confirmed; trading artifacts remain disallowed. Full command scope, approval/result/log hashes and non-fatal MLflow/Git/UID warnings: C6_F3_R05_QLIB_RUN_CLOSEOUT_RUN59_20261107.md (SHA-256 8c893f355018bd41a65fbf9c4b8a225f5775ed9819352dbd55e51620e914038f).

## F3 runner evidence API/UI closeout — run-60 (2026-11-07)

The read-only F3 API and `/research/c6` page now expose the run-59 Qlib execution proof and exact result/receipt digests. A live check found and corrected a transcription error in the aggregate result digest; the summary reader now pins both output artifact hashes and rejects mismatches. The initial static-selector test failure, intermediate 11/11 pass, and final 13/13 hash-pinned pass are preserved in `lab_tmp/c6_f3_ui_runner_evidence_run60_20261107/`. The app image was rebuilt and only the `lumo-trade` container was force-recreated; the new container is healthy at `127.0.0.1:7070`, both API and page return HTTP 200, and in-container source/summary/page hashes match the development files. F3 remains not_accepted and F4 remains not_confirmed. Full evidence: `C6_F3_RUNNER_EVIDENCE_UI_REFRESH_RUN60_20261107.md`.

## Five-capability current-source full regression — run-61 (2026-11-07)

The memory-bounded, serial regression passed 45 Python files / 550 testcases and 3 Node UI scripts / 25 scenarios, with zero failures, errors, skips, missing paths, or source/test hash drift across 102 paths. Attempt-01's harness import-path error is retained and excluded; corrected attempt-02 is valid. The live app is still healthy at 7070; both current F3/F4 summary APIs return HTTP 200 and the F4 summary artifact is present, so the prior missing-summary screenshot does not reproduce on this deployment. The F4 summary remains a 22-session retrospective Qlib 0.9.5 replay (`not_confirmed`). The Windows computer-use helper could not establish the active browser URL, so no new visual-browser claim is made. This closes the current-source deterministic regression pass only; it does not change F3=`not_accepted` or F4=`not_confirmed`. Details: `C6_FIVE_CAPABILITY_FULL_REGRESSION_RUN61_20261107.md`.

## C6 current-source isolated Chromium visual/interaction smoke — run-62 (2026-11-07)

The current research template and JS passed 9/9 scenarios in installed Chrome 156.0.8078.80 via Playwright 1.64.0. All 13 browser requests were intercepted synthetic fixtures (0 non-fixture requests); there were no page errors or archive writes. Mobile 390×844 rendered without horizontal overflow, and an XSS payload remained escaped text. The initial attempt exposed a stale synthetic F3 fixture missing the now-required `runner_execution` contract; the test correctly exercised the fail-closed UI. The fixture was corrected and the full smoke passed; both attempts are retained. The live app separately returned HTTP 200 for `/research/c6` and `/api/c6/f3-evidence-summary`; its F3 runner reports 3,866/3,866 execution-verified, while formal F3 remains `not_accepted` and forecast effect remains `not_confirmed`. Full evidence: `C6_RESEARCH_CHROMIUM_SMOKE_RUN62_20261107.md`, result and screenshot under `lab_tmp/c6_research_browser_run62_20261107/`.

## C6 actual deployed container read-only Chrome verification — run-63 (2026-11-07)

The current healthy container `sha256:4d35ab711ef7af3367a76f213b55727ede8215de264083ebbefeec529455037c` rendered `/research/c6` in Chrome 156.0.8078.80. Five first-party GETs (page, two summary APIs, and two scripts) returned HTTP 200; all external origins and non-GET requests were blocked, with zero attempts, no login/forecast action, and no page errors. Mobile 390×844 rendered at document width 390; both desktop and mobile screenshots were inspected. The visible F3 runner is 3,866/3,866 execution-verified but formal source acceptance is `not_accepted`. The displayed F4 data is a 22-session retrospective Qlib 0.9.5 sample; effect remains `not_confirmed`. No container was changed. Full evidence: `C6_LIVE_CONTAINER_READONLY_CHROME_RUN63_20261107.md` and `lab_tmp/c6_live_app_browser_run63_20261107/`.

## C6 live container/development source equality — run-64 (2026-11-07)

Read-only `docker exec sha256sum` verified exact matches for the live container's `c6_research.html`, `lumo_c6_quote_snapshot.js`, and `lumo_c6_daily_forecast.js` against `E:\lumo-trade` (all three hashes recorded in `C6_CONTAINER_SOURCE_HASH_MATCH_RUN64_20261107.md`). The healthy run-63 container therefore serves the current development page/scripts, not an old image. No restart/rebuild was needed. This does not close data evidence gates: F3 remains `not_accepted`, F4 `not_confirmed`.

## C6 core application/runtime source equality — run-65 (2026-11-07)

Expanded the read-only runtime hash check to 10 core files: Robyn routes, candidate snapshot service, daily forecast application/evaluation services, forecast repository, source input reader, C6 page template, and candidate/quote/daily-forecast JS. All 10 development hashes exactly match the running container. No rebuild/restart or runtime data write was performed. Full file/hash evidence: `C6_CORE_RUNTIME_HASH_MATCH_RUN65_20261107.md`. This removes stale deployment as a remaining explanation; the open F3/F4 gates are data/evidence gates, not container freshness.

## C6 candidate snapshot live UI responsive closeout — run-67 (2026-11-07)

The actual `/desktop/screener` page rendered in the rebuilt development container. A read-only Chrome check found mobile document overflow (542 px at 390 px viewport), traced to the header `.toolbar` retaining min-content width from a long status string. Added mobile `min-width: 0`, rebuilt only the `lumo-trade` Compose service, and confirmed the container healthy and source CSS SHA-256 equal (`76C83B699270C6A03774955EF3E5CEDF3F93219591FE644E77FB7E03CDFC19AA`). Corrected live check passed: desktop 1440/1440, mobile 390/390, candidate UI hook present, unauthenticated snapshot-list GET returned 401 `authorization_required`, 0 page errors, 0 mutation requests. Non-local/other API requests were blocked by the harness. No query/login/archive was performed. F3 remains `not_accepted`; F4 remains `not_confirmed`. Full scope and harness-attempt record: `C6_CANDIDATE_SNAPSHOT_LIVE_UI_RUN67_20261107.md`.

Run-67 supplemental isolation: `tests/browser_c6_candidate_robyn_integration_smoke.py` passed the authenticated candidate archive path through actual Robyn handlers and Chrome with only synthetic screen results and an isolated temporary account store; routes=5, non-loopback sockets=0. Its result SHA-256 is `658373d38efbc2ec97a8d1b8cc6f915982081081de76730f6eb853cd52da0f2c`. `node tests/test_c6_candidate_pool_ui.cjs` passed 9/9. These confirm implementation/UI contracts only, not authentic data provenance or F3/F4 evidence gates.

## C6 daily forecast and display-only quote live UI closeout — run-68 (2026-11-07)

`tests/browser_c6_daily_smoke.py` passed 14/14 synthetic Chromium scenarios; `node tests/test_c6_daily_forecast_ui.cjs` passed 12/12. The actual current development page in the healthy `lumo-trade` container rendered after opening its collapsed advanced-tools accordion. Desktop 1440/1440 and mobile 390/390 had no document overflow. In the live DOM, an in-memory synthetic quote rendered as escaped text; provider booleans asserting post-close verification/input permission were ignored, with UI showing post-close `未核验` and forecast input `禁止`. Existing isolated smoke verified quotes are stripped/restored from preview inputs and fail closed without the original bar. Only loopback page/static GETs were allowed; automatic app API/CDN/other asset GETs were blocked; no non-GET requests, login, real quote, forecast, model load, evaluation, or archive write occurred. Container hashes for the page, quote renderer, and daily forecast JS match the development tree. Full details, source hashes, screenshots, and corrected harness attempts: `C6_DAILY_FORECAST_LIVE_UI_RUN68_20261107.md` and `lab_tmp/c6-daily-live-readonly/`. This confirms UI/contract safety only, not quote authenticity, formal prediction behavior, or forecast quality; F3 remains `not_accepted`, F4 remains `not_confirmed`, and overall C6 remains unaccepted.

## C6 daily forecast live UI closeout — run-68 (2026-11-07)

The Windows-portable isolated Chromium smoke passed 14/14 synthetic scenarios; the Node daily-forecast UI contract passed 12/12. Read-only Chrome rendered the current `lumo-trade` container page at 7070, expanded its advanced-tools accordion, confirmed the daily panel/scripts/disclaimer, and verified prediction/evaluation buttons stay disabled without login/data. Desktop 1440/1440 and mobile 390/390 had no horizontal overflow. Only loopback page/static GETs were allowed; app API, CDN, and unrelated asset requests were blocked; no non-GET request, login, quote, forecast, model load, evaluation, or archive write occurred. Read-only container SHA checks matched the current template and daily-forecast JS. Details, hashes, screenshots, and preserved harness attempts: `C6_DAILY_FORECAST_LIVE_UI_RUN68_20261107.md` and `lab_tmp/c6-daily-live-readonly/`. This closes only the daily forecast render/UI gate; F3 remains `not_accepted`, F4 remains `not_confirmed`, and overall C6 remains unaccepted.

## F3 R06 scope-identity follow-up — run-69 (2026-11-07)

Read-only streaming inspection found R06's 5,252 bar and 100 adjustment-factor receipts still request 2025-10-01 through 2026-11-04 while its summary advertises a 2024-01-01 start. The summary independently records 5,252 bar and 100 factor request-identity mismatches. The existing dividend auditor failed closed because the 2024 receipt for sh.600106 is missing (only 201 dividend artifacts). The separate 2024–2026 dividend package uses a different sample date/seed/frame hash and cannot be spliced into R05/R06. R05 remains the narrower internally consistent exploratory package; formal F3 and forecast-effect status remain unchanged. Details, input hashes, and preserved failed-audit log: C6_F3_R06_SCOPE_IDENTITY_AUDIT_RUN69_20261107.md.
## F3 R05 full-scope request-identity and membership audit — run-72 (2026-11-07)

Fixed the independent auditor's denominator and membership assumptions: it now distinguishes 5,252 daily-bar instruments from the 100-instrument factor sample, verifies per-request date ranges against the summary, and checks bar membership on the matching daily snapshot using bounded per-day bitmaps. The corrected auditor checked all 5,815 R05 artifacts: 1,355,877 bars across 261 sessions and 261 snapshots; zero same-date membership gaps; 106 adjustment-factor rows; 173 sampled dividend rows. Six targeted tests passed. R06 is now rejected early because its bars/factors request 2025-10..2026-11 while the summary says 2024-01..2026-11. This improves selected-scope integrity evidence only: rights, PIT completeness, publication/knowledge time and complete action lineage remain open; F3 is not_accepted and F4 is not_confirmed. Full denominators, hashes and retained failed attempts: C6_F3_R05_FULL_SCOPE_REQUEST_IDENTITY_AUDIT_RUN72_20261107.md.

## F3 R05 raw-intake audit read-only UI closeout — run-73 (2026-11-07)

Run-73 adds the run-72 selected-scope raw-intake audit as a hash-pinned aggregate in the read-only F3 API and page. Targeted regression passed 20/20. Only `lumo-trade` was rebuilt/recreated; the persistent runtime bind was preserved, page and F3/F4 summary APIs returned HTTP 200, and the new summary hash matched the container. Visual Chromium acceptance was not completed because Playwright is absent and the Windows CUA bridge could not resolve the current browser URL; failed setup logs remain preserved. F3 stays `not_accepted`; F4 stays `not_confirmed`. Full hashes and scope limits: `C6_F3_R05_RAW_AUDIT_UI_CLOSEOUT_RUN73_20261107.md` (SHA-256 ce959c91d9b8cdac067f8e948f765d40abf1f8b81bb2c8afeb7b1d54a0ef3536); run manifest SHA-256 c4ab8681d8847dad5526ef826433dd69c03906a6123285351548df7e445d2129.

## C6 F3 page offline Chromium smoke — run-74 (2026-11-07)

The run-73 browser setup gap is closed: the current C6 template/JS passed 9/9 Chromium scenarios with 13 synthetic intercepted API requests, 0 external/non-fixture requests and 0 page errors. A 390×844 mobile render had document width 390px and was visually inspected. Browser execution used a cached Playwright Docker image with --network none, read-only source and no archive write. The existing lumo-trade container was already healthy and serving the exact current source hashes; no rebuild was needed. F3 remains not_accepted, F4 remains not_confirmed, and overall C6 remains unaccepted because data rights/PIT/action lineage and prospective cohort evidence are still open. Full report: C6_F3_RAW_AUDIT_BROWSER_SMOKE_RUN74_20261107.md (SHA-256 c4c9aa6d3b89d4c9371c98b36491fa1af8b65aa83d023cd6bc84aea88a993cbe); run manifest SHA-256 3eeea569a3ed192f713d2d6fbbf6bdf2b92b22d4dc1945a7379d98c41d54e766.

## C6 live-container browser verification — run-75 (2026-11-07)

The live C6 page passed a read-only Chrome check against the running Compose app: page, two C6 scripts and two summary APIs all returned HTTP 200 (5/5); browser gate observed 0 non-app requests, 0 mutation attempts and 0 page errors. Desktop width was 1440/1440; mobile width was 390/390 and inspected. The F3 page rendered 5,815 selected-scope audit artifacts and Qlib runner 3,866/3,866, while formal F3 remains not_accepted and F4 effect not_confirmed. The current app is at 127.0.0.1:7070; 127.0.0.1:18772 refused connection and is not this Compose app. Five live runtime source hashes match development. No app rebuild or other container change occurred. Full report: C6_LIVE_CONTAINER_BROWSER_CLOSEOUT_RUN75_20261107.md (SHA-256 7116298452b672bb03df402f47c8c3743e76c442d566ccd569602c340286bb80); run manifest SHA-256 ca89be6d26ec5f38ded7a02c0e278a7acbaa05a89bed7699f4a461ba833ebaa2.

## Development container current-source refresh — run-76 (2026-11-07)

Rebuilt `lumo-trade:local` from the current development tree and force-recreated only Compose service `lumo-trade`; old container `b7ba04bb1a9e043d6f9b5fa87586312e42f5cf35deed80d5c76b587b123ad97e` was replaced by `6ec2f85ffb1e92be2b3e2b4925564877c3c0a6aa3022c1b0352d5f2de9c6b04d`, image `sha256:5356ce3fec15fe1e58e86a6a2df20b15ee829461df4f5b5602ba87c7238f63ee`. Health is `healthy`, loopback port 7070 responds, and persistent `E:\lumo-trade\runtime` data mount is preserved. Four read-only endpoints returned 200. Five pinned C6 source/summary hashes match byte-for-byte between host and container. No source change, data collection, model/provider call, production access, archive write, or code-suite rerun occurred. Run evidence and hashes: `C6_DEV_CONTAINER_CURRENT_SOURCE_REBUILD_RUN76_20261107.md` (SHA-256 `b256ae8b732e7a01b2a9741d3ae53aeebd0781cd7604a65f510e635250a76420`). F3 remains `not_accepted`; F4 remains `not_confirmed`; overall C6 remains unaccepted.
## AlphaDojo source-license metadata follow-up — run-77 (2026-11-07)

Read the current Hugging Face card and rehashed the already-downloaded `dojo_stock_kline` artifact. The card labels its repository `apache-2.0` and describes 9,472,780 daily-bar rows / 335 MB with OHLCV, cumulative factor, and dividend/split fields. Local artifact remains 333,092,018 bytes with SHA-256 `56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e`. This metadata does not identify or independently authorize the underlying exchange/provider feed, prove PIT/publication-time lineage, or complete corporate-action revisions; prior BaoStock/AlphaDojo overlap findings remain. The dataset stays exploratory and outside the trusted resolver. F3 `not_accepted`, F4 `not_confirmed`. Source and decision detail: `C6_F3_ALPHADOJO_LICENSE_METADATA_SUPPLEMENT_20261107.md` (SHA-256 `26e2b7bdc39926c37bd14fe85d5bc0b6554785ed531625f181d18bbe7d9ef87c`). Public source: https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline.
## AlphaDojo repository-tree provenance follow-up — run-78 (2026-11-07)

The current Hugging Face repository tree lists `.gitattributes`, the English/Chinese READMEs, and `data.parquet`, with no separate `LICENSE` file. The README metadata declares `apache-2.0`, but its body does not identify the upstream market-data provider or grant over underlying exchange records. This strengthens the finding that the public tag alone is not enough to admit this data source. The existing local artifact hash and overlap audit are unchanged; no download or data processing was performed. Keep AlphaDojo exploratory; F3 remains `not_accepted` and F4 `not_confirmed`. Full details and primary source URLs: `C6_F3_ALPHADOJO_REPOSITORY_TREE_PROVENANCE_RUN78_20261107.md` (SHA-256 `a5a012579d185adfb927c74401dce90e5243f75211a8f7d9a538cea3f73274fd`).
## C6 prospective-capture readiness — run-79 (2026-11-07)

Read-only verification confirms the current-source development container is healthy at 127.0.0.1:7070; 18772 refuses connection. Four C6 page/summary GETs return HTTP 200. The formal prospective resolver path is dormant because /etc/lumo-c6/daily-evidence is absent. No user archive contents were inspected. F3 remains not_accepted; F4 remains not_confirmed (22-session retrospective Qlib replay, not contemporaneous Lumo forecasts). Genuine prospective confirmation requires admitted source evidence, authenticated immutable forecast/input snapshots, and 252 mature sessions. No tests, forecast, model/provider call, collection, archive write, or production access occurred. Details: C6_PROSPECTIVE_CAPTURE_READINESS_READONLY_RUN79_20261107.md.

## C6 formal-run blocker messaging and current-source refresh — run-80 (2026-11-07)

The daily forecast UI now translates trusted-source/model/calendar fail-closed reason codes into Chinese while retaining diagnostic codes and explicitly stating no forecast/archive was created. Targeted Node UI contract passed 12/12. Only the lumo-trade Compose service was rebuilt/recreated; new container 7c8a8528e4057b6f09cb736655f2967bec49463bb42a72842976b27a54a849e is healthy on loopback 7070, updated JS host/container SHA-256 both 605468eda5ef87fa47c3fea8b7e4d950a182131b76ea5da76d03d2dd018e6dd7, and page/F4 summary API return 200. F3 remains not_accepted; F4 remains not_confirmed (22-session retrospective Qlib replay). No forecast, login, provider/model call, archive write, collection, production access, or trade occurred. Details: C6_F5_TRUSTED_SOURCE_BLOCKER_UI_REFRESH_RUN80_20261107.md.

## F3 BaoStock official usage-rights scope check — run-81 (2026-11-07)

Read-only exact-domain review of the official BaoStock portal/API and access-rules page found API documentation, update coverage and a 50,000-request/day / no-concurrent-connection rule, but no explicit grant for retained application/research use or upstream rights. Direct HTML extraction was only a site shell, so absence of a grant in this review is not proof none exists. Free access is not treated as permission_status=verified; no data collection was performed. F3 remains not_accepted, F4 not_confirmed. Full scope: C6_F3_BAOSTOCK_OFFICIAL_USAGE_SCOPE_RUN81_20261107.md.

## F3 alternate public-source disposition — run-82 (2026-11-07)

Reviewed Zenodo record 22234132 and GitHub `noblechang/a-share-data`. Neither supplies enough presently verifiable evidence to replace the current F3 source: Zenodo's displayed license value is blank and its A-share schema is close/previous-close only; the GitHub page's README describes a broad snapshot but the inspected repository page exposed no release artifact or separate license, and its source lineage still depends on BaoStock/Tencent/AKShare claims. No dataset was downloaded, no existing intake was changed, and no test or collection ran. F3 remains `not_accepted`; F4 remains `not_confirmed`. Full bounded findings and caveats: `C6_F3_ALTERNATE_SOURCE_DISPOSITION_RUN82_20261107.md`.

## F3 BaoStock rights follow-up — run-83 (2026-11-07)

Reviewed the official homepage, API and adjustment-factor docs, access-rules page, and exact-domain terms searches. The available materials describe APIs and local processing but did not expose an explicit retained research/application-use grant; direct page extraction returned the site shell. This bounded review is not proof no separate terms exist. No provider contact or API request was made. Keep R05 exploratory and `permission_status` unverified; a provider rights grant would close only that one gate. F3 remains `not_accepted`; F4 remains `not_confirmed`. Details and exact URLs: `C6_F3_BAOSTOCK_RIGHTS_REVIEW_RUN83_20261107.md`.

## F4 extended retrospective output audit — run-84 (2026-11-07)

Independently streamed the frozen 560,700-row extended Qlib/P3 result (623 dates × 300 rows × 3 horizons), verified report/output SHA-256, sorted unique keys, requested/scored/missing denominator, and recomputed all six mean daily Rank IC values; each matches the frozen report within `1e-12`. This validates selected retrospective output calculations only. It does not establish source license/PIT/action lineage or contemporaneous Lumo forecast provenance. F3 remains `not_accepted`; F4 remains `not_confirmed`. Full findings, exact hashes, and the first retained failed audit attempt: `C6_F4_EXTENDED_ROW_AUDIT_RUN01_20261107.md`.

## F3 GitHub A-share candidate data audit — run 85 (2026-11-07)

Downloaded `noblechang/a-share-data` release `FREE_DATA_v0` DuckDB (1,001,402,368 bytes) to an isolated `lab_tmp` directory and verified SHA-256 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778` against the release. Read-only DuckDB audit (512 MB cap) found 14,496,343 daily bars for 5,495 securities over 4,064 sessions, 5,559 listing/delisting master records, 51,585 adjustment-factor rows, and 744,113 industry snapshots. No duplicate bar/security-date keys, calendar gaps, factor-key errors, or listing-interval violations were found; three all-null price rows are marked suspended. The 64 pre-2010 delisted master records have no bars because price coverage begins in 2010.

This broadens exploratory data-quality evidence, but the source names BaoStock as its primary feed, has no separate dataset license, and provides no provider knowledge-time or corporate-action announcement/revision ledger. It remains outside the trusted resolver. F3 remains `not_accepted`; F4 remains `not_confirmed`. Full scope and hashes: `C6_F3_GITHUB_A_SHARE_DATA_PACKAGE_AUDIT_RUN01_20261107.md`.

## F3 CNEquity alternate framework review — run 86 (2026-11-07)

Read first-party CNEquity docs. It is an Apache-2.0 software candidate, not a data release: it says data are not shipped and upstream rights control each collected dataset. Its documented design can retain source/version/fetch time, issuer notice hashes, delisted identities, and dated official membership snapshots, but coverage is finite/uneven and some source permissions remain unknown. No clone/install/provider request/collector run occurred. Do not admit resulting data without source-rights and frozen-scope review. F3 remains `not_accepted`; F4 remains `not_confirmed`. Details: `C6_F3_CNEQUITY_ALTERNATE_SOURCE_REVIEW_RUN01_20261107.md`.
