# Stock suite: current daily data failure contract

Date: 2026-10-25 (Asia/Shanghai)

Scope: isolated customer API working copy only. Production is unchanged. This change closes the customer-visible failure path when the online current-review daily OHLCV request fails after the live quote gate has succeeded.

## Behavior

- `DailyRangeUnavailableError` from the stock-suite computation returns `success=false`, `state=online_data_unavailable`, `reason_code=daily_ohlcv_unavailable`, `analysis=null`, and a customer-readable stop message. The original exception remains in `detail` for diagnosis.
- `AdjustmentBasisConflictError` returns `success=false`, `state=analysis_blocked`, `reason_code=adjustment_basis_conflict`, and `analysis=null`. It is kept distinct from provider unavailability.
- The stock-analysis API maps those structured states to HTTP 503 and HTTP 409 respectively. The desktop client already parses the response error and clears `currentSuitePayload` on a failed refresh, so it cannot render the prior analysis as the new result.
- Other service exceptions keep their existing generic error behavior.

## Changed files

- `webui/services/stock_suite_service.py`
- `webui/robyn_app.py`
- `tests/test_stock_suite_service.py` (new focused cases; not run by the implementer)
- `tests/test_robyn_app.py` (new route contract cases; not run by the implementer)

## Acceptance status

Implementation and focused API contract acceptance are complete in the isolated copy. The authorized group-lead one-shot runner collected and executed 16/16 cases; 16 passed, 0 failed, exit code 0. It used one Python process, temporary directories/SQLite, denied all external network attempts (0), and allowed 9 local loopback connections for the Robyn test client; pytest time was 5.24s and total runner time 8.424s. The focused set covered service success and exception mapping, HTTP 503 for current daily-data unavailability, HTTP 409 for adjustment-basis conflict, plus existing quote and intraday fail-closed paths. Verified log: `lab_tmp/stock_suite_daily_fail_closed_acceptance_verified.log`, SHA-256 `185279E9E3B928D8C18A5A30F78101BC152E14783F59E58DC3859CC7A55F4275`. The test date-contract fixture explicitly injects an allowed test policy solely to isolate that contract; it does not imply production permission. No real provider request, monitor, backtest, migration, deployment, or production edit occurred. This is engineering/API-contract acceptance, not evidence of prediction accuracy or real provider availability; prediction-quality denominator N=0.

Required checks: service emits the structured fail-closed bodies for both exception types; daily-data failure is HTTP 503 and does not include prior analysis; adjustment-basis conflict is HTTP 409; existing success and quote-unavailable paths remain unchanged. Use mock providers, temporary SQLite, and outbound network denial. Prediction-quality denominator: N=0.

## Candidate SHA-256

| File | SHA-256 |
|---|---|
| `webui/services/stock_suite_service.py` | `31FF42226A1E16DC8A32DD28B4128BA4184E3CF26A5356BBB4FF6F4D822BCCCC` |
| `webui/robyn_app.py` | `A1443F4396C1B68D97DDEBB1BBBAF26F3696F5EE770788713ED7173EFBEB918E` |
| `tests/test_stock_suite_service.py` | `42AEB38F164CAF4058B56D33DD013D71A05AAF0EACEA45405CD26BF7D703DB80` |
| `tests/test_robyn_app.py` | `D1AB98D97096352B15EBF97AF48044DD38889AFAC8F39D8A4EA1F16E14E701B4` |
| `analysis/fundamental_data_collector.py` (syntax-only indentation fix) | `60B36B19D0650AB86430CC10AFBCB474DE68C461755EE4925A8EE821C7887312` |
