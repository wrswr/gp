# C6 F3 GitHub data search and assembly audit — 2026-11-03

## Outcome

I searched for GitHub-hosted A-share historical prices and point-in-time index membership, then assembled the available small index-membership sources against the local daily bars. This produced a reproducible, bounded-memory **exploratory bundle**, but the candidate membership intervals contain material time inconsistencies. The bundle is therefore rejected as formal F3 PIT evidence and must not be used to upgrade F4 from `not_confirmed`.

## Candidate review

| Candidate | Useful contents | Finding |
|---|---|---|
| [`unliftedq/index-constitution`](https://github.com/unliftedq/index-constitution) | CSI 300/500 member intervals, 1,225 and 1,099 rows respectively; curated CN ticker events | Repository code declares MIT. Its README names CSI notices and Eastmoney, but code licensing does not prove underlying data rights. Against our local security master, intervals claim CSI 500 membership for 195 symbols before their IPO/listing dates and CSI 300/500 rows after delisting. Not accepted as PIT evidence. |
| [`sky910140/financial-agent-takehome`](https://github.com/sky910140/financial-agent-takehome/tree/main/data/market) | CSI 300 index close/volume, 2005-04-08 to 2026-07-10, source metadata and SHA | Metadata declares Tencent Finance and `qfq`. Cross-check against local `sh.000300` finds 4,010 common dates: 4,008 within 0.5%, two exceed 0.5% (2011-12-13: 0.823%; 2011-12-15: 0.537%). Useful for discrepancy checks; source terms and the correct value on outlier dates remain unverified. |
| [`noblechang/a-share-data`](https://github.com/noblechang/a-share-data) | Existing 955 MB DuckDB snapshot, 14.5m daily bars, security master and calendar | Already downloaded locally. Upstream declares “learning and research only”; formal data license and source lineage are unconfirmed. Its audit says full PIT membership, corporate-action knowledge time, feature availability and independent source checks were not performed. |
| [`joshuaxql/qlib_data`](https://huggingface.co/datasets/joshuaxql/qlib_data) | Qlib-format bars/calendar/universe/fundamentals for isolated reader tests | Existing local license review found that Hugging Face's MIT metadata does not establish rights to underlying Tushare-derived data; keep quarantined for parser/format tests. |
| [`rootSunc/CNEquity` data-source rules](https://github.com/rootSunc/CNEquity/blob/main/docs/zh/legal-and-data-sources.md) | Code and adapters that could help construct a local research lake | The project's documentation distinguishes its code license from upstream data rights and notes that public availability does not establish redistribution rights. It is not a ready-to-use licensed historical dataset. |

The upstream README for the index-constitution repository describes opt-in/opt-out membership intervals and names the sources. The script's interval function applies `opt-in <= date < opt-out`; these declared semantics were used without rewriting source dates. [Repository README and source code](https://github.com/unliftedq/index-constitution/blob/main/README.zh.md).

## Assembled artifact

Package: `E:\lumo-trade\lab_tmp\c6_public_data_intake_20261103\github-assembly-20261103`

- CSI 300 interval × local trading-session rows: **1,220,292**; bars present **1,219,177**; absent **1,115**. The absence is accounted for by listing/delisting date conflicts in this candidate and is not forward-filled.
- CSI 500 interval × local trading-session rows: **2,032,000**; bars present **1,821,576**; absent **210,424**. Of the absent rows, 210,400 fall before the security-master listing date, 21 after its delisting date, and 3 are still unexplained within the master date window.
- The datasets are interval × trading-date panels for two indices, not the full A-share universe. The local database excludes BSE from the claimed market scope.
- DuckDB assembly used a **384 MB memory cap**, **one thread**, and read-only access to the local market database. Output is compressed Parquet; source intervals and rows without bars are preserved.

The package's `manifest.json`, `quality-audit.json`, and `SHA256SUMS.txt` hold pinned commits, local/source hashes, row counts, coverage, outlier rows and mismatch samples. All raw downloads and generated Parquet remain under `lab_tmp`; no development service, production database, or product source was changed.

## What this enables

The bundle is useful now for isolated data-reader and validator integration, missing-row handling, and regression cases that must reject impossible membership dates. It is not a positive fixture for data admission. The 2 CSI 300 price outliers also show why hashes and parser success alone are insufficient for source acceptance.

## What GitHub cannot supply for F4

A GitHub market dataset cannot recreate immutable forecasts that Lumo actually produced at the time. A source may supply market prices and a candidate membership history, but it cannot supply the platform's same-session forecast outputs, model/input hashes, real availability timestamps, or the later mature labels tied to those forecasts. F4 still requires daily immutable Lumo snapshots, an accepted data source, and the registered confirmation horizon. Until then, forecast accuracy remains `not_confirmed`.

## Next data gate

For F3 formal admission, the missing material is an accepted source receipt/license and independently reconciled universe, calendar, price, corporate-action, delisting/suspension and feature-availability evidence. The current package can help test rejection and row-accounting behavior, but it does not close that external evidence gate.


## Additional source checked: dated official-file snapshots

A second GitHub archive was pinned at [shansb/cn-market-data-archive](https://github.com/shansb/cn-market-data-archive), commit `bb7228ea92d7b6baee851f79dce6032b47ebd660`. Its README describes the archived CSI files as downloaded from the `000300cons.xls` and `000905cons.xls` source endpoints. The pinned tree has no repository LICENSE, so rights to redistribute the underlying data are not established; keep it inside the isolated research workspace.

I parsed seven archived workbooks read-only and assembled **2,900 exact snapshot rows**: three CSI 300 snapshots (300 symbols each) and four CSI 500 snapshots (500 each). Each row carries the source archive path, original file SHA-256, and pinned repository commit. The sheet's own date field is retained as a **source document date**; it has not been proven to be the announcement timestamp or effective-from date. Archive filename dates and sheet dates differ for some files.

The repository files have OLE Compound Binary File headers despite their `.xlsx` suffix. For inspection only, copies were given an `.xls` suffix and opened read-only; originals remain unchanged. The exact per-file hashes and row counts are in `assembled/official_index_snapshot_source_manifest.json`; the assembled rows and cross-check are included in `assembled/SHA256SUMS.txt`.

A direct set comparison against the previously downloaded `unliftedq/index-constitution` intervals shows why this remains a diagnostic fixture rather than accepted PIT history:

| Index | Source-sheet date | Overlap | Official-file only | Interval-only |
|---|---:|---:|---:|---:|
| CSI 300 | 2026-04-30 | 280/300 | 20 | 20 |
| CSI 300 | 2026-06-15 | 299/300 | 1 | 1 |
| CSI 300 | 2026-10-19 | 300/300 | 0 | 0 |
| CSI 500 | 2026-05-06 | 448/500 | 52 | 52 |
| CSI 500 | 2026-06-15 | 498/500 | 2 | 2 |
| CSI 500 | 2026-10-12 | 499/500 | 1 | 1 |
| CSI 500 | 2026-10-19 | 500/500 | 0 | 0 |

These are **seven sparse observations**, not a continuous membership history. Do not fill gaps by carrying a list forward, infer effective dates from filenames, or treat the two GitHub mirrors as independent truth. Use the rows only for exact-date parser/contract tests and mismatch cases until the dates, source rights, and differences are independently resolved.
