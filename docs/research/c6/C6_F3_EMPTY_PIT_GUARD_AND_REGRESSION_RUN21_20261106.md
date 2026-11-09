# F3 empty trading-day PIT snapshot guard and C6 regression run-21

Date: 2026-11-06
Scope: development code and synthetic regression only. The BaoStock R02 intake files were read-only; no collection, network access, production data, or live service was used.

## Finding in the downloaded R02 bundle

The raw bundle has 261 dated universe artifacts and the exchange calendar marks 2026-11-04 as a trading day. Its corresponding universe/day=2026-11-04.csv.gz contains only a header and has manifest row_count=0. The prior intake implementation converted that into an empty selected-membership set and continued, so a valid-looking coverage output could be generated without evidence that the provider actually returned that day's universe.

For bars, the manifest has 5,252 per-security artifacts. 5,132 contain all 261 requested sessions; 120 have fewer than 261 rows (minimum 2). A bounded-memory cross-check streamed the security-basic data and only these 120 bar files:
- 92 bar date sequences exactly match all calendar sessions from each instrument's IPO date through the requested end date.
- 27 sequences end on the open session immediately before outDate; each is status=0 in security-basic and absent from that date's universe snapshot. This is consistent with the provider's outDate meaning “delisting date,” but it is an internal cross-check, not independent proof of last-trading-date semantics.
- 1 code, sh.516480, has 3 rows but no security-basic entry. Its dated universe rows on 2025-10-09 and 2025-10-13 have blank names, security_type_lookup=unknown, and tradeStatus=0. It must be classified or excluded from the intended stock sample.

The provider API documentation defines ipoDate as listing date, outDate as delisting date, and security types including stocks and ETFs: https://github.com/zxygithub/baostock/blob/master/docs/pythonAPI.md. The 119 internally reconciled histories should not be confused with independent source validation; resolve sh.516480 before claiming all 5,252 requests form the intended stock universe.

The earlier read-only bundle audit remains available at docs/research/c6/C6_F3_BAOSTOCK_ROUNDROBIN_R02_INTAKE_AUDIT_20261106.md. It verified all manifested files, hashes, receipts, and row counts; structural integrity does not resolve source eligibility.

## Code change

research/c6_baostock_intake.py now counts rows with a nonempty source code while streaming each trading-day universe artifact. It fails closed with UNIVERSE_TRADING_DAY_SNAPSHOT_EMPTY if no such source row exists. It checks source snapshot content rather than selected-code intersection, so a valid populated provider snapshot can still have zero members from a sample selected later in time. The existing out-of-universe bar test now uses a populated snapshot containing another security and continues to verify BAR_CODE_NOT_IN_DATED_UNIVERSE.

Focused test: tests/test_c6_baostock_intake.py — 11 passed.

Changed-file SHA-256:
- research/c6_baostock_intake.py: 2afd492db6f59a4b4bdaffe809fe2c95bc83d480d2bc223d0481557b9fb54cde4
- tests/test_c6_baostock_intake.py: 8b367e02eceeeef99e245a9c9ce8c994f50db67d96371cb4f758d104a93d865

## Full C6 regression

Run ID: c6-final-regression-run-21-baostock-empty-pit-guard
Evidence directory: lab_tmp/c6_final_regression_20261106/run-21/full-regression/

- 43 Python files: 458 passed, 15 subtests passed, 0 failures/errors/skips.
- JUnit: 458 testcases; 0 failures/errors/skips.
- 3 Node scripts: 23 scenarios passed (9 + 10 + 4).
- 96 current source/test paths hashed before execution; 0 missing or drifted.
- Manifest SHA-256: 028816bfb5718303e7750fbcdfe2c65438ee1c2fac44d451dd00f53ab3e842be
- Execution JSON SHA-256: 7d557831907cf3f0143fdda8c802536f5262c6a7506a5e42943748b0d14d38c2
- Pytest log / JUnit XML SHA-256: e92549196aa8c5eb86a61298ea05dfa8d304a60a1057b8aebed1e585b16c09e5 / c9de5879a5af6b9d419edc37cfc22cbc45d5553c55ec3c5a1b6ee8672837e4ea
- Node logs: candidate be65665d254e7b77d02354297b0d1277500cda64474dcc071cc5763f8449fec2; forecast d98d1e5de5a07ffe0d0731ffb0abf2d226e0b0c812de63a300fe6fe9535bc37f; quote 247c787f56a3897c0198707173bd729e20db8a9161493072ed4887936847b636.

The run-21 manifest and raw outputs are preserved. The execution record's JUnit counts were independently recomputed from pytest.xml testcase elements, rather than relying on the XML root summary attributes.

## Acceptance boundary and next F3 work

This hardening prevents empty trading-day snapshots from being silently accepted. It does not make R02 an admitted F3 input or validate historical market truth. R02 remains exploratory and formal_f3_acceptance=not_accepted; source-use basis, publication/knowledge timestamps, historical membership completeness, the 120 short bar histories, adjustment factors, and corporate-action/event coverage remain unresolved. F4 genuine forecast effect remains not_confirmed.

Before F3 admission, reconcile short histories against listing/trading status, provide a nonempty valid snapshot for every open session, establish source-use and publication/availability-time evidence, and supply the required adjustment/corporate-action semantics. Preserve the current R02 bundle and all historical failure records unchanged.
