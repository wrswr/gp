# C6 research page Chromium smoke — run 62

Date: 2026-11-07 (Asia/Shanghai)

## Result

The current C6 research template and JavaScript passed a headless Chrome browser smoke using only synthetic, intercepted API responses:

- Browser: installed Google Chrome `156.0.8078.80`; Playwright `1.64.0`.
- Scenarios: **9/9 passed**; browser requests: **13**, with **0 non-fixture requests** and no page errors.
- The checks covered F3/F4 status and XSS-safe text rendering, quote/forecast separation, preview behavior, password clearing and non-persistence of the token, formal-run failure not being archived, evaluation denominators and failure handling, mobile overflow, and logout behavior.
- No real provider or model API was called; no archive was written.
- A 390×844 mobile screenshot was captured for visual inspection. The layout has no horizontal overflow; fixture-only content is visibly escaped as text.

The first run failed at the F3 status assertion because the browser fixture did not include the `runner_execution` object required by the current page. The current UI correctly entered its fail-closed “summary unavailable” state. The fixture was updated with the required synthetic runner contract and the complete smoke then passed. This was a stale test-fixture defect, not a production-data or runner failure; the initial failure remains documented in `lab_tmp/c6_research_browser_run62_20261107/attempt-01.log`.

## Evidence

- Test: `tests/browser_c6_research_flow_smoke.py`, SHA-256 `BEF463238160740514ECF1606AB17AB462FB799BEA6EFF8C63C9E7B9F67C660B`.
- Current template: `webui/templates/c6_research.html`, SHA-256 `0E195B49FC08B7B31449FC8C8690679E3B7BC001381DA323ACAFD6C77C168202`.
- Quote script: `webui/static/lumo_c6_quote_snapshot.js`, SHA-256 `0609394743C3ED9191E3ED4CC74BBBA7F9C3AF4448F72961C06ED7C3A87DA9E2`.
- Forecast script: `webui/static/lumo_c6_daily_forecast.js`, SHA-256 `C8E1CD3FDC9F9851DFF1EBF863748082E9F31ABE44FA866826D31CF992EEEC06`.
- Result: `lab_tmp/c6_research_browser_run62_20261107/c6-research-browser-result.json`, SHA-256 `4BF6C87C7C6E1CA01905641722A3FBDE695F04218145FF3071982F9B76D75ED1`.
- Screenshot: `lab_tmp/c6_research_browser_run62_20261107/c6-research-mobile.png`, SHA-256 `B3946BDC7361C6536CAB6A4CCC4AB5453E5EBC53C0ADAC10D295ACEB21E7AC6E`.

## Acceptance boundary

This is browser-contract and layout evidence for the current source tree. It uses synthetic APIs and credentials, makes no live forecast, and does not prove data-source admission or predictive quality. F3 remains `not_accepted`; F4 effectiveness remains `not_confirmed`. The live application's local read-only endpoint was separately observed at `http://127.0.0.1:7070/api/c6/f3-evidence-summary` with HTTP 200; its data gates remain unresolved.
