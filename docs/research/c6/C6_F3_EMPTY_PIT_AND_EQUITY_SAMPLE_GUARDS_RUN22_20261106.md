# F3 empty PIT snapshot and equity-sample guards — run-22

Date: 2026-11-06
Scope: development intake code and deterministic tests. BaoStock R02 was read-only. No network, market collection, production data, or live service was used.

## R02 coverage cross-check

The bundle has 261 dated universe artifacts, but universe/day=2026-11-04.csv.gz is header-only (row_count=0) even though the calendar marks the date as an open session. Run-21 added a fail-closed importer check for this condition.

There are 5,252 per-security bar artifacts. Of the 120 with fewer than the 261 calendar sessions:
- 92 bar date sequences exactly equal open sessions from their security-basic IPO date through the requested end date.
- 27 belong to security-basic status=0 instruments. Each ends the open session before its outDate and is absent from the dated universe snapshot on outDate. The BaoStock API docs define outDate as the delisting date; this is internally consistent with the bundle but does not independently prove last-trading-date semantics.
- One code, sh.516480, has 3 bar rows but no security-basic record. Its 2025-10-09 and 2025-10-13 universe rows have blank code_name, security_type_lookup=unknown, and tradeStatus=0. Keep it out of an accepted equity sample until classified.

The provider docs list IPO/delisting dates and security type semantics (including ETF): https://github.com/zxygithub/baostock/blob/master/docs/pythonAPI.md. These comparisons establish consistency among the bundle's own records, not external historical truth or provider eligibility.

## Code changes

Run-21 added an intake rejection for a trading-day snapshot with no nonempty source code: UNIVERSE_TRADING_DAY_SNAPSHOT_EMPTY.

Run-22 adds a second guard. For a deterministic sample whose declared method is an equity sample, every selected security must be present in the sample-date snapshot with security_type_lookup=stock and is_sh_sz_stock_code=1. An unclassified or non-equity selected member raises SAMPLE_SELECTION_MEMBER_NOT_EQUITY. The validator rereads only that one dated snapshot and retains a bounded selected-code map.

Changed-file SHA-256:
- research/c6_baostock_intake.py: 6c53c4525f2750e285c625d4abccc6ce52cfc18ecaa576d5afab07d39dec4a1d
- tests/test_c6_baostock_intake.py: b05e40c3188e3cc58a081e8344a2ffc5fe303675093ddcc1d53ec32c893f9265

Focused intake test: tests/test_c6_baostock_intake.py — 12 passed.

## Full C6 regression

Run ID: c6-final-regression-run-22-empty-pit-and-equity-type-guards
Evidence directory: lab_tmp/c6_final_regression_20261106/run-22/full-regression/

- 43 Python test files: 459 passed, 15 subtests passed, 0 failures/errors/skips.
- JUnit: 459 testcases, 0 failures/errors/skips.
- 3 Node scripts: 23 scenarios passed (9 + 10 + 4).
- 96 source/test paths hashed before execution; 0 missing or drifted.
- Manifest SHA-256: 61210dbd6162f42bceaeb580a59bc9af280ae8beb9425682a4d840483c2ac6ba
- Execution JSON SHA-256: 3360860773848ce27292d78086aed2e6c38ccb29669771b5d00313b1394d8287
- Pytest log / JUnit XML SHA-256: 7d3166e077933dcd2e45d5d7dc6b64fc5dae5030bfe7f5338a8d1253f9f28918 / 70aecc512745fb30465e5c0039c12788610e9354c15de1df64dbba786216bffc
- Node logs: candidate be65665d254e7b77d02354297b0d1277500cda64474dcc071cc5763f8449fec2; forecast d98d1e5de5a07ffe0d0731ffb0abf2d226e0b0c812de63a300fe6fe9535bc37f; quote 247c787f56a3897c0198707173bd729e20db8a9161493072ed4887936847b636.

Run-22 is the full deterministic code regression. It does not accept F3, admit R02 to the trusted resolver, establish source-use rights, prove PIT publication/knowledge timing, or confirm real forecast effect. F3 still requires:
1. Decide whether to exclude or separately classify sh.516480.
2. Establish the provider data-use basis and publication/availability timestamps.
3. Independently establish PIT universe completeness, delisted coverage, and price/adjustment/corporate-action semantics.
4. Only then rerun frozen admission on an approved sampled evidence package.

F4 remains not_confirmed; the current BaoStock input bundle contains no contemporaneous Lumo forecasts or mature forecast labels.
