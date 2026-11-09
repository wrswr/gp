# F5 isolated Chromium browser smoke — 2026-11-04

## Scope and result

Installed Google Chrome headless rendered the current daily-forecast component and its CSS extracted from the development template. The current `webui/static/lumo_c6_daily_forecast.js` ran against an isolated loopback-only static harness with fixed synthetic login and evaluation responses. No Robyn app server, production API, real credentials, quote source, model, or market data was used.

Nine Chromium interaction assertions passed:

1. archive-evaluation action starts disabled before login;
2. synthetic login enables it and clears the password field;
3. the read-only evaluation shows the two-row synthetic archive denominator;
4. output remains `not_confirmed`;
5. output remains `not_accepted`;
6. evaluation uses `GET`;
7. evaluation carries the current in-memory synthetic Bearer token;
8. logout clears the UI session state and disables evaluation again;
9. logout sends a `POST` with the same session token.

Chrome exited successfully. The temporary static server bound only to `127.0.0.1` and was stopped after capture. One prior setup attempt on TCP port 18784 failed with Windows `WSAEACCES`; Chrome was not launched in that attempt. Retrying on the already-proven loopback port 18779 completed all nine assertions.

## Visual artifact and hashes

- Desktop screenshot after evaluation: `lab_tmp/c6_daily_forecast_browser_qa_20261104/chromium-after-evaluation.png`, SHA-256 `F6F47AE6ED5FF65DE78AB875ACAED83A918C24769C9631080BEC2F591825B4D9`.
- Browser DOM after login, evaluation and logout: `lab_tmp/c6_daily_forecast_browser_qa_20261104/chromium-logout-dom.html`, SHA-256 `234B08CDADEB3C85C527019C4F505A8062DD66FA3B89A8FAD377AC2B3056204A`.
- Interaction harness: `lab_tmp/c6_daily_forecast_browser_qa_20261104/logout.html`, SHA-256 `209B93E40B81C51F328259FF24ECC6DCEB4A49C68C3602477757E08C83A838B8`.
- Current source template: `webui/templates/stock_analysis_home.html`, SHA-256 `5B0A29C436531669E007CEA59F8496E297BD08A03465F102AE24C0C99235DA81`.
- Current source client script: `webui/static/lumo_c6_daily_forecast.js`, SHA-256 `973B7270BBB35A6105B7A52C89DCE0995AE6E9EE20B9C0C6E710B235DD4410B8`.
- A nominal 390x844 screenshot had a measured 512px CSS viewport while producing a 390px raster, so it is not accepted as mobile-layout evidence. It does not establish a product overflow; correct mobile emulation remains unverified.

## Acceptance limit

This is a real Chromium runtime smoke of the current component/style/client code with synthetic API responses. It is not a live Robyn integration, the normal user Chrome session, or F5 full acceptance. Authentication against the running app, full-page layout, narrow-device emulation, and real source/forecast effect remain separate gates. F5 focused code contracts pass; live product acceptance remains incomplete. `F4=not_confirmed` and `F3 data/source acceptance=not_accepted` are unchanged.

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

