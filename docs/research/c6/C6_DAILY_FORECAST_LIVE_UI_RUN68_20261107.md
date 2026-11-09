# C6 daily forecast UI closeout — run-68 (2026-11-07)

## Result

The focused daily-forecast checks passed against the current development tree:

- `tests/browser_c6_daily_smoke.py`: **14/14 synthetic Chromium scenarios** passed. It exercises the current template and JavaScript with a mocked API; it does not contact a provider or run a real model.
- `node tests/test_c6_daily_forecast_ui.cjs`: **12/12 UI contract scenarios** passed.
- The live development page at `http://127.0.0.1:7070/` returned HTTP 200 in Chrome 156.0.8078.80. The read-only browser check expanded the page's “深入分析与其他功能” accordion and verified the daily forecast panel and controls render, the daily JS loads, and the `not_confirmed` forecast disclaimer is present.
- With no session/data, preview, formal-run, and evaluation buttons were disabled. The empty results list node was present. Desktop rendered at 1440/1440 px; mobile rendered at 390/390 px with no horizontal overflow. There were no page errors.
- The browser allowed only loopback page/static GETs. Automatic application API GETs, the Plotly CDN request, and unrelated asset GETs were blocked. No non-GET request was attempted. No login, quote request, forecast, evaluation, archive write, or model load was performed.
- A purely synthetic quote was injected into the page's in-memory renderer (without a quote/API request): price `12.34` displayed, `<synthetic-quote>` rendered as escaped text, and even fixture booleans claiming post-close verification/input permission were overridden by `盘后属性：未核验 · 预测输入：禁止`.
- The companion isolated Chromium smoke also verified the preview request removes `quote`/`quote_updated_at`, restores the original provider close after a display-only quote overlay, and fails closed if that original bar is unavailable. The Node contract test passed the same boundary checks.
- Focused Python backend tests passed **162/162** across the daily input, admission, P3 adapter, service, application, evaluation, preview, and repository modules. Authenticated Robyn daily routes passed **6/6** with 32 unrelated tests deselected. Node contracts passed **12/12** daily and **4/4** quote scenarios.

## Runtime/source identity

The healthy Docker app container was inspected read-only; it is the `lumo-trade` container serving `127.0.0.1:7070`. Its template and daily-forecast JavaScript hashes exactly match the development files, so no rebuild/restart was needed for this check.

| File | SHA-256 |
|---|---|
| `webui/templates/stock_analysis_home.html` | `78CD1F6CC74E39EAA382A16C9791DE01E1E29294EB3F1A0DD591618EBF66CF14` |
| `webui/static/lumo_c6_daily_forecast.js` | `C8E1CD3FDC9F9851DFF1EBF863748082E9F31ABE44FA866826D31CF992EEEC06` |
| `webui/static/lumo_c6_quote_snapshot.js` | `0609394743C3ED9191E3ED4CC74BBBA7F9C3AF4448F72961C06ED7C3A87DA9E2` |
| `tests/test_robyn_app.py` | `73A3A35CAAF4D4F31DDE7BC772C6A236017D3193398CDEE268B41478B64DE743` |
| `tests/browser_c6_daily_smoke.py` | `91632E9B28D4B6BF9122E69F0B2AE9673A9C6AB719C753EA021E54E28836CE6C` |
| `tests/test_c6_daily_forecast_ui.cjs` | `D391CCD0CF4CCA771F3D44D4C5985EF818FFC408FBE3D4F4783C392637F86085` |

Container ID: `29556b854a069d028093986b28f3663fd12fc677cdf85a8d6eb6a6d1eede733b`  
Image ID: `sha256:7ec5b5762fd55bf601954f4ca6dbb7c6f3ef0cd2da2521d42c493ec84e942068`  
Health: `healthy`

Machine result, test manifest/history, and screenshots: `lab_tmp/c6-daily-live-readonly/result.json`, `run-manifest.json`, `attempt-history.md`, `desktop.png`, `mobile.png`. The initial live check did not expand the collapsed accordion; the next assertion incorrectly required an empty result list to have visible dimensions. Both were harness mistakes, corrected before the passing run. The initial route-test run exposed a test-only top-level helper import; that import was corrected to the existing `tests` package and the focused route tests passed. `.venv-webui` lacks pytest, so the existing `.venv-intraday` environment was used; no dependency was downloaded. The first Windows invocation also exposed a hard-coded Linux output path; the harness now resolves the repository and output paths portably.

## Limits / next work

This closes the daily-forecast browser/UI and display-only quote contract checks only. It does not validate a real formal-forecast request, trusted market-data provenance, model quality, or realized prediction accuracy. The formal API was not called. F3 remains `not_accepted`; F4 and forecast effect remain `not_confirmed`; overall C6 remains unaccepted. Next: continue F3/F4 evidence gates when their separately approved data and runner inputs are ready.
