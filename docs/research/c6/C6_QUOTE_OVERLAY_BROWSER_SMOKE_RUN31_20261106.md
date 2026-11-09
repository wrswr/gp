# C6 Quote Overlay Browser Smoke — Run 31 (2026-11-06)

## Change under test

The browser smoke fixture now models the production shape: `quote.applied=true`, a chart row with the live quote, and `provider_last_bar` with the original same-date bar. It asserts the visible quote stays in the quote panel while the daily-preview HTTP request contains the restored raw bar and omits quote metadata. Test harness SHA-256: `FFDB952EBF7941C55380C6300910EC62EB87F20508BD87829947402DEC90B65A` (`tests/browser_c6_daily_smoke.py`).

## Outcome

- The already-present `lumo-trade:c6-f5-live-http-run27` image contains the Python Playwright package but not its Chromium executable.
- The already-present Microsoft Playwright image contains Chromium but not the Python Playwright package. Its Chromium binaries were copied locally into a temporary Docker volume; the lumo test image then failed before browser startup because it lacks the OS library `libglib-2.0.so.0`.
- No package or browser was downloaded from the network. The temporary volume was removed, the output directory is empty, and no test container remains.
- Therefore this browser smoke is **not executed**. The source-level UI regression test (12 scenarios) and preview-service test (12 passed) did pass in run-30. Earlier browser visual evidence in run-29 predates this small request-boundary change.

## Scope

This is a test-environment limitation, not a product-test failure. It does not change the run-30 result or imply browser verification for the new path. A compatible local test image needs both the matching Playwright Python runtime and Chromium system libraries. C6 remains `not_accepted` overall pending F3/F4 external evidence gates.
