# C6 current checkpoint — 2026-11-05

## Overall status

- Product scope remains forecast-only. No buy/sell, portfolio construction, order, or trade execution work is included.
- The latest full source-pinned deterministic regression is run-19 and includes the focused visual patch and its test assertion update (evidence below). The five-request objective is **not complete**: external source/PIT evidence, a deployed authenticated browser/session check, and genuine prospective forecasts/outcomes are still missing.
- Overall C6: `not_accepted`. Real forecast effect: `not_confirmed`.
- A clean code regression is evidence for the tested code/contract set only; it does not waive any data, deployment, or elapsed-time gate.

## Five-request status and exact remaining evidence

| Requirement | Current code evidence | Remaining acceptance gate |
|---|---|---|
| 1. Persist each candidate query | Immutable snapshot service, complete pre-display-limit matched-member denominator, account-scoped routes/UI and synthetic Chromium/Robyn coverage are in the development tree. | Verify actual deployed authenticated identity/account isolation and trustworthy source/query-time provenance. Synthetic membership does not prove real universe completeness or PIT eligibility. |
| 2. Daily forecast API/UI and P3/C6 version adapter | Versioned adapters, daily API/UI, immutable output archive, fixed-model integration smoke and fail-closed evidence resolver exist; deterministic tests pass. | Run against an authorized trusted market evidence bundle and a real non-production authenticated user session. Keep P3 and F2 contract semantics distinct. |
| 3. After-hours quote display isolated from model inputs | Quote card and input-isolation contracts pass with synthetic provider responses; source, quote date and server receive time are displayed separately. | Independently establish that the configured provider response is a valid after-hours quote and freeze its adjustment/session semantics. No such provider evidence is currently accepted. |
| 4. F3/F4 data/evidence chain | Streaming and hash-verifying import/audit/preflight code, BaoStock and AlphaDojo intake tooling, Qlib adapters/runners, and exploratory local data audits are present. BaoStock random-100 integrity checks passed locally; it disclosed 5 incomplete security histories and 11 factor dates without dividend detail. A hash-pinned 43,407-key BaoStock/AlphaDojo audit found close-level p95 absolute relative error 29.57%, while 43,294 common adjacent-date close-return pairs were nearly identical; the AlphaDojo source may not be independent. | Establish project data-use basis, provider/lineage and independence, point-in-time membership/knowledge-time, authoritative price/adjustment semantics, full calendar/corporate-action/delisted coverage, and feature availability/receive timestamps. Current public samples remain exploratory and cannot enter the trusted resolver. See `C6_F3_BAOSTOCK_ALPHADOJO_OVERLAP_AUDIT_20261105.md`. |
| 5. Genuine prospective forecast-effect confirmation | Immutable forecast/label archive and strict evaluator, denominator handling, preregistration contract and timestamp-integrity checks are implemented and covered by regression tests. | No qualifying contemporaneous Lumo forecast cohort with approved input lineage and mature labels is evidenced. Start only after the trusted F3 source is admitted; then observe the preregistered 252 exchange-session confirmation period. Do not replace it with synthetic or retrospective Qlib results. |

## Previous full source-pinned regression receipt — run-17 (before the focused visual patch)

Run: `lab_tmp/c6_final_regression_20261105/run-17/full-regression/`.

- 43 Python test files: **456 passed, 15 subtests passed, 0 failures/errors/skips**.
- JUnit denominator: **456 `testcase` elements**, 0 failures, 0 errors, 0 skipped. Pytest separately reports 15 passed subtests. The earlier 471-case JUnit description incorrectly added the subtests to the XML case count.
- 3 Node UI contract scripts: **23 scenarios passed**, all exit 0.
- Source/test manifest: **94 SHA-256 paths**, 0 missing, 0 post-run drift.
- Manifest SHA-256: `6eb73cd7235a61cab4d675704c7ec3ff987058157395cb01393feb6ff78af2d4`.
- Execution JSON SHA-256: `376739b78fb507fb66d99ec9be67d454b7ac36ae22eb85c0cf1c5ce6ded75d0c`.
- Pytest log SHA-256: `91040de900e19f87ef99077b9091a4be1f79fe6f9197d0465beb2c000da80032`.
- JUnit XML SHA-256: `4fef5000746051a3e57d6d23f9dc1b502bc28b6805d7e0989861b8bd3d3b3600`.
- Environment boundary: no production data read, no live service started, and no market collection performed.

## Latest full source-pinned regression receipt — run-19 (after the visual patch)

Run: `lab_tmp/c6_final_regression_20261105/run-19/full-regression/`.

- 43 Python test files: **456 passed, 15 pytest subtests passed, 0 failures/errors/skips**; duration 268.09 seconds.
- Raw JUnit: **456 `testcase` elements**, 0 failures, 0 errors, 0 skipped. Pytest reports the 15 subtests separately; they are not extra XML cases.
- 3 Node UI contract scripts: **23 scenarios passed**, all exit 0.
- Source/test manifest: **96 SHA-256 paths**, 0 missing and 0 post-run drift. It pins the updated page template, browser smoke, stale-copy assertion test, and local icon; the browser result is separately pinned as an auxiliary validation artifact.
- Manifest SHA-256: `590a6d11e083405861837df0993fd43045aec1701c6b58cf0f2930c374d4f0b6`.
- Execution JSON SHA-256: `1d45f6f094d26aa2c00eefd734f4317092a0ef1dcc5a17bd97facf659df6e057`.
- Pytest log SHA-256: `159934f8b419a9e7b87606bf9ce823fb2f7437adfeee32771b0f201becda7c85`.
- JUnit XML SHA-256: `e8a40c7fcf23152ed9a70ff9c364504f4c5c878373de965473f0a14fc5fa9db8`.
- Node log SHA-256 values: candidate `b345685b6d3b0963bb524223e6dc126f8456da9311a62acf53c24c160263a93f`; daily forecast `e55714ab5584206be697353ecbff25709c7f483fb35e128f2a13dfd1246c100d`; quote snapshot `a8e4edb74c8a15ec033526681fde2329c4222a16d3a631b7c4c5f8efda0afeb9`.
- The run-18 full regression failure (one stale option-copy assertion) remains preserved. Its corrected assertion passed the focused test 1/1 before run-19; run-19 then passed the full denominator.
- Environment boundary: no production data access, live-service start, or market collection; browser page requests were intercepted and its isolated smoke recorded zero non-loopback Python socket attempts.

## Next work, in dependency order

1. Resolve F3 source admissibility: obtain a written data-use basis and authoritative PIT/knowledge-time evidence or explicitly reject that source. Preserve the current exploratory records and gaps.
2. Configure the Linux evidence resolver only from an admitted source, then exercise a real non-production authenticated user/session through the current browser/API integration. Do not reuse a signed approval after any bound source/runner/image/input hash changes.
3. Begin daily immutable Lumo forecast and input snapshots only after steps 1–2 pass. Keep forecast outputs separate from quote-display data.
4. Evaluate only matured, preregistered cohort slots. The 252-session confirmation period cannot be shortened; until it is complete, true forecast effectiveness remains `not_confirmed`.

## 2026-11-05 focused C6 Chromium visual and interaction verification

The actual product template and C6 browser scripts were exercised with Playwright Chromium against an in-process Robyn `TestClient`. This was headless and fully isolated; it was not a request to or a test of the supplied development server. Browser requests were intercepted, external DNS denied, and the Python process recorded zero non-loopback socket attempts.

- Result: 12 API route requests; desktop 1280 px and mobile 390 px viewport checks passed; no page errors; account login/evaluate/model-load/formal-run/logout flow passed with synthetic fixtures. The formal forecast route correctly returned 503 because trusted evidence is not configured, and no forecast archive was created.
- A first mobile-width assertion exposed the chart grid's intrinsic minimum sizing: C6 action controls measured 533 px in a 390 px viewport while the outer document clipped overflow. The template now constrains chart grid tracks and children to `minmax(0, 1fr)` / `min-width: 0`; final action region/button width is 306 px, viewport/document width is 390 px.
- The isolated browser now serves the existing local PNG asset to avoid a false broken-logo screenshot caused by the test's former empty 204 asset stub.
- Screenshots: `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-135555/desktop.png` and `mobile.png`. Full result and per-route request record: `.../run-135555/result.json`; result SHA-256 `ea30aaab812610520b07a46f2c9937af048eb27276d2a18ff23331b58d52b0fc`.
- Final test output: `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-final-20261105-135555.log`, SHA-256 `D4A7C9DDA808278CE6CD9933E6F824514D6E2CF3FDF76C8943A463CAB793DDC3`; `C6_DAILY_ROBYN_BROWSER_INTEGRATION_PASSED routes=12 python_socket_attempts=0`.
- Current hashes: `webui/templates/stock_analysis_home.html` `78CD1F6CC74E39EAA382A16C9791DE01E1E29294EB3F1A0DD591618EBF66CF14`; `tests/browser_c6_daily_robyn_integration_smoke.py` `5D38CFF86764DFAFCA3E7B63AF9C181A4C805D5508AD27CD77E2B134EAE6D538`; desktop screenshot `CC89560023F62CF541E1B39D740FEDC71B0F442EFB714728A02B752D9D5C11FA`; mobile screenshot `E23BBF3C8EEFE170BBA46C39E00123E09E891567DD65F24E8F2DAD9ECEB47D00`.
- Retained diagnostic: run `135016` failed on the new width assertion with the 533 px measurement. The clean final run is `135555`; intermediate evidence remains in its original run directories/logs.

This verifies only local synthetic browser/API/UI behavior for the checked code. It is not real authenticated deployment, real-model inference, trusted market data, or forecast-effect evidence. C6 stays `not_accepted`; effect stays `not_confirmed`. The latest full run-19 manifest includes the current visual template, browser smoke, icon, and corrected test assertion hashes; run-17 is retained only as the earlier baseline.


## 2026-11-05 AlphaDojo refresh check

Fetched the current public AlphaDojo Parquet snapshot as a separate exploratory artifact (pinned repository commit and file SHA in `C6_F3_ALPHA_REFRESH_AUDIT_20261105.md`). A 32,768-row Arrow batch comparison found 13,245 net added rows versus the preserved copy. The same 43,407-key BaoStock overlap still shows a 29.57% p95 close-level relative difference and 99.889% adjacent-return sign agreement; this does not resolve source independence, rights, PIT, or adjustment semantics. F3 remains `not_accepted`; no qualifying contemporaneous Lumo forecasts were created, so F4 remains `not_confirmed` and C6 remains `not_accepted`. This data remains outside the trusted resolver.

## 2026-11-05 current-source Linux HTTP checks

An offline-built current-source acceptance image passed 17/17 real Linux Robyn HTTP checks using temporary local accounts and synthetic candidate query data. These cover page/assets, login/identity, snapshot denominator preservation, cross-account access rejection, missing trusted-input rejection, and logout/token revocation. The supplied 7070 service still runs an October 20 image without the C6 research route. The isolated test backend runs internally, but its browser gateway remains stopped after an automatic approval rejection of the restart. Browser interaction and trusted-market admission remain open. See `C6_CURRENT_SOURCE_LINUX_HTTP_20261105.md` for runtime overrides, hashes, retained failures and the corrected JUnit denominator. No real prospective cohort was generated.

A further raw HTTP/1.1 authentication-header probe passed 7/7 cases against Robyn 0.88.0, including ambiguous multi-value Authorization rejection and caller-ID spoof rejection. It used temporary account sessions and revoked them afterwards. The test gateway remains stopped, so browser and gateway forwarding validation remain pending.

## 2026-11-05 endpoint recheck

Read-only Windows-host GETs confirmed the supplied `127.0.0.1:7070` home page returns 200 while `/research/c6` returns 404; the isolated gateway at `127.0.0.1:18772/research/c6` refuses connections because its container exited with code 1. The current-source Robyn backend remains up on its isolated Docker network, and direct in-container HTTP checks have passed, but these do not substitute for gateway/browser validation. The gateway restart command had previously been blocked by automatic approval review and was not retried. At that endpoint recheck, Windows Chrome UI automation was refused for insufficient current-URL confidence; the subsequent focused headless Chromium visual/interaction result is recorded above and in `C6_DAILY_FORECAST_VISUAL_REVIEW_20261105.md`.

The BaoStock round-robin collector is stopped: its stale lock names PID 10864, which is absent. A metadata-only count found 2,241 bar files with 2,241 receipts and no partial files, against the 5,252-security target. The prior lock-cleanup/collector-resume action was blocked by automatic approval review and was not retried; do not treat the existing process lock as proof that collection is active.

## 2026-11-05 CSI membership candidate

A pinned GitHub candidate now provides CSI 300/500 effective membership intervals and sourced delisting/merger/name-change event rows; a local audit found 1,225 CSI 300 intervals / 949 symbols and 1,099 CSI 500 intervals / 1,002 symbols, with no candidate interval overlaps. It lacks announcement/knowledge timestamps and an explicit data license, covers two indices only, and is not admitted for F3. See `C6_F3_PUBLIC_DATA_LICENSE_AND_EVIDENCE_AUDIT_20261104.md` and the pinned intake at `lab_tmp/c6_public_data_intake_20261105/index_constitution/`. F4 remains `not_confirmed`.

## 2026-11-05 isolated gateway recovery r03/r04

A read-only-root Nginx gateway retry used the pinned local image, non-root UID 101, and UID/GID-owned tmpfs mounts. r03 is retained as a command-entrypoint failure (exit 2); r04 started without the prior tmpfs/cache startup errors, but the internal Docker network reported `internal=true`, and Docker had no effective `NetworkSettings.Ports` mapping for the requested host loopback bind. A Windows-host GET to `127.0.0.1:18772/research/c6` was actively refused. r04 was stopped; the current-source backend remains running only on the isolated internal network. No browser acceptance is claimed. Full attempt details and hashes are in `C6_UI_GATEWAY_RECOVERY_20261105.md`. C6 remains `not_accepted`; forecast effect remains `not_confirmed`.

The isolated current-source UI gateway is now reachable on loopback `http://127.0.0.1:18772/research/c6` through gateway container r05. Host HTTP returned 200 for both `/` and `/research/c6`; this is not yet browser visual/authenticated acceptance. The backend remains on its internal Docker network. The gateway and exact boundary/results are documented in `C6_UI_GATEWAY_RECOVERY_20261105.md` and `lab_tmp/c6_live_ui_20261105/gateway-r05-http-result.json`. Do not use the old `:7070` instance for C6 acceptance; it is an older image. Overall C6 remains `not_accepted`; forecast effect remains `not_confirmed`.

## 2026-11-05 local C6 page data-mount fix

The user's screenshot identified a missing aggregate summary file in the isolated UI image. The host file matched the pinned digest; a network-disabled derived image now contains it read-only. The loopback gateway was switched to that backend. The page route (HTTP 200), summary API, and focused headless Chrome rendering at desktop/mobile widths now pass with the pinned SHA, five disclosed limitations, and three 2,200/2,200 historical denominators; no missing-file message or horizontal overflow appeared. The effect remains not_confirmed; this is a retrospective Qlib summary, not an archived Lumo forecast. User-visible Chrome refresh remains pending. Evidence: summary-mount-r03-smoke.json SHA-256 A1EE4E52576A3DAE5FD9E2050BB9957CB2EEDCB52BF6DC897BA38D54BE847D52; summary-mount-browser-r01.json SHA-256 b54bd22b823c1477843fb5e7ce9f148a86645528c77d17dd4d6eb9288106dabe.

## 2026-11-05 F3 continuation recheck and isolated test memory cleanup

The round-robin BaoStock bundle remains at 261 dated-universe receipts and 2,241/5,252 daily-bar receipts, with zero partial artifacts and no recorded provider restriction `10001011`. Its `.collector.lock` still names PID 10864, which is absent from Windows, Ubuntu-24.04 WSL, and Docker process checks; the existing log ends at request 2,241. A resume launch was rejected by automatic approval review with the generic reason `blocked by policy`; the rejected command did not execute and the intake directory remained unchanged. C6 data intake remains exploratory and not admitted: rights, publication/knowledge times, full point-in-time membership, and adjustment/corporate-action completeness are unresolved. User has the guarded Windows PowerShell resume procedure; do not launch a second collector until a new authoritative process/lock check passes.

The obsolete isolated backend container `lumo-c6-ui-20261105-r02` had no host port and the active loopback gateway upstream was r03, so r02 was stopped (container/image retained). This released approximately 148 MiB. The r03 backend and r05 loopback gateway remain active; the current C6 page endpoint returns HTTP 200. This does not change F3/F4/C6 acceptance status.

## 2026-11-05 in-app browser confirmation and BaoStock live progress

At 2026-11-05 16:20 +08:00, the user's in-app browser tab at `http://127.0.0.1:18772/research/c6` was inspected. The rendered page showed the pinned summary hash `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`, three horizon rows at 2,200/2,200 each, five disclosed limitations, and `effect_status=not_confirmed`; the missing-summary error was absent. This is a retrospective Qlib replay, not a historical Lumo forecast or acceptance result.

The existing serial BaoStock bars run was live at the same check: PID 38328 held the output lock; the PowerShell launcher and Python app-host process were its parent chain, not separate collector runs. It had 2,557/5,252 bar receipts, 2,559 API calls for the local day, no `failures.jsonl`, and no partial artifacts. Do not restart or audit the same output while the lock is held. The bundle remains exploratory and is not admitted to the trusted resolver; provider reuse rights, source independence, point-in-time membership/knowledge times, and complete adjustment/corporate-action evidence remain unresolved.
## 2026-11-05 development-route deployment gate

At 2026-11-05 16:40:13 +08:00, the authoritative development routes exist in `webui/robyn_app.py`. The isolated current-source UI at `http://127.0.0.1:18772/research/c6` and its summary API return HTTP 200. The main development service at `http://127.0.0.1:7070/` returns HTTP 200, but `/research/c6` and `/api/c6/research-summary` both return HTTP 404. C6 source is therefore not deployed in the main development container.

Docker Desktop backend processes and named pipes are present, but `com.docker.service` is stopped. Read-only `docker inspect` and `docker ps` requests hung; only the diagnostic CLI client processes started for those checks were terminated, without changing containers. Starting `com.docker.service` from the non-elevated automation shell failed with an access error. No container was stopped/recreated and no application data was modified. Deployment next requires starting the Docker service in an elevated PowerShell. After Docker CLI health is restored, rebuild/recreate only the `lumo-trade` development service with `compose.yaml`, retaining its existing `./runtime` bind mount, then verify both C6 routes on port 7070. Do not touch the separate data collector.

At this check the BaoStock collector remained active with 3679/5,252 bar receipts; latest log counters were 1413/6,000 requests for this run and 3681/10,000 for the local day; lock: `pid=38328 started=2026-11-05T08:13:22Z`. Its bundle remains exploratory and F3 remains not accepted.

## 2026-11-05 Docker build-context recheck

At 2026-11-05 16:45:31 +08:00, the development Docker build inputs were inspected. `Dockerfile` copies the repository into `/app`; `.dockerignore` does not exclude `data_store/` or `data_store/c6_f4_research_summary.json` (it excludes only `data_store/*.db`). Thus the current summary JSON should enter a fresh development image without an extra bind mount. SHA-256: `.dockerignore` `1C3C10BBAEA6912C8E4A08898BF5AE62BDA11ED488E3004DB202EFF995B199FB`; `Dockerfile` `87CC274125E87227DA686E147F43B17516065462500D4DEA3856EC7F2A7243E8`; `compose.yaml` `EFECF7F9E603E069FEF305DA2A97FEC1E26914F054785E51ECE4A8D81779111A`; summary JSON `6352E588412CB3CE923E24AA0D5CF3AE55543FC54BC991EAB0DA25EBF4CEEF00`; loader `analysis/c6_research_summary.py` `698ED9B215E82D11904CC8C8E31243EFB8EED3E90DD564808706660D9F33B209`; routes `webui/robyn_app.py` `E7F417645DA32B2D06872631DCD72DF38B5E8FB0D64DBC297113BDF71119165F`. This is build-context evidence, not proof that the current `7070` container contains the file. Current `7070` C6 routes still return 404; `18772/research/c6` returns 200. `com.docker.service` is stopped, so image rebuild/recreate remains blocked on elevated service startup. The active BaoStock collector remains PID 38328, lock held; latest log was at API 1500/6000 for this run and 3768/10000 for the local day. Do not touch its output while it is active.

## 2026-11-05 Docker service recovery recheck

At 2026-11-05 16:47:47 +08:00, com.docker.service remained Stopped (startup type Manual); Docker Desktop/backend processes were present (com.docker.backend, Docker Desktop). The System / Service Control Manager log contained event 7034 stating the Docker Desktop Service stopped unexpectedly at 2026-11-04 19:55:56. Read-only HTTP rechecks still returned 200 for the isolated 18772/research/c6 page and 404 for both C6 routes on the old 7070 development container. A bounded docker version diagnostic process was rejected by the automation approval policy before launch; it made no Docker or container changes. Rebuild remains pending elevated Windows service recovery. The current source/summary are already in the Docker build context as documented above.

## 2026-11-05 live endpoint, regression, and collector recheck

At 2026-11-05 16:48:53 +08:00, a fresh host GET returned 200 for `127.0.0.1:7070/` and `127.0.0.1:18772/research/c6`; the C6 page and summary API on the main development service at `7070` still returned 404. `com.docker.service` remained stopped/manual, so no rebuild was attempted. The latest completed deterministic regression remains run-19: 456 Python tests, 15 pytest subtests, 23 Node UI scenarios, zero failures/errors/skips (see `C6_DEV_MERGE_LOG_20261105.md` and `C6_STAGE_RESULTS_20261105.md`; not rerun here).

The same BaoStock serial collector was positively observed alive as PID 38328 (started 16:13:19); its latest log advanced from API request 1,500 to 1,627 of the 6,000 run cap, daily count 3,895/10,000, bar sequence 3,894/5,252. This is progress telemetry, not a receipt audit or F3 acceptance. Do not inspect files being written, restart, or run a second collector. F3 stays `not_accepted`; F4 effect stays `not_confirmed`; overall C6 stays `not_accepted`.

## 2026-11-05 Docker UI and collection recheck

At 2026-11-05 16:52:30 +08:00, the Windows service remained stopped/manual. Computer-use inventory showed Docker Desktop minimized and no open PowerShell window; the attempt to restore the minimized UI failed because Windows desktop composition is disabled (`0x80263001`). No elevated shell was available, and no service or container action was performed. The existing collector PID 38328 remained alive; its log advanced to request 1,846/6,000, local-day count 4,114/10,000, bar sequence 4,113/5,252. This continues the single existing run; output remains untouched.

## 2026-11-05 BaoStock transient connection failures

At 2026-11-05 16:53:43 +08:00, the same serial collector PID 38328 remained alive and had reached request 1,921/6,000. Several recent requests returned WinError 10054 / provider error 10002007 (remote connection reset / receive error). Source review confirmed `write_result` appends these as `failed_retryable` records and returns control to the sequential loop; failed calls are not retried in the current pass, while completed receipt-backed artifacts are hash-checked and skipped on a later resume. No second run was started, and no output artifacts were audited while they are being written. The issue is currently intermittent: the process continues; inspect only the run log for trend until the run ends. The latest specific failures are retained in the run log and failure ledger.

## 2026-11-05 post-resume route status

At 2026-11-05 17:32:14 +08:00, read-only host checks returned HTTP 200 for /research/c6 and /api/c6/research-summary on isolated port 18772; the same two routes on the development port 7070 returned 404. com.docker.service remained stopped/manual. The browser page showed the historical Qlib replay (2024-01-02 through 2024-01-31, 22 sessions; 2,200/2,200 for each 1/2/3-session horizon) and explicitly 
ot_confirmed. No data-collection path was accessed in this recheck. The code merge/regression status is unchanged: run-19 covers 456 Python tests + 15 pytest subtests and 23 Node scenarios with zero failures; overall C6 remains 
ot_accepted, real effect 
ot_confirmed.
