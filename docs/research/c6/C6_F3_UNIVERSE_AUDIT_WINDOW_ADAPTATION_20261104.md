# F3 universe audit window adaptation — 2026-11-04

## Change

The independent BaoStock universe-window auditor previously hard-failed when its three predeclared IPO checks (March/June 2025) were outside the input calendar. That made the new October 2025–November 2026 crawl impossible to audit even when its artifacts were valid. The auditor now partitions predeclared boundaries: it checks a boundary only when both comparison sessions occur in the audited calendar, and records every outside/partial boundary plus the missing dates under `ipo_boundaries_not_checked_outside_window`. If no fixed boundary is in range, the result says `no_predeclared_boundary_samples_in_window`; it does not call those checks passed.

## Verification

- Auditor helper regression: **3/3 passed**; `py_compile` passed.
- Re-ran the updated independent auditor against the earlier 70-session bundle: **72/72 artifacts checked**, 70/70 universe snapshots matched the trading-session denominator, and the existing three IPO boundaries still passed. Result remains explicitly `formal_f3_acceptance=not_accepted`, `forecast_effect_status=not_confirmed`.
- The new 2025-10..2026-11 crawl is not complete yet and has not been audited by this change.
- A first CLI invocation was stopped before audit start by a PowerShell typo; it is preserved in `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/validation-run-01/original-window-audit-attempt-01-failure.txt` (SHA-256 `C5F56BCA18F1706157E778032C1DA813DE1DB37C88E4DB56A4ED50D233CE732D`). The corrected invocation completed successfully.

## Hashes

- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/audit_baostock_universe_window.py`: `2C4F15870076546E576129B1B132F26654159E7365C29555B16540588DC649C8`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/test_audit_baostock_universe_window.py`: `06D6BBEEE36BE60F19A46EED9D2A7998488C2C0D733C7C4568C13B4E380BC1BC`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/validation-run-01/unit-tests.log`: `26320F669379BBF57FD9877FB6B257A871AD2B1180DC4AF8D080DB506AF14991`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/validation-run-01/original-window-audit.json`: `8031059A2AD0596EC057C0F8D3F54249FDEE1C9A4F8F41889051581E83D0BE65`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/validation-run-01/original-window-audit.log`: `134FC05DC8EFB36E9A83A626E440F61BB4E159C88E5F5ABC2AD3AA3F3E4AB70C`

## Limits

The fixed IPO examples provide only sampled date-boundary checks. No check here proves complete PIT membership, historical security classification, delisting semantics, provider knowledge timestamps, use rights, OHLC or corporate-action accuracy. No production database/service was read or changed. F3 remains `not_accepted`; F4 remains `not_confirmed`.

BaoStock's official access-rules page states a 50,000-call/day maximum and prohibits concurrent connections; the collector's local cap is 1,000 calls/day and it issues one serial request stream. The source page confirms rate/connection rules, not a data-use license: https://www.baostock.com/blacklist (checked 2026-11-04).

A final compatibility rerun after the no-sample-status fix again audited the original window: 72/72 artifact checks, 70/70 session coverage, and 3/3 predeclared IPO boundaries passed. Its JSON is lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/validation-run-02/original-window-audit.json (SHA-256 8031059A2AD0596EC057C0F8D3F54249FDEE1C9A4F8F41889051581E83D0BE65); log hash 1AF656CB45C20D03077A6AD9FDB97122996FC5A5D51EFE71624B8756F2D649A5; test log hash 8CB2513924740CC9215C48FAFDBC2A8988EED1777D7624D6DBEED84ACC99BD79.
