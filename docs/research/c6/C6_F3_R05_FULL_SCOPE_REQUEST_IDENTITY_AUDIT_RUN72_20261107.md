# F3 R05 full-scope request identity and membership audit — run-72 (2026-11-07)

## Change

The independent BaoStock scope auditor previously compared the 5,252 daily-bar instrument files with the 100-instrument adjustment-factor sample and required every bar code to appear in every historical session. Those assumptions were incorrect for this receipt set. The auditor now:
- binds calendar, bar and factor request date ranges to the top-level summary;
- rejects recorded nonzero request-identity mismatch counts;
- validates the full daily-bar instrument denominator separately from the factor sample denominator;
- checks each observed bar against that exact date's provider universe snapshot using per-day bitmaps, without retaining the 1.88-million-row universe history in memory;
- retains fail-closed hash, receipt, row-count, duplicate, OHLC and adjustment-flag checks.

## R05 result

Input manifest SHA-256: 782D44E4B6502CA06ABA0530E81AC55C4F407E36141D81E9CF47848CFFD3456F.

The independent audit passed for this bounded exploratory scope:
- 5,815 of 5,815 manifest artifacts independently checked;
- 5,252 bar instrument files, 1,355,877 unique security/session rows;
- 261 calendar sessions and 261 provider-universe snapshots;
- zero bar rows absent from their same-date universe snapshot;
- 100 factor-sample instrument files, 106 factor rows;
- 200 dividend artifacts, 173 event rows;
- all core calendar/bar/factor request ranges match 2025-10-01 through 2026-11-04.

Audit status is passed_for_selected_exploratory_scope only. It is not formal F3 source admission and does not confirm Lumo forecast performance. Coverage remains bounded to the collected provider scope; it is not claimed to be full A-share coverage.

## R06 result

The same auditor rejected R06 with exit code 2 before processing large artifact sets:

AUDIT_STOPPED: summary/request identity mismatch for adjustment_factors: manifest=2025-10-01..2026-11-04, summary=2024-01-01..2026-11-04

This confirms the 2024 start advertised by R06 cannot be used for its bar/factor coverage. The failed dividend audit from run-69 also remains preserved; R06 still lacks required 2024 dividend receipts.

## Tests and preserved attempts

- Final targeted suite: 6 passed, 0 failures/errors/skips; pytest XML denominator: 6.
- R05 full-scope independent audit: exit 0.
- R06 full-scope independent audit: expected fail-closed exit 2.
- Earlier run-70 R05 attempt failed because the old auditor confused the 5,252-bar denominator with the 100-factor sample; log retained.
- Earlier run-71 test attempt had 5 passed and 1 fixture-count assertion failure; corrected fixture and successful run-72 retained. No failure was deleted or overwritten.

## Remaining F3/F4 gates

R05 still reports source rights not independently confirmed, historical PIT completeness not proven, and provider publication/knowledge time not provided. Adjustment-factor/dividend data remains a bounded sample and is not a complete corporate-action announcement/revision ledger. The 5,252-bar audit is integrity evidence for the collected scope only. F3 remains not_accepted; F4 remains not_confirmed because this package contains no contemporaneous Lumo prediction/input archive and no fully matured 252-session confirmatory cohort.

## Hashes

- Auditor: 85C26765D1127C7E7874178B3F2849C1923A72C87B44823AB3158776041C150D
- Auditor tests: A53E59704077BA638C737FDD03CD723167E10F6806A24FD745027C75E086A0F1
- R05 manifest: 782D44E4B6502CA06ABA0530E81AC55C4F407E36141D81E9CF47848CFFD3456F
- R05 audit JSON: 62951D684852505F7E2F1A8717C16864830E8C74403FE56A5C5A6F3AB4C7FDE4
- Final targeted test log: 68B561E34FEFA768A19BF0DBD81AFFB9F8DFAAB57A29C3C4D985F073A6B6BEAD
- Final targeted test JUnit XML: 8E15EE2FE28B14B9DF9952E45E4CA09070289D5A62F975030B706B2C0364AB1D
- R05 audit log: 4E7FD93C949FD3A929C0DBDE68BE110F71F45AEF3945400524B01BEECE362B3D
- R06 fail-closed log: 3EE8E3CDF538ECE1A83495B1AD6872BCF494747078B91E7CCE25C8B0F5930C1C

No collection, provider access, product runtime mutation, or container rebuild occurred.