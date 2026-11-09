# C6 F3 GitHub release candidate structural recheck — 2026-11-04

## Scope

Downloaded the GitHub release `noblechang/a-share-data@FREE_DATA_v0` DuckDB file to an isolated candidate directory with a 1 MiB streaming buffer and incremental SHA-256. This is a read-only structural recheck only; no product ingestion, model training, or forecast evaluation was performed.

## Immutable artifact evidence

- Source release: https://github.com/noblechang/a-share-data/releases/tag/FREE_DATA_v0
- Release commit shown by GitHub: `7a8d083`.
- Release asset: `ashare_pit.duckdb`; HTTP HEAD length `1,001,402,368` bytes; stored size `1,001,402,368` bytes.
- Upstream `SHA256SUMS.txt` declares `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`; downloaded file hash matches.
- Existing isolated candidate `lab_tmp/c6_public_data_intake_20261103/ashare_pit.duckdb` has the same byte length and SHA-256. This download is a byte-identical duplicate, not an independent source or new corroborating evidence.
- The existing F3 real-market runner pins the same database SHA-256 (`research/c6_f3_real_market_runner.py`).

## Read-only inspection

The database was opened from the isolated path using DuckDB 1.5.6, `read_only=true`, external access disabled, one thread, and a 512 MB DuckDB memory limit. Catalog/schema and bounded aggregate SQL were queried; full tables were not loaded into Python lists.

Catalog estimates report seven tables:

| Table | Rows reported by catalog | Key contents |
|---|---:|---|
| `bars` | 14,496,343 | daily OHLCV, adjustment flag, `tradestatus`, `isST` |
| `security_master` | 5,559 | security id, exchange, name, listing/delisting dates, status |
| `trade_calendar` | 6,111 | date and trading-day flag |
| `adj_factors` | 51,585 | security id, ex-date, back-factor |
| `industry` | 744,113 | dated security-industry rows |
| `index_daily` | 28,106 | daily index bars |
| `etf_daily` | 41,342 | daily ETF bars |

Bounded aggregate checks returned:

- `bars`: 14,496,343 rows, 5,495 security ids, 4,064 dates, 2010-01-04 through 2026-09-24.
- `trade_calendar`: 6,111 unique dates, 4,064 trading sessions, 2010-01-01 through 2026-09-24.
- `security_master`: 5,559 unique securities; 337 rows have a delisting date.
- Zero duplicate `(security_id, trade_date)` groups; zero bar rows outside the declared listing/delisting interval.
- Three rows have null OHLC and `tradestatus=0` (suspended); they are status rows, not fabricated prices.
- 64 master securities have no daily bars. The file spans from 2010, so pre-2010 delisted securities and their outcomes are not represented in the bars panel.
- Daily `tradestatus` and `isST` exist, but the database schema has no source publication/knowledge timestamp or revision-history field. Dated industry snapshots likewise do not expose when each version became knowable.

## Rights and acceptance decision

The repository describes the data as built from BaoStock, Tencent, AKShare, and exchange rules and says it is for learning and research. The visible repository file list does not include a data `LICENSE` or a source-specific written grant for storing/reusing the underlying market data. The publisher's statement is retained as attribution, not treated as an independently verified license or authority to relicense upstream data.

The table layout and full-file hash are useful for isolated parser, memory, reconciliation, and Qlib input tests. They do not prove source authenticity, provider rights, complete point-in-time universe membership, historical publication times, adjustment-factor correctness, or complete corporate-action coverage. Therefore:

- `candidate_use`: exploratory isolated engineering/research only
- `source_rights_status`: `not_confirmed`
- `pit_status`: `not_proven`
- `F3`: `not_accepted`
- `F4_real_effect`: `not_confirmed`

No test suite or Qlib run was executed during this inspection; the existing signed F3 runner run remains the prior run and is not repeated.

## Next gate

Do not ask for an API token for this source path. The data itself is already available locally and the existing F3 runner is pinned to its exact hash. To advance F3 beyond exploratory use, obtain explicit source-use terms/provenance and independently verify historical membership and knowledge-time semantics. F4 additionally requires contemporaneous immutable Lumo forecasts, mature outcome labels, and the pre-registered confirmation horizon; this market file alone cannot reconstruct historical Lumo predictions.
## Follow-up: bounded-memory full row-key audit — 2026-11-04

The first full row-key audit failed with DuckDB `OutOfMemoryException` while using `COUNT(DISTINCT (security_id, trade_date))`; the original failure is preserved at `lab_tmp/c6_public_data_intake_20261104/github_noblechang_a_share_data_FREE_DATA_v0_candidate/duckdb-audit-full.log` (SHA-256 `a11cf0363b2eb2f409c45139e8064a2b8f811e78b30561ec16af5bc13d1c7182`). Replaced that operation with a grouped duplicate-key scan that returns only scalar group/excess-row counts, with one DuckDB thread and a 512 MiB DuckDB memory cap. The retry completed against the pinned, read-only 1,001,402,368-byte DB: 14,496,343 bar rows, 0 duplicate key groups, 0 excess duplicate rows; status `verified_unique`. The full process was not restarted after completion was observed.

Regression evidence: `tests/test_c6_public_duckdb_audit.py` passed **5/5** (`lab_tmp/c6_duckdb_audit_memory_fix_20261104/unit.log`, SHA-256 `8ba415bdacfbd6f2f8e6a420ae93b31cf51726022a2bd4b3674b2f86e48fa97c`). The real audit artifact is `lab_tmp/c6_duckdb_audit_memory_fix_20261104/candidate-audit-retry-01.json` (SHA-256 `b0708e2defa2685883083b802cfde71515abee174757fe31c03f902eca13e57e`); concise stdout log SHA-256 `df27d035e2a69b062ef4097f8c643aef954e9864e0e12ff2d058be8f0ccb9533`. The unit tests cover grouped-query selection and exact duplicate group/row counts.

Current hashes: `scripts/research_c6_public_duckdb_audit.py` `31532943334c4c469d05f2905b886ad00db40d5b8f403a8bd3637c7c664fd640`; `tests/test_c6_public_duckdb_audit.py` `ac80aa82f466156235d72601976b66539c658e5885f3983dfc4c8532a0832ddb`.

This closes the memory-bounded structural uniqueness check only. It does not establish data rights, source lineage, complete point-in-time membership, knowledge-time history, corporate-action completeness, or forecast effectiveness. `F3=not_accepted`; `F4=not_confirmed`.
