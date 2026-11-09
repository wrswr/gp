# C6 F3 follow-up: yfiua monthly CSI snapshot audit — 2026-11-03

## Result

A second GitHub source was downloaded as a bounded, hash-pinned exploratory package. It adds monthly snapshots over 2023-07 to 2026-10 but is rejected as formal PIT evidence. The key failure is reproducible: 19/33 CSI 500 monthly files from 2025-04 onward contain malformed non-A-share symbols and fewer than 500 valid A-share symbols.

## Source and retrieval

The repository README advertises CSI 300 history from 2023-07 and CSI 500 from 2024-02, updated monthly, and points to historical paths under `YYYY/MM/constituents-$CODE.csv` ([repository README](https://github.com/yfiua/index-constituents)). The code repository is Apache-2.0 ([LICENSE](https://github.com/yfiua/index-constituents/blob/main/LICENSE)); this is a code license and does not grant rights in underlying index data. The repo lists CSI Index Company and exchange sites among its sources, but does not provide an independent data-use grant for those underlying records.

Repository code commit pinned for provenance: `93e4bc64801164ad1192cc592de6d4ff6b39c5cc`. GitHub Pages content was downloaded 2026-11-03 and frozen by per-file SHA-256. Because GitHub Pages paths are mutable and the repository README only supplies month archives, this audit labels the path value `archive_month`; it does not assert announcement or effective dates.

Local package: `lab_tmp/c6_public_data_intake_20261103/yfiua-monthly-snapshots-20261103/`.

- 40 CSI 300 files, 33 CSI 500 files, 73 total.
- 29,854 source rows, no raw-source edits.
- One first attempt to fetch `csi500-2024-09.csv` ended in a TLS/transport error; a retry succeeded. Both attempt and final state are retained in `download_manifest.json` and the final per-file hash manifest.
- Reproducer: `audit_monthly_snapshots.py`; outputs: `snapshot_manifest.json`, `month_to_month_changes.csv`, and `month_vs_official_sparse_same_month.csv`.

## Structural checks and cross-source diagnostics

The parser required `Symbol,Name`, unique symbols, and recorded rather than silently dropping symbols outside the six-digit `.SH/.SS/.SZ/.BJ` pattern. `.SS` is normalized to `.SH` only for set comparisons; source bytes were not changed.

CSI 300: all 40 monthly files contain 300 unique format-valid symbols. Same-month set comparison with the separately pinned CSI-labelled archived files reports:

| Archive month | Overlap | yfiua-only | other archive-only |
|---|---:|---:|---:|
| 2026-04 | 300/300 | 0 | 0 |
| 2026-06 | 281/300 | 19 | 19 |
| 2026-10 | 280/300 | 20 | 20 |

CSI 500: 19 of 33 files from 2025-04 through 2026-10 have 564–576 total rows, but only 409–419 valid six-digit A-share symbols; 145–167 rows per affected file include malformed symbols such as `0020.HK.SZ`. Same-month comparison with the other pinned CSI-labelled source yields 139/500 overlap for 2026-06 and 139/500 for 2026-10; the yfiua set has only 409 valid symbols in those snapshots. These are discrepancy signals: archive dates are not proven to be synchronized, and neither GitHub mirror is treated as independent truth.

## Acceptance decision

Status stays `exploratory_not_accepted`; no market-source acceptance, PIT completeness, F4 accuracy, or formal license status is upgraded. Keep files in `lab_tmp`, not product/runtime source. This package can support tests that must reject malformed symbols, wrong denominators, or unexplained same-month conflicts. It must not be used as a positive CSI 500 or all-A-share universe fixture.

Remaining F3 gates are an admissible data-use basis, effective-dated membership/alias history, source-consistent bars, and reconciled calendar/suspension/delisting/corporate-action semantics. F4 separately still needs synchronized immutable Lumo forecasts and matured forecast-linked outcomes; a public constituent history cannot supply them.
