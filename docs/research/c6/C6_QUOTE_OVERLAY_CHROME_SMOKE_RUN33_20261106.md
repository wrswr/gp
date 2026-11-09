# C6 Quote Overlay Isolated Chrome Smoke — Run 33 (2026-11-06)

## Outcome

A local headless Chrome 156.0.8078.80 test loaded the current development `lumo_c6_daily_forecast.js` from `E:\lumo-trade`. The fixture modeled `quote.applied=true`, a displayed final-row close of 99.99, and a same-date `provider_last_bar` close of 10. Clicking the actual page button triggered the JavaScript preview flow with a stubbed in-page `fetch` (no HTTP listener or external request).

Result: **PASS**. The captured request carried `records[-1].close=10`, `provider_last_bar.close=10`, and no `quote` or `quote_updated_at` fields. The UI status rendered anchor price 10 and retained `not_confirmed`.

## Artifacts and hashes

Directory: `lab_tmp/c6_daily_quote_browser_run31/`.

- Fixture HTML SHA-256: `F75A6EC545D49DDF3703964CA9117DA06BAC4F7D72480C0D93EDA3AC0F9D4FF4`
- Chrome DOM output SHA-256: `4BDE3CAA7639218300695A6D70A278B0A694829866E517E4A8DD399ED578EF12`
- Structured result JSON SHA-256: `4E7F488BBBF35BB4B5AB983263318A721DD09CCCE71EDFB0C9323E0BA16CC0B8`
- Chrome stderr SHA-256 (empty): `E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855`
- Script under test SHA-256: `2C450E47FF5E2FF2D60C146F32EFF512CF21F771F6BA2CE54E8F7656A0286919`

The earlier Playwright-in-Docker attempt remains unexecuted because the local image pair lacks a compatible Python Playwright + Chromium system-library combination; see run-31. This run used the installed Windows Chrome directly and required no download. It does not replace a full page/browser integration run, verify provider closing-price semantics, admit F3 data, or confirm forecast effectiveness. Overall C6 remains `not_accepted`.
