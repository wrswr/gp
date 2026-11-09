# C6 F4 GitHub CSI 300 data intake and reconciliation — 2026-11-02

## Disposition

A public CSI 300 historical-prices dataset was obtained from [AndyLongest/HistoricalIndexPrices](https://github.com/AndyLongest/HistoricalIndexPrices) and fixed to commit bdb5c01084b314a94edfad155547d9373d0d8191. The repository documents coverage from 2014-10-31 through 2025-08-22, 667 historical CSI 300 securities, and membership-period observations rather than backfilling today's constituents. Its README also states that Chinese constituent prices were reconstructed from Qlib-normalized data and that the repository is not an official CSI source publication.

The data is stored only under the isolated intake root:

E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working\lab_tmp\portfolio_c6_20261031\inputs\github_historical_index_prices_csi300_20261102

It has not been copied into product/runtime data or merged as a product asset. GitHub repository metadata declares no repository license; this package is retained for this internal exploratory test only. Do not redistribute or productize without a separate rights review.

## Integrity and coverage

- 667 CSI 300 constituent CSV files: 184,848,346 bytes; all 667 per-file SHA-256 checks passed.
- 673 additional pinned files (Parquet, index/calendar, mapping, README): 67,815,617 bytes; all 673 per-file SHA-256 checks passed.
- Historical prices: 773,160 rows across 667 securities; 2631 CSI 300 index-calendar dates; observed data range 2014-10-31 through 2025-08-22.
- No duplicate security/date keys and no source rows flagged as bad quality in the downloaded constituent files.
- CSV reconciliation runner used the existing Qlib Docker image with --network none, read-only data mounts, read-only container root, non-root UID, and bounded CPU/memory/PID limits.

Manifests:

- Full CSV manifest SHA-256: 2f9434c263e14a522c83dee094ba8d4708052fb528502efc5bca6ec4b75dfd0f
- Initial dataset manifest SHA-256: 73830c35ce52cd852188a566202be70573519e1e6a2eaf69523013320f8dde53

## F4 sample reconciliation

The source was joined to the frozen same-row evidence C6_F4_QLIB_LUMO_P3_SAME_ROWS_20261102.json (SHA-256 876cb5b38fba90c203b924881f5295208385c366acd472c27aa7e6501cae8904).

- Requested forecast rows: 2200 (22 January 2024 sessions × 100 deterministic rows).
- Point-in-time source price/membership present at each forecast date: 2200/2200.
- Mature close observations available at 1, 2, and 3 index sessions after each forecast date: 2200/2200 for each horizon.
- Rebuilt the Qlib formula's label interval and matched every frozen label row: 2200/2200 reconstructed. The population-z label reconstruction differs from the frozen Qlib label by MAE 0.007004, with maximum absolute difference 0.327744. This is close on average but not exact; the source's reconstructed-price and adjustment lineage is not strong enough to call it an independent exact label oracle.

The Qlib Alpha158 default label in the frozen run is Ref($close, -2)/Ref($close, -1)-1. At forecast origin t, that is the one-session return from t+1 close to t+2 close; it is not the immediate t close to t+1 close target. The initial audit mistakenly tested t to t+1; that output remains preserved as evidence/f4_pit_data_audit_20261102/csv_pit_reconciliation.json. The corrected audit uses the formula's actual offset and is evidence/f4_pit_data_audit_20261102/csv_pit_reconciliation_v2.json (SHA-256 9db2ab275aeebff79731929891323e4c5097ee0b2579d84cc1c15c4ca5dcd3c2). The script is evidence/f4_pit_data_audit_20261102/csv_audit_v2.py (SHA-256 d9ef0ab7e67218c3766ea7abc735bbc6a50136685e2a7ccb54dbd7ee2195b140).

## Same-row exploratory results

Re-evaluated from the frozen 2200-row Qlib target output, without dropping requested rows:

| Forecast | MAE (z-score target) | RMSE | Directional accuracy |
|---|---:|---:|---:|
| Qlib Alpha158 + LightGBM | 0.743168 | 1.015301 | 52.14% |
| Lumo P3 B1 retrospective replay | 0.988808 | 1.331872 | 55.45% |
| Zero-score baseline MAE | 0.743085 | — | — |

Qlib is marginally worse than the zero-score baseline on MAE/RMSE; P3 has higher direction accuracy but materially worse error metrics. The Qlib model's best boosting iteration was 1. The one-month sample is weak exploratory evidence, not a production-accuracy claim or a statistically conclusive result.

## Runner cleanup retest

A clean-exit rerun wrote the exact same result JSON SHA-256 as the prior Qlib run: 8d60a1ee0bfe4c90507c42579bec7c86a7442c3eb9e7fce3944d31bb6de0194d. However, after printing F4_QLIB_EVAL_OK, the container remained idle (0% CPU, one Python process, no output changes). It was manually stopped by exact container ID; the --rm container was removed. Therefore the proposed threading change did not establish unattended clean exit. This failed cleanup attempt is retained in evidence/f4_clean_exit_20261102/run.log (SHA-256 dec004499bc4362d10df5bf774a3dcbeb2373df663c1db0537c73b100971759f). Runner SHA-256 at this run: e340561e11c2f5f8634420aac730c8d5560f2bfde54535f1eab935f0ab87fcc5.

An earlier Parquet audit attempt is preserved at evidence/f4_pit_data_audit_20261102/parquet_audit_attempt01.json; the pinned image did not include optional pyarrow/fastparquet. CSV was used instead without installing extra packages.

## Remaining acceptance gates

This data resolves a usable, hash-pinned source for an internal historical PIT membership/price-join test. It does not supply contemporaneously archived Lumo daily forecasts, does not independently certify CSI membership or corporate-action lineage, and does not make the default Qlib label match the product's C[t+h]/C[t]-1 target. The Alpha158 run therefore remains retrospective and target-offset exploratory evidence. Full F4 acceptance requires a target-aligned Qlib run at the platform's exact 1/2/3-session origins, matching mature labels, independent source/adjustment review, and either genuine frozen Lumo daily forecast snapshots or an explicit Qlib-only evaluation scope. The Qlib runner also needs a verified process shutdown path before unattended use.

The data source is useful for local F4 pipeline tests. It is not sufficient to claim Lumo forecast accuracy or complete C6.

## Target-aligned retrospective score join — 2026-11-02 update

The earlier note that horizons 2/3 had only label-availability checks is superseded by `C6_F4_PUBLIC_CSI300_HORIZON_EVAL_20261102.md`. The frozen retrospective P3 score file was joined to cumulative `normalized_adj_close[t+h]/normalized_adj_close[t]-1` outcomes at h=1,2,3. All 667 constituent CSVs were hash-checked against the full CSV manifest by the run; each horizon scored 2,200/2,200 requested rows across the same 22 dates. Relative direction rates were 57.45%, 59.05%, and 59.23%; mean daily Spearman ICs were 0.1478, 0.2075, and 0.2243. MAE remained worse than a zero-score baseline at all three horizons. This is retrospective score/data-path evidence, not contemporaneous forecast accuracy or F4 acceptance. See the horizon report for exact denominators, evidence SHA, methodological limits and remaining gates.


