# Quote-to-forecast preview isolation regression — 2026-11-03

## Contract checked

`KlineService._overlay_realtime` records its receipt time using `datetime.now(timezone.utc)`, marks market session and post-close status `unverified` / `False`, and only overlays a quote when the last daily record is dated today. The preview path excludes records dated today or later before hashing or forecasting. This must remain true even though the browser may submit the Kline payload with today's quote-overlaid OHLC row.

## Regression added

`test_realtime_quote_overlay_in_current_daily_bar_is_excluded_from_forecast_input` compares the baseline preview with a payload containing a quote-overlaid current-session daily bar and quote receipt fields. It verifies that the current bar is excluded, the forecast anchor is unchanged, and the input hash is identical. The test also declares the quote unverified and forecast-input-disallowed.

Command:

```powershell
.\.venv-intraday\Scripts\python.exe -m pytest -q tests/test_daily_forecast_preview_service.py
```

Result: **8 passed**.

## SHA-256

- `webui/services/kline_service.py`: `47E8C89B7755D1486EEBA40F2F79E0E24C65BE170C23BE232C78DB2708E23B36`
- `webui/services/daily_forecast_preview_service.py`: `8B80B35F42536777EE3EDECB4D0C3C410A3EAA63DA5532E611066F6FD9196ED3`
- `tests/test_daily_forecast_preview_service.py`: `62F364B67910776FEE5D369E2BCAAD7A248B4777A161137206ECE8673B63C1C7`

## Acceptance boundary

This proves a synthetic regression for the quote-overlay boundary. It does not prove a provider's quote is a true post-close price or admit it to a forecast. The displayed quote remains separate, the live/session marker remains unverified, and source / market-session evidence is still required for Stage 3 acceptance.

## Untrusted post-close flag hardening — 2026-11-04

The quote card previously displayed “已核验” when the response contained `quote.post_close_verified === true`. The production `KlineService` currently hardcodes this field to `false`, but that UI branch trusted a provider/caller boolean without any verifiable attestation contract. The UI now always displays “未核验” and always uses the unverified wording until a real server-side evidence contract exists. Price remains display-only and `forecast_input_allowed` remains ignored.

Regression coverage now injects forged `post_close_verified=true`, `market_session_status=verified`, and `forecast_input_allowed=true`; the normalized Kline response still reports post-close unverified and forecast input false, and the UI still displays unverified. Existing preview tests confirm a current-session quote-overlaid bar is excluded from the forecast input/hash.

Verification:
- `node tests/test_c6_quote_snapshot_ui.cjs` — 3 scenarios passed.
- `.\.venv-intraday\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_kline_service.py` — 18 passed.
- `.\.venv-intraday\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_daily_forecast_preview_service.py` — 8 passed.
- A preliminary cross-file pytest command used `-k` and unintentionally deselected the preview tests (1 passed, 25 deselected); the full files above were then run independently. That preliminary log is retained, not counted as preview coverage.

Hashes:
- `webui/static/lumo_c6_quote_snapshot.js`: `B8F0FA0BCFBE9C4D3EB50CEF9CE6899B09DBC4C5D127A66AC55B23C720A48D55`
- `tests/test_c6_quote_snapshot_ui.cjs`: `06130F3721FC722DC194EE5A69C9BDA272D40D1D2CB91C27F83765C24EDC85FD`
- `tests/test_kline_service.py`: `E6901128D852F087B6D6D0D4CCC7C5CF8D1B4A75595B1D008BB2775F6892C21D`
- `tests/test_daily_forecast_preview_service.py`: `62F364B67910776FEE5D369E2BCAAD7A248B4777A161137206ECE8673B63C1C7`
- Node log: `lab_tmp/c6_quote_snapshot_hardening_20261104/quote-ui-node.log`, SHA-256 `0BFBA6500813BE604A5C8804DA3AF201AC39259C4D4EB051EC13A1085F077FD5`
- Kline suite log: `lab_tmp/c6_quote_snapshot_hardening_20261104/kline-service-full-file.log`, SHA-256 `BD061D5CCC3CFAA4E0B22F786679E69AC57F57BEF16D809E0D42C48D5AFBBCAE`
- Preview suite log: `lab_tmp/c6_quote_snapshot_hardening_20261104/daily-forecast-preview-full-file.log`, SHA-256 `3F58C11BC1D4FA08600CDD4D6C1FFADDA76AF198A228CE37DBD5BAA9C804880B`

This closes the forged-boolean UI trust gap only. There is still no independently verified post-close source/session evidence, so the quote remains “未核验”; Stage 3 real-source acceptance remains open, and forecast-effect status is unchanged.
