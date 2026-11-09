# F1 current candidate-pool Chromium smoke — 2026-11-04

## Result

Ran the existing candidate-snapshot browser harness against the current development source using the installed Google Chrome channel through the existing Playwright package. The actual screener template, desktop and operations CSS, screener event handler, and current candidate-pool client script were used. All API requests were intercepted at the synthetic `c6.test` origin; no project service, account database, data provider, real market data, or production service was used.

**8 browser scenarios passed**, with no page errors and no horizontal document overflow at 1280×900 and 390×844. The run checks unauthenticated blocking, login/password clearing, automatic save-on-query, the full base/hit/excluded denominator before the display limit, account-scoped archive rendering with untrusted strings rendered as text, logout clearing, archive failure not reported as saved, and mobile layout. Desktop and mobile screenshots were visually inspected.

The result manifest records exact source and artifact hashes: `lab_tmp/c6_chromium_current_20261104/candidate/run-manifest.json`, SHA-256 `140774DEA2C9D1012462C324795D9C18838A5BFC5CF1A75906E045E282588476`.

## Acceptance boundary

This is current-source component and interaction acceptance with synthetic APIs. It does not prove deployed Robyn behavior, real account/session integration, or the authenticity/completeness of the candidate universe/source. Those remain separate gates.

### Current-source candidate snapshot Chromium-to-Robyn integration — 2026-11-04

Ran installed Chrome against the current screener template/CSS/client and actual Robyn login, screener, snapshot-save/list/detail, and logout handlers through `robyn.testing.TestClient`. Candidate membership was a synthetic 120-row fixture; the API response displayed 10 rows and archived the full requested denominator (42 included, 78 excluded, 0 not evaluated) into the real snapshot service and a disposable per-run account store. The test checked login gating, query filters/sort/limit, archive intent, complete detail/hash fields, no private member list in the screener response, logout cleanup and no browser storage of the token. It passed with **5 API route requests, 0 page errors, and 0 non-loopback Python socket attempts**. Desktop/mobile screenshots were visually inspected at 1280×900 and 390×844; document horizontal-overflow checks passed.

Full JSON, API transcript, screenshot dimensions, and exact current source/test SHA-256 values are in `lab_tmp/c6_chromium_current_20261104/candidate-robyn-integration-manifest.json` (SHA-256 `078A94A320302F4CB5259215ADB46C325F1DE9CB470A29D35D6A110A4A838D9D`). Run artifacts are under `lab_tmp/c6_candidate_robyn_browser_e2e_20261103/run-154738/`.

The real persistence and Robyn routes are exercised, but the screening results themselves are injected synthetic data with `caller_declared_unverified` provenance. This does not verify real candidate-source authenticity, full point-in-time coverage, deployed session identity, or market data. F1 code/UI integration is verified for this synthetic path; source acceptance remains separate. F3 stays `not_accepted`; F4 stays `not_confirmed`.

