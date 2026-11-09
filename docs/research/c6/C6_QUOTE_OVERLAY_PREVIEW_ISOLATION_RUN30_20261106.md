# C6 Quote Overlay Isolation Closeout — Run 30 (2026-11-06)

## Change

The K-line service keeps an original `provider_last_bar` copy before applying a display-only live quote to the last visible row. The preview service already substitutes that original row (or excludes a current/future row) before calculating its explicitly unconfirmed preview. However, the browser previously omitted quote metadata while still forwarding the mutated `records` row to `/api/daily-forecast/preview`.

`webui/static/lumo_c6_daily_forecast.js` now copies the record list and, when `quote.applied` is true, restores the final row from `provider_last_bar`. If the original row is absent or its date does not match, the browser fails closed without sending the preview request. The quote remains display-only and is not added to formal forecast inputs.

## Verification

- `node tests/test_c6_daily_forecast_ui.cjs` — passed; 12 scenarios, including restoring the raw provider row and refusing an applied overlay without a matching original row.
- `.venv-intraday/Scripts/python.exe -m pytest -q tests/test_daily_forecast_preview_service.py` — 12 passed; includes same-session after-close raw-bar substitution and existing quote exclusion cases.
- Tests use deterministic fixtures only. No supplier, production service, or external network was contacted; no market data was changed.

## SHA-256

| File | Pre-edit SHA-256 | Post-edit SHA-256 |
|---|---|---|
| `webui/static/lumo_c6_daily_forecast.js` | `85F7E3AE5632947A1E8F4FDA76EA822300317A8B63BF3095877795747CBB4935` (reconstructed by reversing this patch; no pre-edit hash was captured at edit time) | `2C450E47FF5E2FF2D60C146F32EFF512CF21F771F6BA2CE54E8F7656A0286919` |
| `tests/test_c6_daily_forecast_ui.cjs` | `A8CD848245F9C598F903CCA0C00504DC3C5C2BA7A1387A3B361D9B06D877A757` (reconstructed by reversing this patch) | `F4AB3AE31C61D5F16690CF89B40FC58761F5943CC42B9ED0D67F4C260F94CA2A` |
| `tests/test_daily_forecast_preview_service.py` | `CF25D8EF18AF302FA6FFF87EA267C7437608D4377C6DA1A5FD4A5E7A0ED253B8` (reconstructed by reversing this patch) | `1DF055CF0F2E322F2719C4742FCF1015A0E1E4266B0BAD9CAE6CFE2CF836E6D3` |

## Scope

This closes the browser-to-preview quote-overlay separation gap. It does not verify that any provider's displayed quote is an official closing price, admit BaoStock R02 as trusted point-in-time evidence, confirm F3/F4, or establish real prediction effectiveness. Overall C6 remains `not_accepted`.
