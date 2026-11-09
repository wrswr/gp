# C6 F4 target-aligned Qlib horizon run — 2026-11-02

## Disposition

The Qlib candidate runner completed once in an isolated Linux Docker container and exited with code 0. A separate local post-run integrity check passed: 6,600 output rows total, exactly 2,200 rows for each 1/2/3-session horizon, 22 dates × 100 unique instruments per horizon, finite predictions/labels, no duplicate sample keys, and chronological train/validation/confirmation segments with a three-session purge. The output declares `exploratory_retrospective_not_formal_acceptance`.

This closes an executable, target-aligned Qlib research-runner check. It does **not** establish forecast skill or complete formal F4 acceptance. The evaluated Lumo values are retrospective same-row P3 score replays, not predictions archived at their historical origins. Only 22 confirmation sessions are available. A descriptive date-cluster bootstrap is included below; no significance test was performed. Public Qlib/CSI300 data lineage and corporate-action adjustment are not independently certified, and the CSI300 GitHub repository has no declared license. Keep all downloaded data and evidence outside product/runtime data; do not redistribute or productize it without rights review.

## Frozen execution evidence

- Development runner: `scripts/research_c6_f4_qlib_horizon_eval.py`, SHA-256 `21fa8e0f359d3d7a53d9333f0073c141563d03e61c7e24884efec6127ea62b43`.
- Input same-row P3 artifact: SHA-256 `876cb5b38fba90c203b924881f5295208385c366acd472c27aa7e6501cae8904`.
- Qlib source data: `joshuaxql/qlib_data`; archive SHA-256 `50d6fbb35634eb858f0e665e4811cbcbdcaccfba1d1e0084e8b7227deae17757`; dataset manifest SHA-256 `ec3c450ce17555a89cb657d3b80c5af12e196a75430864917b2cc63ae6965eba`; calendar SHA-256 `59e43c7ce35e33b6be70465d90280cf02787ff59a38152e4e77c8fbb8578abc2`.
- Runtime image: `pyqlib/qlib_image_stable:stable`, image ID `sha256:65b93976d81b03ecefe1f14e011b37bb957b5f8a2e55a44b9b61ff499f8830cd`, Qlib 0.9.5.
- Container: `14da2a49f8dc06e5f5e93060f9d5c1a500f3fb2501fe73159b80d39117e967cd`; isolated with `--network none`, read-only root and input mounts, bounded CPU/memory/PIDs. It exited successfully and was removed after evidence capture.
- Run log: isolated `lab_tmp/portfolio_c6_20261031/f4_qlib_horizon_20261102/run-03/run.log`, SHA-256 `80fa06fca4191cbdb76b37cf7c49cfa0dec9f19cd655178bb06bb3b07e8d5d8d`.
- Output JSON: isolated `lab_tmp/portfolio_c6_20261031/f4_qlib_horizon_20261102/run-03/qlib_horizon_eval.json`, SHA-256 `d6cb78ecbd60b5914a8a61004f67905afd665b52e308b63e187f622ca066b5b2`.
- The source was mounted read-only and the container made no trading, portfolio, production, or live-data calls.

The run logged a non-fatal MLflow warning because `/tmp` is not a Git worktree. Qlib initialization and all three fits completed; the warning did not change output or exit status.

## Exact temporal contract and sample

Labels were explicitly set to cumulative close-to-close returns from origin close: `Ref($close, -h)/$close - 1`, h=1,2,3 Qlib sessions. This replaces the Alpha158 default label, which is offset from t+1 to t+2 and did not match the platform target. Alpha158 features were loaded once; a separate LightGBM candidate was fitted for each label. The same frozen 2,200-row sample and three-session maximum purge were held fixed.

| Segment | Origin dates | Use |
|---|---|---|
| Train | 2018-01-01 to 2023-06-27 | Fit; all labels mature before validation |
| Validation | 2023-07-03 to 2023-12-26 | Early stopping; purged before confirmation |
| Confirmation | 2024-01-02 to 2024-01-31 | Untouched 22-session retrospective sample |
| Labels mature through | 2024-02-05 | Latest 3-session target completion |

Integrity postcheck output: `POSTCHECK_OK rows=6600 horizon_rows=2200x3 dates=22 rows_per_date=100 missing=0`, followed by `INTEGRITY_CHECK_OK`; it additionally checked unique row keys, finite output values, target names/formulas, and segment ordering.

## Results

Metrics are in Qlib cross-sectional z-score label space; directional accuracy compares the sign of the normalized score with the normalized realized return. These are not raw-return error or absolute market-direction metrics.

| Horizon | Rows | Qlib MAE (zero MAE) | Qlib RMSE (zero RMSE) | Qlib direction | Qlib mean daily Rank IC | Retrospective P3 direction | Retrospective P3 MAE |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1 session | 2,200/2,200 | 0.72879 (0.72869) | 0.97868 (0.98006) | 49.36% | -0.0292 | 57.45% | 0.97310 |
| 2 sessions | 2,200/2,200 | 0.75627 (0.75503) | 1.01244 (1.01288) | 48.77% | -0.0415 | 58.91% | 0.96713 |
| 3 sessions | 2,200/2,200 | 0.75682 (0.75564) | 0.99261 (0.99177) | 49.00% | -0.0689 | 59.41% | 0.95433 |

The Qlib candidate is near the zero-score baseline on MAE/RMSE and has negative daily Rank IC across these horizons. The P3 figures are historical same-row score replays, not archived forecasts; their higher relative-direction rates do not establish predictive accuracy. This small retrospective result is mixed/weak and should not be used as a product claim.

## Date-cluster uncertainty check

A separate postprocessor resampled whole confirmation dates (10,000 deterministic paired bootstrap draws; seed base 20261103) from the frozen 6,600-row output. The Qlib-versus-zero MAE/RMSE differences are compatible with zero at all three horizons, and Qlib Rank IC intervals include zero. With only 22 date clusters, these percentile intervals are descriptive and do not establish statistical power.

| Horizon | Qlib MAE 95% interval | Zero MAE 95% interval | Qlib − zero MAE difference 95% interval | Qlib Rank IC 95% interval |
|---|---:|---:|---:|---:|
| 1 session | 0.68378–0.77235 | 0.68384–0.77233 | -0.00219–0.00275 | -0.11968–0.05509 |
| 2 sessions | 0.72440–0.78598 | 0.72301–0.78524 | -0.00108–0.00347 | -0.12193–0.03453 |
| 3 sessions | 0.72895–0.78192 | 0.72813–0.78053 | -0.00005–0.00239 | -0.15431–0.01376 |

- Postprocessor: `scripts/research_c6_f4_horizon_uncertainty.py`, SHA-256 `ee5eb0cc03be627b0fe79ff6959e979b607f233dd2ac9e4c839b73beacb37a9f`.
- Bootstrap evidence: isolated `lab_tmp/portfolio_c6_20261031/f4_qlib_horizon_20261102/run-05/uncertainty.json`, SHA-256 `1b4dc02c824ade252a1b34ce47996c95b5cc4f3184372f8218a1de5d6c169692`.
- It reads only the successful run-03 JSON; no model fitting or market-data access occurs in the postprocessor. The host-side attempt failed before analysis because that Python environment lacks pandas; this is retained in run-04. The corrected postprocessor ran successfully in the approved Qlib Docker image with network disabled and read-only inputs in run-05.

## Time-period and point-in-time market-regime slices

The frozen 22 confirmation dates were also split into the first and last 11 sessions. A point-in-time regime proxy was derived from the sign of the preceding session's equal-weight close return across Qlib `csi300.txt` members active on each forecast date (7 up sessions; 15 down/flat sessions). The proxy uses no future return, but it is not an official CSI300 index series. These are post-hoc descriptive slices with small denominators; they are not separately powered confirmation tests.

| Horizon | First 11 Qlib Rank IC / MAE / direction | Last 11 Qlib Rank IC / MAE / direction |
|---|---|---|
| 1 session | 0.0127 / 0.7090 / 51.73% | -0.0711 / 0.7486 / 47.00% |
| 2 sessions | 0.0429 / 0.7330 / 52.09% | -0.1259 / 0.7796 / 45.45% |
| 3 sessions | 0.0441 / 0.7321 / 52.73% | -0.1819 / 0.7816 / 45.27% |

| Horizon | Prior-session regime | Dates / rows | Qlib Rank IC | Qlib MAE (zero MAE) | Qlib direction |
|---|---|---:|---:|---:|---:|
| 1 | Up | 7 / 700 | -0.1092 | 0.7597 (0.7565) | 45.29% |
| 1 | Down/flat | 15 / 1,500 | 0.0081 | 0.7144 (0.7157) | 51.27% |
| 2 | Up | 7 / 700 | -0.0158 | 0.7946 (0.7951) | 49.57% |
| 2 | Down/flat | 15 / 1,500 | -0.0535 | 0.7384 (0.7364) | 48.40% |
| 3 | Up | 7 / 700 | -0.0341 | 0.7932 (0.7916) | 45.29% |
| 3 | Down/flat | 15 / 1,500 | -0.0851 | 0.7399 (0.7389) | 50.73% |

The late-period Rank IC is negative for all horizons. The regime results are mixed and based on only seven up-regime dates; they do not establish regime-specific skill. The equal-weight constituent proxy and historical provider lineage remain unaudited as official market data.

- Slice runner: `scripts/research_c6_f4_qlib_regime_slices.py`, SHA-256 `9b3e9d87048a96830af47f513571cac4e118dd0aafb9b47901a787fc049ed7b9`.
- Slice evidence: isolated `lab_tmp/portfolio_c6_20261031/f4_qlib_horizon_20261102/run-10/regime_slices.json`, SHA-256 `9054b72a069b4ed80a0cf9fe63853b88ed5e2c2377a0f694a5f50425773c61c4`; `REGIME_SLICE_POSTCHECK_OK` verified the 22-date partition, period denominators, regime denominators and finite metrics.
- The earlier lookahead-only diagnostic in run-08 and trailing-20-day empty-regime diagnostic in run-09 are retained with supersession notes; neither is used for these results.

## Preserved failures and remaining gates

- `run-01` failed in the wrapper before fitting because it dropped Qlib's feature/label MultiIndex groups (`KeyError: 'feature'`). The full failure log and summary remain in isolated `run-01`.
- An initial ad-hoc smoke command failed due to command quoting; the failure note is preserved in `run-01`. A corrected tiny no-network smoke test passed in `run-02`.
- The first bootstrap attempt failed at a zero-score direction statistic, which is mathematically undefined; this script bug was corrected and the failure is retained in `run-04`. The corrected bootstrap completed in `run-05`.
- `run-03` is the single successful full execution. No training rerun was needed after its integrity checks.
- Full F4 acceptance remains open until forecast-origin inputs are independently reconciled to PIT/adjustment lineage and a longer pre-registered confirmation set is evaluated. This 22-date retrospective replay and date-cluster interval cannot substitute for that evidence.

