# C6 current cross-phase focused regression — 2026-11-04

## Result

The current development tree passed a focused regression spanning all five C6 capability areas:

- Python: **217 passed, 10 subtests passed, 0 failed, 0 errors**, in 30.97 seconds.
- Browser-facing Node contracts: **22 scenarios passed** — candidate snapshot UI 9, daily forecast UI 10, after-close quote snapshot UI 3.
- Python environment: Python 3.11, pytest 9.1.1; Robyn 0.88.0 supplied read-only from the existing `.venv-webui` site-packages. Node v22.16.0.
- Exact test inputs, Robyn node IDs, implementation/test SHA-256 values and environment are in `lab_tmp/c6_end_to_end_focused_regression_20261104/run-02/manifest.json`, SHA-256 `41cea11b4a1db8994f6272fe11e576dfc0846435e21bc0562c6c4716ebe9e0cd`.
- Raw outputs: `run-02/python-c6-focused.log` SHA-256 `a8988d214f74994716ccc960b44a55ed3512d19a989b696875413dfE0D37B55D`; `run-02/node-c6-ui.log` SHA-256 `7921167c2ff4f166b09cf28bb50e5a2bc2f88bddc8a7f5e54c052c089e761399`.

## Expanded C6 unit regression — 2026-11-04

A broader run executed every top-level Python module matching tests/test_c6_*.py and tests/test_daily_forecast_*.py, plus all matching C6/daily-forecast Node contract files. It completed with **280 passed, 3 skipped, 10 subtests passed, 0 failed/errors** across 36 Python files, and **22/22 Node scenarios passed** across 3 files. Python exit code was 0. Skips remain counted, not treated as passes.

- Run directory: lab_tmp/c6_all_unit_regression_20261104/run-01/
- Manifest: manifest.json, SHA-256 6FE38FBB67B0CBA1EF107B114D4CBC4F4D424C070DE6A2C286FF513952F7E1BC
- Python raw log: pytest-c6-all.log, SHA-256 6D2A0B8B9614B89A990C3173C2E2F72303326C6F09A16DDBACF2DE56939BFC2E
- Node raw log: node-c6-ui-all.log, SHA-256 E08F2A35B5AD32FEAB7628207F59B803A0D96F040EB90BC04BA03A0DAB65EA25
- The manifest records every test-file SHA-256, interpreter versions, exact test groups and run scope.
- No production service was started and no external data provider was called.

This expands code-contract coverage but remains unit/contract verification. The skipped cases are not accepted; this run does not establish market-data rights, full point-in-time history, source knowledge-time lineage, real forecast effectiveness, or a full-repository regression.
### Dependency-complete rerun — 2026-11-04

The first expanded run-01 had 3 skips because PyArrow and DuckDB were absent in both installed project Python environments. To close that gap without changing either project virtual environment, PyArrow 26.0.0 and DuckDB 2.0.0 wheels were downloaded from official PyPI, their SHA-256 digests were matched to the PyPI JSON API, and they were installed offline with --no-deps and --require-hashes into a run-local target directory.

With those optional test dependencies present, the same 36 Python C6/daily-forecast test modules completed with **288 passed, 0 skipped, 10 subtests passed, 0 failures/errors**. The 3 Node UI files completed with **22/22 scenarios passed**. Python and Node exit codes were both 0, and every test-source hash matched before and after.

- Final run: lab_tmp/c6_all_unit_regression_20261104/run-02/
- Manifest SHA-256: E34E6AFED83EDB17C620FB121099F2BBF385BACB5F5077C92C5D9B72DEF6503A
- Python log SHA-256: C8FF61C48D2BDC783E210AA02AF9A1E7ECA69D79FAF4771565009A8C9167188F
- Node log SHA-256: E08F2A35B5AD32FEAB7628207F59B803A0D96F040EB90BC04BA03A0DAB65EA25
- Dependency receipt: lab_tmp/c6_all_unit_regression_20261104/run-01/dependency-intake.json, SHA-256 41C60FC747EE0DA9B261E4807B2825333C25B0878BA5C8C3819B6B62EAE81C9D
- Hash-pinned optional dependency lock: lab_tmp/c6_all_unit_regression_20261104/run-01/optional-test-deps.lock, SHA-256 41CB2CD3E09134CC1F7ADF071CB70D6599AD7B641E25EBF710D65B24ED6B12D7
- Wheel digests were verified against the official PyPI package metadata; no live market-data provider or production service was called.

The unit suite now covers the PyArrow Parquet and DuckDB audit paths that were previously skipped. It still does not prove market-data rights, point-in-time completeness, live deployed session integration, or real forecast effectiveness. Run-01, including its three dependency-related skips, remains preserved as the earlier attempt.
## Capability coverage

1. Candidate snapshots: query persistence, pre-display complete-match denominator, authenticated account scoping, duplicate/missing Authorization rejection and UI archive states.
2. Daily prediction API/UI and version adapter: P3/C6 contract checks, input admission, trusted resolver behavior, model adapter and account-scoped route tests.
3. After-close quote display: UI rendering contract and isolation from formal prediction inputs.
4. F3/F4 evidence plumbing: BaoStock bundle/readiness contracts, bounded host runner checks, F3 Docker argument/result checks, preregistered slots, maturity/missing-label and confirmatory-statistics contracts.
5. Forward archive/evaluation: append-only archive evaluation, hash/tamper handling and `not_confirmed` output behavior.

This is focused code-contract verification; it is not the full project regression, browser re-acceptance, external source permission review, PIT evidence, or a real-effect confirmation.

## Preserved environment-correction attempt

`run-01/python-c6-focused.log` is retained with SHA-256 `2f0e0cdde62fb05806876ffeca234e25dab7224025359ff7ec9db7111294454b`. Its 203 passes / 10 subtests were accompanied by 13 errors and 1 failure because the selected interpreter lacked Robyn. No code assertion was weakened. The retry used the already-installed Robyn 0.88.0 through a read-only `PYTHONPATH` and passed the complete selected denominator.

## Limits and remaining gates

- F3 code-runner path is independently reviewed and its latest approved offline Qlib execution is documented in `lab_tmp/c6_public_data_intake_20261104/baostock_qlib_runner/C6_F3_BAOSTOCK_QLIB_RUNNER_IMPLEMENTATION_20261104.md`. Full F3 data/source acceptance remains `not_accepted`: reuse rights, complete historical point-in-time universe and source-knowledge times, and corporate-action/adjustment completeness are not established.
- F4 real Lumo forecast effect remains `not_confirmed`: there is no admissible joined set of contemporaneous forecasts and mature labels over the registered 252-session confirmation period. Historical replay and 400 Qlib forecasts are not accuracy evidence.
- F1/F2/F5 code contracts pass the focused checks here, but full product sign-off still requires the external user-session/source evidence and browser/runtime checks specified in the current plan.
- No production data, production SQLite, live data supplier, model endpoint, order, portfolio or production service was used or started.

## Chromium visual/interaction smoke

An isolated loopback static harness rendered the actual current F5 template/CSS/client in installed Chrome headless. Nine synthetic interaction assertions passed for login gating, password clearing, GET + Bearer evaluation request, and truthful `not_confirmed / not_accepted` output. Desktop screenshot and DOM dump hashes plus the exact current source hashes are recorded in `C6_F5_CHROMIUM_ISOLATED_BROWSER_SMOKE_20261104.md`. This is not live Robyn integration or full-page acceptance. Mobile emulation remains unverified because a nominal 390px raster had a 512px CSS viewport. No production app/API or real data was used.
## Current-source candidate-pool browser smoke

Installed Chrome/Playwright rendered the current screener template/CSS/client and exercised the candidate snapshot flow with synthetic intercepted APIs. Eight scenarios passed; desktop/mobile screenshots were visually inspected, page errors were absent, and document overflow checks passed at 1280×900 and 390×844. Current-source and artifact hashes are in `C6_F1_CURRENT_CHROMIUM_BROWSER_SMOKE_20261104.md`. This does not establish live Robyn/account or source-provenance acceptance.

### Current-source daily forecast and after-close quote Chromium smoke — 2026-11-04

The prior attempt stopped before browser launch because the isolated harness used Windows' default text encoding to read the UTF-8 template (`UnicodeDecodeError`). That failure is retained in `lab_tmp/c6_chromium_current_20261104/daily/run.log`. The harness was corrected to read UTF-8; no product source was changed for this correction.

Installed Chrome 156.0.8078.80 then exercised the current template fragment, `lumo_c6_daily_forecast.js`, and `lumo_c6_quote_snapshot.js` with synthetic, intercepted API responses only. **14/14 assertions passed**, including quote HTML escaping and forecast-input isolation; login, account evaluation, pinned model loading, fail-closed formal forecast without trusted source; logout revocation while a model-load response is delayed; no browser token storage; and no page errors or document/status overflow at desktop 1280×900 and mobile 390×844. Screenshots were visually inspected. The evaluated output continues to state `not_confirmed` / `not_accepted`.

Reproducible artifacts and complete hashes are in `lab_tmp/c6_chromium_current_20261104/daily/run-manifest.json` (SHA-256 `4DD765DBA6198CA9393A43E3AEF4AFC39EE8CFEBF924E63821A671B828B2032C`). The desktop screenshot is 1280×900 and the mobile screenshot 390×844.

This adds current-source isolated browser evidence for the component and quote UI only. APIs were mocked; no live Robyn app, production API, actual account, real quote provider, or forecast model was used. It does not establish full F5 integration or forecast-effect acceptance. `F5` remains incomplete, `F3=not_accepted`, and `F4=not_confirmed`.

### Current-source full-page Chromium-to-Robyn integration — 2026-11-04

Re-ran the complete `stock_analysis_home.html` page in installed Chrome against the current development sources and actual Robyn route handlers via `robyn.testing.TestClient`. All required API paths were exercised: K-line, C6 preview, login, account archive evaluation, model load, formal forecast and logout. The isolated K-line provider, credentials and model runtime were synthetic. The formal forecast correctly returned **503** with the trusted evidence resolver disabled; no forecast was archived, and the page continued to report `not_confirmed` / `not_accepted`.

Desktop and mobile screenshots were visually inspected (1280×900 viewport, 390×844 viewport); no document horizontal overflow or browser page errors were observed. The Python socket guard recorded **0 non-loopback attempts**; browser requests were intercepted and non-local DNS was denied. The app was exercised only through `TestClient`, not a production or listening service. Its temporary user/database root was under the run directory.

The initial harness run log includes import-time Robyn route-registration messages and a temporary test SQLite path; it does not represent a production database or service. This run has 12 intercepted page API requests, including isolated dashboard stubs. Full result, route list, exact hashes and screenshot dimensions: `lab_tmp/c6_chromium_current_20261104/daily/robyn-integration-manifest.json` (SHA-256 `989112BC76C7B90AB855AC0AA8D8B535D117EFDDAB6AEB6682BC7AEA2917F2E6`). The associated result is under `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-153900/`.

This verifies current F5 product-page-to-handler wiring and fail-closed behavior using synthetic inputs. It does not verify a deployed authenticated browser session, real source resolver, real after-close quote provider, or forecast accuracy; F5 remains incomplete, F3 remains `not_accepted`, and F4 remains `not_confirmed`.

### Current-source candidate snapshot Chromium-to-Robyn integration — 2026-11-04

Ran installed Chrome against the current screener template/CSS/client and actual Robyn login, screener, snapshot-save/list/detail, and logout handlers through `robyn.testing.TestClient`. Candidate membership was a synthetic 120-row fixture; the API response displayed 10 rows and archived the full requested denominator (42 included, 78 excluded, 0 not evaluated) into the real snapshot service and a disposable per-run account store. The test checked login gating, query filters/sort/limit, archive intent, complete detail/hash fields, no private member list in the screener response, logout cleanup and no browser storage of the token. It passed with **5 API route requests, 0 page errors, and 0 non-loopback Python socket attempts**. Desktop/mobile screenshots were visually inspected at 1280×900 and 390×844; document horizontal-overflow checks passed.

Full JSON, API transcript, screenshot dimensions, and exact current source/test SHA-256 values are in `lab_tmp/c6_chromium_current_20261104/candidate-robyn-integration-manifest.json` (SHA-256 `078A94A320302F4CB5259215ADB46C325F1DE9CB470A29D35D6A110A4A838D9D`). Run artifacts are under `lab_tmp/c6_candidate_robyn_browser_e2e_20261103/run-154738/`.

The real persistence and Robyn routes are exercised, but the screening results themselves are injected synthetic data with `caller_declared_unverified` provenance. This does not verify real candidate-source authenticity, full point-in-time coverage, deployed session identity, or market data. F1 code/UI integration is verified for this synthetic path; source acceptance remains separate. F3 stays `not_accepted`; F4 stays `not_confirmed`.

### F3 public-data license and evidence audit — 2026-11-04

A read-only review of five alternatives found no new data package meeting the complete F3 bar. The Hugging Face `zcxi/suju` card declares CC BY 4.0 but identifies no upstream provider or capture/revision times and has no PIT membership or corporate-action ledger; the Zenodo candidates either leave the license field blank or provide close-only fields; the GitHub daily OHLC repositories reviewed show no explicit dataset grant and do not provide historical PIT membership; CNEquity's Apache license covers its code while its README says source data remains governed by upstream licenses and is not bundled. Candidate-level scope, exact URLs and dispositions are recorded in `docs/research/c6/C6_F3_PUBLIC_DATA_LICENSE_AND_EVIDENCE_AUDIT_20261104.md`.

This search adds no accepted data source. F3 remains `not_accepted`; F4 true effect remains `not_confirmed`. No dataset was downloaded or test run for this documentation-only audit.


### R02 pre-bars integrity audit — 2026-11-04

The independent streaming auditor checked all 263 staged artifacts: 261 trading-session universe snapshots, one calendar file, and one security-master file. The audit JSON reports audit_status=passed_integrity_no_in_window_ipo_samples, 400 calendar rows, 1,869,679 raw universe rows, and 1,348,284 SH/SZ membership rows classified using the current security master.

- Audit JSON: E:\lumo-trade\lab_tmp\c6_public_data_intake_20261104\baostock_crawl\audits\r02-pre-bars-integrity-20261104.json
- Audit JSON SHA-256: B3B0168869D788FE854BB43110307E2FC6951A2364479D9AAF6A04DB21508CD4
- Scope limit: this is an integrity/coverage check of returned provider snapshots, not proof of complete historical point-in-time membership, provider knowledge time, delisting transitions, data-use rights, or corporate-action completeness. The audit records source_rights_status=not_independently_confirmed and provider_knowledge_time=not_provided. No bars had been collected in the clean R02 staging set at that checkpoint.

### BaoStock resume identity regression — 2026-11-04

The offline receipt-lineage regression passed **10/10** on Python 3.11.5 using temporary files and fake provider results. It proves a hash-valid receipt from the old instrument ordering is rejected before a provider callback can run; it does not accept market data or prove forecast effect. The log contains one deliberately generated invalid-receipt diagnostic for that negative test; the overall test result is OK.

- Test file SHA-256: EAF53EE6CE0AFD8EAD468A8BCD1D46C03C9FEF811AE6AC4D71356198F081F8B5
- Crawler source SHA-256 before and after: 1C017CA7DF490C3BCEAF763EC337528767ABF47C9C350BC5D96CC1B7C86299B1
- Raw log: E:\lumo-trade\lab_tmp\c6_public_data_intake_20261104\baostock_crawl\audits\resume-identity-regression-20261104-run-01\unittest.log
- Raw log SHA-256: 659B1919BBE6526F314DE71FEC4FBD5706EBAE970D4270D80D9155CA1668567F
- Run manifest SHA-256: 3C43575062020E84930E2886BA2FF6F182645B414CEBE2DB2EC807408E135D8E
- Network mode: unit test with fake provider; no external provider call, production service, or production database access.

### Audit-document correction

The malformed tail in this report was replaced from the R02 audit heading onward using the preserved audit JSON, test log, and run manifest. No source code, test inputs, raw logs, or prior failed-run artifacts were changed. The previous report SHA-256 was 1CE8383DCDD7ED5CAC1FB096241FD763ABD4D00401F39D608AD1049528538642.