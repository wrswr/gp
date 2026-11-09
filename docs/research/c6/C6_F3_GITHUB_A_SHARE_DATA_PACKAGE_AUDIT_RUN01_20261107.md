# C6 F3 GitHub A-share package audit — run 01 (2026-11-07)

## Scope and handling

Audited the public GitHub release `noblechang/a-share-data`, tag `FREE_DATA_v0`, asset `ashare_pit.duckdb`. The asset was downloaded only under `E:\lumo-trade\lab_tmp\c6_f3_github_candidate_20261107` and opened with DuckDB `read_only=true`, a 512 MB memory limit, and two threads. All large-table counts were issued as SQL aggregates; the full 1 GB database was not loaded into Python memory. No product, runtime, or trusted-resolver data was modified, and no provider/API endpoint was called.

Release SHA-256 from the GitHub release page and the local file both equal:

`95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`

Local file size: 1,001,402,368 bytes.

## Read-only schema and integrity results

- Seven tables: `bars`, `security_master`, `trade_calendar`, `adj_factors`, `industry`, `index_daily`, `etf_daily`.
- `bars`: 14,496,343 rows, 5,495 securities, 4,064 dates, 2010-01-04 through 2026-09-24; zero duplicate `(security_id, trade_date)` keys; no invalid OHLC geometry or negative volume.
- Three rows have null price/volume fields. Each is explicitly `tradestatus=0` (suspended); these are retained halted-session rows, not silently dropped.
- The security master has 5,559 unique IDs and valid listing/delisting intervals. All bar rows join to a security, and none fall outside its listing/delisting interval. The 64 securities with no bars were delisted by 2009-12-29, before this package's 2010 bar coverage begins.
- The trade calendar has 6,111 unique dates, including 4,064 trading dates. Every bar date is in the calendar; every trading date has at least one bar.
- `adj_factors`: 51,585 rows over 5,405 securities; zero duplicate security/date keys, zero null or non-positive factors, and zero factor rows without a same-date bar. The table contains only `security_id`, `ex_date`, and `back_factor`.
- `industry`: 744,113 rows across 201 unique snapshot dates (2010-01-29 through 2026-09-24), with no duplicate `(security_id, snap_date)` keys.

The machine-readable outputs are `lab_tmp/c6_f3_github_candidate_20261107/schema-audit.json` (SHA-256 `96589765f28155470f5e5c4ba57424a879805eecfa5e32d45cb553997604828a`) and `quality-audit.json` (SHA-256 `1e60fc59729275f25806ada4f9ef2927658de4c2b5fae1b70afbfe555736976f`). Audit scripts: `audit_duckdb_schema.py` (SHA-256 `351d0a3c42963a1377688049bba0bcf5b6651c1ae670676d6b3fea81d29b405a`) and `audit_duckdb_quality.py` (SHA-256 `e04789d75b38e114f073d62bd43bda84637d9b3b45fc0bcc45bdc463ef68c9f1`).

## F3/F4 decision

This release is useful as a **broader exploratory history candidate** than the selected BaoStock R05 sample: it provides full-market daily rows from 2010, listing/delisting dates, daily ST/suspension fields, adjustment factors, and dated industry snapshots. Its selected-release digest now provides reproducible artifact integrity.

It still cannot be admitted to the trusted resolver or close F3:

1. The README identifies BaoStock as the primary price source, with Tencent for ETF data and AKShare for cross-checks. This does not independently establish underlying source rights.
2. The repository has no separate `LICENSE` file. Its README says the snapshot is for learning/research; that statement alone is not a provider grant for retention, application display, or redistribution.
3. No provider publication/knowledge-time or immutable revision timestamps exist in these tables. `list_date`/`delist_date` express effective validity but do not prove when the information became knowable.
4. There is no corporate-action announcement/event/revision ledger. A `back_factor` table is insufficient to independently reproduce each adjustment or its as-known-at-the-time value.
5. The 64 pre-2010 delisted securities have no bars, so the advertised delisted coverage does not provide complete price history for the full master interval.

No Lumo contemporaneous prediction snapshots are contained in this package. It may support additional retrospective exploratory diagnostics after separate approval of the dataset's research use, but it does not confirm actual Lumo prospective performance.

**Status unchanged:** F3 `not_accepted`; F4 `not_confirmed`; overall C6 `not_accepted`. Do not enable this package in the trusted resolver. No tests, forecast, production access, or collection against market-data providers were performed.

## Public source references

- Repository README: https://github.com/noblechang/a-share-data
- Release page: https://github.com/noblechang/a-share-data/releases/tag/FREE_DATA_v0
- Restore guide: https://github.com/noblechang/a-share-data/blob/main/RESTORE.md
- Source decision: https://github.com/noblechang/a-share-data/blob/main/DATA_SOURCE_DECISION.md