# C6 selective development merge log — 2026-11-05

## Merge 1: F3 synthetic-only preflight and pipeline fixture

Scope migrated from the isolated working copy into `E:\lumo-trade`:

- `research/c6_f3_synthetic_preflight.py`
- `research/c6_f3_synthetic_runner.py`
- `tests/test_c6_f3_synthetic_preflight.py`
- `tests/test_c6_f3_synthetic_runner.py`
- `tests/fixtures/c6_f3_synthetic/{manifest.json,rows.json}`

The runner is explicitly a deterministic synthetic plumbing smoke. It does not import Qlib, call a model, access market data, use the network, start Docker, or claim forecast quality. Its receipt keeps `real_data_accepted=false` and `forecast_effect=not_confirmed`.

## Migration correction and test history

- First collection attempt failed before test execution because this workspace requires `PYTHONPATH=E:\lumo-trade\tests;E:\lumo-trade` for the legacy test helper import. This was an invocation issue.
- Second run collected 22 tests: 12 preflight tests passed; 10 runner tests failed in setup because the copied test hard-coded the isolated fixture path under `E:\lumo-trade\lab_tmp`. Failure log: `lab_tmp/c6_f3_synthetic_merge_20261105/pytest-targeted-pytestpath.log`.
- Fixed the runner test to use repo-local `tests/fixtures/c6_f3_synthetic`; preserved the synthetic fixture bytes and changed no product behavior to bypass a failed assertion.
- Final targeted command: `.venv-intraday\Scripts\python.exe -m pytest -vv tests/test_c6_f3_synthetic_preflight.py tests/test_c6_f3_synthetic_runner.py --basetemp E:\lumo-trade\_t\f3-synthetic-merge-20261105-portable` with `PYTHONPATH=E:\lumo-trade\tests;E:\lumo-trade`.
- Result: 22 passed, 0 failed, 0 skipped; exit code 0. Log: `lab_tmp/c6_f3_synthetic_merge_20261105/pytest-targeted-portable-fixture.log`; SHA-256 `3f3a97799f7dcce28b29ac2023a0ec2c0981b8d9afee26d1cb3f0331dc363861`.

## Source hashes after migration

| File | SHA-256 |
|---|---|
| `research/c6_f3_synthetic_preflight.py` | `281ccdc5bf5fbf6895a76deedccc40c1f53fbde061aaff95d8090813144edb3f` |
| `research/c6_f3_synthetic_runner.py` | `27f9994b42d2731c5092eacb03ab4247821349df78e9e26421a917e96fc68dcb` |
| `tests/test_c6_f3_synthetic_preflight.py` | `47508ba6d700f4d711ab554ccd0394fd0577bfef203a601802d21eac1467473a` |
| `tests/test_c6_f3_synthetic_runner.py` | `be7fc6169c81df5b8aee9736c875de88c65c23072c9c91dd3b0a275d2838e48d` |
| `tests/fixtures/c6_f3_synthetic/manifest.json` | `973ac53ef490acab953434ceb0726eef6e42a155427a98f91bee1e836054a83b` |
| `tests/fixtures/c6_f3_synthetic/rows.json` | `c98c2eea9b8b2b2413e88686d27e0fcf7b65f360752faac312db38f877d1d352` |

## Acceptance boundary

This merge accepts only the synthetic F3 plumbing tests in the development tree. It does not accept F3 real data, Qlib runtime, PIT universe provenance, F4 actual forecast effects, or overall C6. Those remain subject to the current external evidence gates and Chancellor's data/acceptance review.

## Merge 2: P3 daily forecast service, C6 adapters, and snapshot repository

### Scope migrated into the development tree

- `analysis/quant_contracts.py`
- `analysis/daily_forecast_service.py`
- `analysis/c6_kronos_daily_adapter.py`
- `research/c6_p3_adapter.py`
- `research/c6_p3_forecast_adapter.py`
- `data_store/daily_forecast_repo.py`
- `tests/test_daily_forecast_service.py`
- `tests/test_daily_forecast_repo.py`
- `tests/test_c6_kronos_daily_adapter.py`
- `tests/test_c6_p3_adapter.py`
- `tests/test_c6_p3_forecast_adapter.py`
- `lab_tmp/p3_integration_20261027/b1_oracle.py` (test oracle only)

### Verification and retained failures

- First invocation could not create pytest's basetemp because `E:\lumo-trade\_t` did not exist. This is retained at `lab_tmp/c6_p3_service_merge_20261105/pytest-p3-service-adapters.log` (69 passed, 1 setup error).
- After creating the temp parent, the first actual run exposed an incompatible pre-existing development snapshot repository namespace. That failure is retained at `lab_tmp/c6_p3_service_merge_20261105/pytest-p3-service-adapters-r02.log` (69 passed, 1 failed).
- Merged the corresponding repository implementation and its tests from the isolated source; did not weaken the assertion.
- Final targeted command covered the daily forecast service, snapshot repository, Kronos adapter, P3 adapter, and P3-to-C6 forecast adapter. Result: **105 passed, 0 failed, 0 skipped**, exit code 0.
- Final log: `lab_tmp/c6_p3_service_merge_20261105/pytest-p3-service-repo-adapters-r03.log`; SHA-256 `9fbed4af3b215a828506bfcf34d0856e9bbba4ad55f6b0db74f128d597d620bf`.

### Merged source hashes

| File | SHA-256 |
|---|---|
| `analysis/quant_contracts.py` | `2e993552f7587eee1eab80150ed45e2c5492147c281dedc3574f2783d020e76c` |
| `analysis/daily_forecast_service.py` | `89224520319890971892b3aa9d576b790cedd9348460a8cac8d239c9cc7d6f2f` |
| `analysis/c6_kronos_daily_adapter.py` | `79ecb7991043e41675f477dd9f3b2938c16e5073cdb9a06058e89de73830fa50` |
| `research/c6_p3_adapter.py` | `0406942e40f1cac12337766d68e80a10a98ed3bb14908c313fdfeb4e3c3fb712` |
| `research/c6_p3_forecast_adapter.py` | `6c8f21b6b729dbe206980698f43d57ae5c528b2395eab4674e57f473752be066` |
| `data_store/daily_forecast_repo.py` | `ff65452c1c6551a77a10db189028667b7721702a40756c2784ecb164d2c3a9c1` |
| `tests/test_daily_forecast_service.py` | `f0eeb3ec266b7478d0a3e7c016d269494ec32099ba5332cb65ec0b72dc9e58a1` |
| `tests/test_daily_forecast_repo.py` | `3d92846d72b996b1c1e2c8b58d2e56f9064ca11b9dacb9b21f2e14cccb59e4d8` |
| `tests/test_c6_kronos_daily_adapter.py` | `439f3eee0711b8a81db5dfdc6f856fad132acf56462f9efc2fde1a13b2d7d9a7` |
| `tests/test_c6_p3_adapter.py` | `297273f80c03481e9a583811dfc5e2ed8ac37a277017f89537411de20501c0c5` |
| `tests/test_c6_p3_forecast_adapter.py` | `fd4bc80735499e407ce63d9656c8ae6b451986c704c5cc516fac7d47a73b2bd9` |
| `lab_tmp/p3_integration_20261027/b1_oracle.py` | `e973e2ee5cca78cdfefb8304ce034e3f571ab08679982a4677e213ff7cde5985` |

### Acceptance boundary

This merge accepts the listed P3/C6 daily forecast engineering interfaces against the local deterministic tests. It does **not** accept real Qlib operation, public-data point-in-time provenance, authenticated real-account/browser behavior, mature-label effectiveness, or C6 forecast accuracy. Those require independent evidence and remain open.

## Merge 3: forecast application, evaluation, preview, and evidence-resolver services

### Scope migrated

- `webui/services/daily_forecast_application_service.py`
- `webui/services/daily_forecast_preview_service.py`
- `webui/services/daily_forecast_evaluation_service.py` (new)
- `webui/services/c6_daily_evidence_resolver.py`
- `tests/test_daily_forecast_application_service.py`
- `tests/test_daily_forecast_preview_service.py`
- `tests/test_daily_forecast_evaluation_service.py` (new)
- `tests/test_c6_daily_evidence_resolver.py`

Development files were backed up before replacement under the isolated work root at `lab_tmp/c6-merge-dev-20261105-01/f5-service-backup/`, with `before-manifest.json` SHA-256 `321e0211efde36f6dcc94824f961f54206f53e1cae38b363c183fddc89a0a408`.

### Verification and retained environment failures

- First combined run in `.venv-intraday`: **142 passed, 1 failed** because that interpreter lacked the `robyn` package needed by the real Robyn header-container test. Failure occurred at import (`ModuleNotFoundError`), not at the assertion. Log SHA-256 `ace5a00db1f67e18966dc949b7d353c78020d822060d582afaac48ffc6a73f6d`.
- `.venv-webui` has Robyn but no pytest. To avoid installing packages or changing either environment, the final run used the existing intraday pytest interpreter and added the existing `.venv-webui\Lib\site-packages` to `PYTHONPATH` for the Robyn runtime only. The dedicated authentication file then passed 5/5.
- Final combined run of application/preview/evaluation/resolver, repository/service, adapters, and authentication tests: **143 passed, 0 failed, 0 skipped, 2 subtests passed**, exit 0. Log `lab_tmp/c6_f5_service_merge_20261105/pytest-service-chain-r03-intraday-with-robyn.log`; SHA-256 `d5bf2436fc304fc5395c601e176125a98b3dad9b5286a3dd72157ed9d03a95b0`.
- No tests were skipped to hide the Robyn dependency; the initial environment failure remains recorded.

### Source hashes after migration

| File | SHA-256 |
|---|---|
| `webui/services/daily_forecast_application_service.py` | `9a26872b2fc35967f536889eb576751ae5b0149a0013e847bfa3aab6e29da935` |
| `webui/services/daily_forecast_preview_service.py` | `7963b29960c9a45d356607e989c01d8a83beca5c3a71108f313cca45400abfe6` |
| `webui/services/daily_forecast_evaluation_service.py` | `e70722b9ba1abdc6d9d7d0f24dd19632809088f0d70d6ac02b8a393b7fec1cd8` |
| `webui/services/c6_daily_evidence_resolver.py` | `86f4639849dce01ebf27ac1b0295531b4ac768ace84e3547d3d2f61b8e8e0f98` |
| `tests/test_daily_forecast_application_service.py` | `e5e879831df18cd6e21a3eb9559b40bdcc6a719508e0e2f1d9ad1f332f9c05c1` |
| `tests/test_daily_forecast_preview_service.py` | `193eb8ffb7578a9309bf2a5ec24b9588d1204301fef2e33f02dd82ce88fe74ca` |
| `tests/test_daily_forecast_evaluation_service.py` | `08f07d5bfff12dbf111e6eaf7f13402367d85c0551746ecd360a7d753083164e` |
| `tests/test_c6_daily_evidence_resolver.py` | `8d196feaf38aa2e95d5919eb0d65367fa7083e20fe8f8625db5ac1edc5b2929c` |

### Acceptance boundary

This is local engineering integration only. The services fail closed when trusted evidence is unavailable and keep forecast-effect status `not_confirmed`; passing tests do not prove point-in-time market provenance, actual account behavior, or forecast performance.

## Merge 4: research-page UI and browser flow

### Scope migrated

- `webui/templates/c6_research.html`
- `webui/static/lumo_c6_daily_forecast.js`
- `tests/test_c6_daily_forecast_ui.cjs`
- `tests/browser_c6_research_flow_smoke.py`

The quote snapshot renderer was then corrected to prefer the server response's top-level `quote_updated_at` over the nested quote timestamp. This prevents a provider/caller timestamp from overriding the server receipt timestamp. A conflicting-timestamp regression was added to `tests/test_c6_quote_snapshot_ui.cjs`. Pre-edit versions were backed up under `lab_tmp/c6-merge-dev-20261105-01/f5-ui-backup/` and `existing-quote-contract/`.

### Verification and retained failures

- Node daily-forecast UI contract: 10 scenarios passed; log SHA-256 `0194c28e99aa5c5ee983a54175aefccc80d7fef3eda8f87eec0976440c8eb59a`.
- Node quote-snapshot UI contract: 4 scenarios passed, including conflicting server/provider timestamps; log SHA-256 `4671312fb845b59e39211ef99943db283aa8c64a428793dd930646e26d5483ba`.
- First browser attempt could not find Playwright-managed Chromium. Existing system Chrome 156 was used via `C6_CHROME_EXECUTABLE`; no browser download/install was performed.
- Chromium run exposed a stale smoke assertion about quote timestamp wording and then exposed that the renderer preferred nested quote time over the server's top-level timestamp. Both failures are retained at `lab_tmp/c6_f5_ui_merge_20261105/chrome-r02/chromium-browser-flow.log` and `chrome-r04/chromium-browser-flow.log`. A separate no-executable retry is retained in `chrome-r03/`.
- Updated the smoke assertion to the current explicit `服务端接收时间（UTC）` label, fixed the timestamp precedence, and reran the complete browser flow on system Chrome: **9/9 scenarios passed**, 12 fixture-intercepted requests, 0 non-fixture requests, 0 page errors, no provider/model calls, no archive writes. Log SHA-256 `0289b3628f4eefa7241aeb3ef395ced9336ac496c35ad19ce1c252cf1152264d`; result JSON SHA-256 `dbf4436303095ac61ed0e0eea869b4376249d949420b270c29ddc9f2bfd5595`.

### Acceptance boundary

This accepts only UI presentation and synthetic browser behavior. APIs were intercepted; it is not a real account, model, data-provider, archive, deployment, or forecast-effect acceptance.

## Merge 5: Robyn API wiring for the C6 account forecast archive

### Scope

- Connected `GET /api/daily-forecast/evaluation` to the migrated `webui.services.daily_forecast_evaluation_service.evaluate_account_archive` implementation. The route continues to resolve the repository under the authenticated account's data root.
- Added `Cache-Control: no-store` to successful, unauthenticated, and archive-error responses from this account-scoped endpoint.
- Updated `tests/test_robyn_app.py` to assert the current repository/service output (`label_state_counts`) and target contract (`close-session-return-v1`, unresolved target dates remain null).

### Backups and current source hashes

- Pre-edit route/test files: `E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working\lab_tmp\c6-merge-dev-20261105-01\f5-route-r03\robyn_app.py.before` and `test_robyn_app.py.before`.
- Backup hashes: route `5FF074D41DC545A438B6FDD46C815ACBBD575360F055B88B302DE445FF4B968B`; test `25AD4A72A5E80429F20C170486D820D32780A107E18B6BF836E1AE49330A4162`.
- Current `webui/robyn_app.py` SHA-256: `E7F417645DA32B2D06872631DCD72DF38B5E8FB0D64DBC297113BDF71119165F`.
- Current `tests/test_robyn_app.py` SHA-256: `29C29BDE348E7EC0A05E48A8F4989210593BE3D57401C5C67691E79AF7BA71C0`.

### Verification and retained failed attempts

- Initial targeted run exposed two stale integration defects: the route still used the prior archive evaluator against the migrated repository schema (HTTP 409), and the test asserted a superseded target-version string. Log `lab_tmp/c6_f5_ui_merge_20261105/pytest-robyn-daily-route-r01.log`, SHA-256 `7B014FC19C3B7B0CD23AD707F1558C5074819657FDA45B70C44B18E22AB62674` (5 passed, 2 failed).
- Second targeted attempt retained one remaining stale `calendar_confirmed` assertion and the earlier route/version defects: `pytest-robyn-daily-route-r02.log`, SHA-256 `909B9BEB6AD485FC65C1F707370B8FF130B99EF4203ADEDAD789378CAFE25549` (5 passed, 2 failed).
- After route wiring, targeted run retained one stale target-contract assertion for the removed `calendar_confirmed` field: `pytest-robyn-daily-route-r03.log`, SHA-256 `06356C82F1B9994CBB15138C1EDFD23EC52B9048E6B885DC757DF26E36D55B11` (6 passed, 1 failed).
- Final C6 route-focused run: **7 passed, 0 failed, 29 deselected**, exit 0. Log `lab_tmp/c6_f5_ui_merge_20261105/pytest-robyn-daily-route-r04.log`, SHA-256 `290EA33C737FF77101396B605C4F49534DB4C4C56EA1CC17A710F3B243C3B0C8`.
- First full `test_robyn_app.py` attempt was manually interrupted at about 77% while the general route suite was still running; partial log retained at `pytest-robyn-app-full-r01.log`, SHA-256 `5627F6883AF3DD6E9DB59E98D0862837CADE1CDF46B561D8214185298C412504`.
- Full `tests/test_robyn_app.py` rerun completed: **36 passed, 0 failed, 0 skipped**, exit 0. Log `lab_tmp/c6_f5_ui_merge_20261105/pytest-robyn-app-full-r02.log`, SHA-256 `DD28FD6DFF094193EEAC3A6EDF53D9BA04375C1FECE6851AC417AAAD8DF675E2`.

### Acceptance boundary

This accepts the local Robyn route wiring and synthetic API behavior for C6 account-scoped archive diagnostics. It does not confirm real authentication deployment, point-in-time data provenance, real-market forecast accuracy, the 252-session confirmatory evaluation, or the broader C6 acceptance gates.

## Post-merge regression and P3/F4/F5 schema alignment — 2026-11-05

The current development tree exposed a compatibility defect between `data_store/daily_forecast_repo.py` and `research/c6_f5_archive_evaluator.py`: the evaluator expected legacy snapshot IDs/fields while the repository stores physical `.f-<key>` directories and canonical P3 fields. The evaluator now resolves full forecast identity from committed snapshots, validates its mapping to the physical archive key, and consumes the current horizon/target/model/label fields. The F4 extended replay fixture now uses the current P3 K-line input contract. No test cases were removed or weakened.

Changed files and SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_f5_archive_evaluator.py` | `4677b8d22f712e0ea50046bb38aa7c9bda6f17d949c48bb39e9ef076b4f17e8f` |
| `tests/test_c6_f5_archive_evaluator.py` | `5fc931f15ba0f78d75752107dadd799a8fe071b0797fc473845ff68da765d88d` |
| `tests/test_c6_f4_extended_p3_replay.py` | `917d0db8a9a64aab329ca0d51901ccc4ee2a69abe3a582ef304a1376f65508fc` |

Verification:

- Targeted F4/F5 run `lab_tmp/c6_final_regression_20261105/run-05`: 19 passed, 0 failed; 5 subtests passed. Manifest SHA-256 `db31fba8b0f8acd3e54c41ce7998b1b5f1d56edae2657bc7baa11d548bb5973a`; pytest log SHA-256 `535c703ee5e749e239e5c83fb23b5757897562dc09a2e924306b28a804a7471b`.
- Final C6 regression `lab_tmp/c6_final_regression_20261105/run-06`: 42 Python test files, 425 passed, 3 skipped, 0 failed, 10 subtests passed; 3 Node contracts passed (23 scenarios); overall exit 0. Manifest SHA-256 `cf279f5e160f80b7b0e516b3d1604d964d002be2494d1778a92809ee1feb0d2b`; pytest log SHA-256 `489750fc622cbb64d28eae929a217b9da1ce6ca7c997f015017c2d03e789b8f1`; JUnit SHA-256 `f6e8aad25a5ac7379df844720d89ed7386b8dd95d36f50b91d7be211363ca6a3`.
- Earlier failing attempts remain in their original run directories and are not overwritten. See run-06 `result.json` for all per-script exit codes/log hashes.

Acceptance boundary: this is a clean local regression of the current C6 development tree. It does not close F3 source/license/PIT proof, F4 prospective forecast-effect proof, the 252-session confirmation period, or the real deployed-account/browser gate. Overall C6 remains `not_accepted`; forecast effect remains `not_confirmed`.
## 2026-11-05 F4 fail-closed input-evidence hardening

A review found that an archive row with missing/malformed input-evidence provenance could still enter the scored count. `research/c6_f5_archive_evaluator.py` now rejects that row from scoring while retaining it in the requested denominator. The evaluator requires an input evidence reference, timezone-aware `source_received_at`, `decision_cutoff`, `analysis_as_of`, and `generated_at`; verifies their ordering/alignment and input/anchor/last-bar date consistency; and validates six SHA-256 provenance fields. Added regression cases cover absent reference, absent receive time, cutoff mismatch, and malformed source hash. No denominator or assertions were reduced.

Latest hashes:

| File | SHA-256 |
|---|---|
| `research/c6_f5_archive_evaluator.py` | `b9305e9b299737f2ace1f5bcd6626157824d1f59f65f4f7e30ea0e382d796128` |
| `tests/test_c6_f5_archive_evaluator.py` | `ace475c846d8728ce696923da3fc75b07e9bba33df58ebcbe292c856a5ad166c` |

Targeted F4/F5 verification: 16 passed, 0 failed, 9 subtests passed; manifest/log/JUnit hashes are in `C6_STAGE_RESULTS_20261105.md` under the F4 evidence-hardening entry. The subsequent C6 regression used installed official PyPI test dependencies (`pyarrow==23.0.1`, `duckdb==2.0.0`) and completed 434 passed, 0 skipped, 0 failed, 14 subtests plus 23 Node UI scenarios; run-12 manifest/log/JUnit hashes are recorded in the stage report.

Acceptance remains limited to deterministic code and synthetic contracts. It does not prove source licensing/PIT eligibility or real forecast effect.

## 2026-11-05 prospective generation-time integrity fix

The formal daily forecast application previously set `generated_at` equal to the evidence `decision_cutoff`, which backdated the model output to its input boundary. It now records an actual timezone-aware completion timestamp separately from the signed cutoff, rejects naive/backward clocks and requires completion strictly after cutoff, revalidates the target sessions at completion, refreshes the snapshot content hash, and does not persist stale/past-target outputs. The F4 evaluator now requires `generated_at > decision_cutoff`; equality remains in the requested denominator but is unscored. Regression tests assert completion time differs from and is later than cutoff and verify equal timestamps are rejected.

Current SHA-256:

| File | SHA-256 |
|---|---|
| `webui/services/daily_forecast_application_service.py` | `7916648769b8ecd69217a1fecce1037b909bd82ed857c2d5953c8cd0bf1a626e` |
| `research/c6_f5_archive_evaluator.py` | `67bbd1957937f308bcfb6a298b192d9d8a9f9542ecccb5a56da8b8ea12214636` |
| `tests/test_daily_forecast_application_service.py` | `4e83c448df928332d91be57d0eed08dca23c938987ef411ee2823621f39a1aa1` |
| `tests/test_c6_f5_archive_evaluator.py` | `4c3d45575d140c48d43cd429618bb0aa15c30bbcd9bd733925fd82eb7a67d370` |

Targeted regression: 23 passed, 10 subtests, 0 failures. Full post-fix regression: 42 Python files / 434 passed / 0 skipped / 15 subtests and 3 Node scripts / 23 scenarios; exit 0. Run-13 manifest, log, JUnit and execution-record hashes are preserved in `C6_STAGE_RESULTS_20261105.md`.

This closes a timestamp-integrity code defect only. No actual daily cohort was created; no verified F3 market source or 252-session F4 evidence is available, so C6 overall remains not accepted and real effect remains not confirmed.

## 2026-11-05 — Qlib TAR structural auditor path-collision hardening

Updated the development TAR auditor and tests to reject file/directory prefix collisions in both member orders and enforce bounded path metadata. Focused tests passed 20/20; full source-pinned regression passed 456 Python tests + 15 subtests and 23 Node scenarios across 94 hashed paths with no drift. The real archive remains unchanged; r09 reports the known SHT00018 coverage discrepancy and exits 3. This is a code-quality merge into the development tree only, not data-source or C6 acceptance. Independent review remains pending. See `C6_F3_QLIB_TAR_PREFIX_COLLISION_FIX_20261105.md` and the corresponding run-01/run-02 evidence under `lab_tmp/c6_qlib_tar_prefix_conflict_fix_20261105/`.

## 2026-11-05 — BaoStock sampled-data audit evidence

Ran the existing streaming cross-auditor offline against the hash-receipted 100-security daily-bar/factor and dividend bundles. Internal integrity checks passed; incomplete per-security histories and 11 factor/dividend date differences are explicitly reported. The sample remains research/test-only because it is survivorship-conditioned and lacks proven provider knowledge-time and project data-use rights. No product resolver or forecast-effect calculation used it. See `C6_F3_BAOSTOCK_RANDOM100_CROSS_AUDIT_20261105.md` and receipt under `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/`.

## 2026-11-05 — BaoStock official API reference corrected

Updated the BaoStock collector and README to use the current official API guide URL; the previous GitHub documentation URL was stale. Added a static contract test. Focused intake suite passed **21/21**; log SHA-256 `E9C7043FA80F5A071539DD5CDF9CD53E7685BC0B5C3546EE539B48DAFEE70AC7`. Collector SHA-256: `80A88C4D9D592059D91BE5D2BCD7BA3DF45A3B81E1F086ECB2B19A4E64B00300`. This is maintenance only; it does not prove F3 data-use rights/PIT provenance or F4 forecast effect.

## 2026-11-05 — Current-source C6 regression run-17

Rebuilt and executed the full source-pinned regression after detecting two changed Qlib TAR audit files outside run-16's frozen hashes. Current run-17 covers 43 Python files and 3 Node scripts: **456 passed, 15 subtests, 0 failures/errors/skips; 23 Node scenarios passed; 94 hashes with zero drift**. The raw JUnit XML contains **456 `testcase` elements**, with 0 failures, 0 errors, and 0 skipped; the 15 pytest subtests are reported separately and are not additional XML test cases. The earlier 471-case description was a counting error and is superseded by this raw-file check. Manifest/execution SHA-256: `6eb73cd7235a61cab4d675704c7ec3ff987058157395cb01393feb6ff78af2d4` / `376739b78fb507fb66d99ec9be67d454b7ac36ae22eb85c0cf1c5ce6ded75d0c`. Test logs and exact run directory are in `lab_tmp/c6_final_regression_20261105/run-17/full-regression/`.

This supports current deterministic code/contract status only. The five-product objective remains open at the F3 source/PIT gate, the live authenticated browser gate, and true prospective forecast-effect gate. See `C6_CURRENT_CHECKPOINT_20261105.md` for the requirement-by-requirement next actions.

## 2026-11-05 — Focused daily-forecast visual acceptance

Fixed a real mobile CSS grid intrinsic-width defect in `webui/templates/stock_analysis_home.html` and made the isolated browser harness serve the repository's existing local icon instead of an empty 204 asset stub. Final headless Chromium/Robyn TestClient run `run-135555` passed 12 route requests and desktop/mobile control/layout assertions; mobile action controls fit within a 390 px viewport (306 px wide). No page errors or non-loopback Python socket attempts. Result/log and source hashes are documented in `C6_DAILY_FORECAST_VISUAL_REVIEW_20261105.md`.

The retained pre-fix run `135016` exposed 533 px mobile controls and is not discarded. This is synthetic local UI/API evidence only. Run-17 predates the visual patch; the subsequent run-19 full regression includes the current template, browser smoke, icon, and corrected option-copy assertion hashes. The deployed browser/gateway, F3 trusted data, and F4 real forecast effect remain open; C6 stays `not_accepted` / `not_confirmed`.

## 2026-11-05 — Current-source full regression after visual fix — run-19

Run-19 re-ran the frozen full C6 deterministic regression after the responsive CSS correction and stale test-copy assertion fix. It pins 96 source/test paths and the browser smoke result; there were zero missing paths and zero post-run drift.

- 43 Python files: **456 passed, 15 pytest subtests, 0 failures/errors/skips**; elapsed 268.09 seconds.
- Raw JUnit: **456 testcase elements**, 0 failures/errors/skips. Subtests are separately counted and are not extra XML cases.
- 3 Node scripts: **23 scenarios passed**.
- Manifest SHA-256: `590a6d11e083405861837df0993fd43045aec1701c6b58cf0f2930c374d4f0b6`.
- Execution JSON SHA-256: `1d45f6f094d26aa2c00eefd734f4317092a0ef1dcc5a17bd97facf659df6e057`.
- Pytest log / JUnit XML SHA-256: `159934f8b419a9e7b87606bf9ce823fb2f7437adfeee32771b0f201becda7c85` / `e8a40c7fcf23152ed9a70ff9c364504f4c5c878373de965473f0a14fc5fa9db8`.
- Run-18's one stale option-copy assertion failure remains preserved. Its corrected assertion passed focused 1/1 before run-19, which then passed the full denominator.
- No production data was read, no live service started, and no market collection performed.

This run verifies deterministic code/contracts for the pinned local tree only. It does not close the trusted F3 data-rights/PIT gate, deployed authenticated browser/session gate, or the 252-session prospective effect gate. C6 remains `not_accepted`; effect remains `not_confirmed`.
