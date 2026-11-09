# C6 Quote Overlay Service Guard — Run 32 (2026-11-06)

## Result

The KlineService integration test now asserts the exact service contract needed by the browser sanitizer: after the display-only quote changes the visible row's close to 1.5, `provider_last_bar` still contains the same-date original row with close 1.0. This is the source copy restored by the daily-preview browser path.

- `pytest -q tests/test_kline_service.py`: 18 passed.
- Run-30 focused checks remain: `node tests/test_c6_daily_forecast_ui.cjs` (12 scenarios passed); `pytest -q tests/test_daily_forecast_preview_service.py` (12 passed).
- The browser harness was updated to simulate an applied quote and raw provider bar (SHA-256 `FFDB952EBF7941C55380C6300910EC62EB87F20508BD87829947402DEC90B65A`) but did not start because the available isolated image lacked compatible browser/runtime dependencies; see run-31. No network downloads occurred.

## Current SHA-256

- `webui/static/lumo_c6_daily_forecast.js`: `2C450E47FF5E2FF2D60C146F32EFF512CF21F771F6BA2CE54E8F7656A0286919`
- `tests/test_c6_daily_forecast_ui.cjs`: `F4AB3AE31C61D5F16690CF89B40FC58761F5943CC42B9ED0D67F4C260F94CA2A`
- `tests/test_daily_forecast_preview_service.py`: `1DF055CF0F2E322F2719C4742FCF1015A0E1E4266B0BAD9CAE6CFE2CF836E6D3`
- `tests/test_kline_service.py`: `693AB77CCE79DF0C7B19922A7ABDFD3936CC0112DBB305C5AAF9294D3BCED920`

## Scope

This verifies display-versus-preview input separation through deterministic unit tests, not real provider closing-price semantics or prediction quality. F3/F4 evidence gates remain open; overall C6 remains `not_accepted`.
