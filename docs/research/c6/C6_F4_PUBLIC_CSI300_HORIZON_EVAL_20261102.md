# F4 public CSI300 horizon reconciliation — 2026-11-02

## Result and disposition

Ran a target-aligned retrospective join of the frozen same-row P3 score artifact against the hash-pinned public CSI300 price archive. The horizon contract is cumulative close-to-close return `normalized_adj_close[t+h] / normalized_adj_close[t] - 1`, for h=1,2,3 CSI300 index sessions. The 2,200 input rows and deterministic 100-row/session sample were held fixed across horizons.

This verifies a local data-to-label path and produces exploratory retrospective metrics. **It does not pass full F4 acceptance**: these scores are retrospective replays, not forecasts archived at the historical origin; the sample covers only 22 sessions; the public source reconstructs membership/prices and its corporate-action lineage is not independently certified; and the source repository has no declared license. Keep the dataset outside product/runtime data and do not redistribute or productize it without rights review.

## Sample and exact denominators

- Frozen score artifact: `C6_F4_QLIB_LUMO_P3_SAME_ROWS_20261102.json`, SHA-256 `876cb5b38fba90c203b924881f5295208385c366acd472c27aa7e6501cae8904`.
- Public input: `AndyLongest/HistoricalIndexPrices`, commit `bdb5c01084b314a94edfad155547d9373d0d8191`; full CSV manifest SHA-256 `2f9434c263e14a522c83dee094ba8d4708052fb528502efc5bca6ec4b75dfd0f`.
- Runner: `scripts/research_c6_f4_public_prices_eval.py`, SHA-256 `3fed4af711a86b823d32fe6e7e2e9e8971aee32fa48f2e2620ae55ee38cd77e8`.
- Runtime: local Qlib 0.9.5 image `pyqlib/qlib_image_stable:stable`, image ID `sha256:65b93976d81b03ecefe1f14e011b37bb957b5f8a2e55a44b9b61ff499f8830cd`; Docker network disabled, price and forecast inputs mounted read-only, container root read-only, 2 CPU / 3 GiB / 64 PID limits.
- Full archive manifest SHA-256: `73830c35ce52cd852188a566202be70573519e1e6a2eaf69523013320f8dde53`.
- Requested denominator: 2,200 rows, 22 dates, exactly 100 selected rows per date; missing point-in-time as-of prices: 0.
- Mature and scored: **2,200 / 2,200 at each of h=1, h=2, h=3**; missing/immature rows: 0 at every horizon.
- Post-run invariant check: `POSTCHECK_OK rows=2200 horizons=3 missing_asof=0 missing_mature=0`.
- The successful runner verified all **667 / 667 CSV hashes** against the frozen CSV manifest before reading prices.
- Evidence JSON: isolated `lab_tmp/portfolio_c6_20261031/f4_public_prices_20261102/run-03/public_csi300_f4_eval.json`, SHA-256 `9e6fa29aa169e5aa267ce32cd65ef9fc069633b428bcbcd3521fc6cde9e8c4db9`.

## Exploratory metrics

Forecast scores and realized cross-sectional labels are both compared in daily population-z-score space. Directional accuracy means predicting whether a selected security's cumulative return is above/below the source's date-level cross-sectional mean. It is **not** absolute market up/down direction.

| Horizon | Rows | Direction vs cross-sectional mean | Mean daily Spearman IC | MAE (z) | Zero-score baseline MAE (z) | RMSE (z) |
|---|---:|---:|---:|---:|---:|---:|
| 1 session | 2,200/2,200 | 57.45% | 0.1478 | 0.9737 | 0.7300 | 1.3004 |
| 2 sessions | 2,200/2,200 | 59.05% | 0.2075 | 0.9676 | 0.7561 | 1.2924 |
| 3 sessions | 2,200/2,200 | 59.23% | 0.2243 | 0.9548 | 0.7568 | 1.2646 |

The score has positive relative-rank and sign diagnostics on this small retrospective sample, while z-score MAE/RMSE are worse than the zero-score baseline for every horizon. These mixed results are not statistically conclusive; the model was not a contemporaneously captured forecast and the current code may encode later knowledge. Do not interpret the directional values as out-of-sample product accuracy.

## Failed attempt retained

Attempt `run-01` failed before writing output with `KeyError: 'lumo_p3_b1_prediction_z'`. The actual frozen input key is `lumo_b1_prediction_z`. Failure record SHA-256: `290af304227971c8444a2f17823abe9aafbbffe4f34dfcbe31f4b3644c30b34e`. Corrected runner now reads the exact frozen schema; successful evidence is in the separate `run-02` directory.

## Acceptance gates still open

1. Obtain or generate genuine frozen daily Lumo forecasts for the historical origins, or have the owner explicitly narrow acceptance to a Qlib-only retrospective dataset/runner check. Do not relabel same-day replays as archived forecasts.
2. Independently certify source PIT membership, adjusted-price and corporate-action lineage; the GitHub README describes reconstructed data and the repository API declares no license.
3. Define pre-registered horizon metrics, baselines and untouched chronological confirmation periods with uncertainty estimates; 22 sessions are insufficient for a robust performance claim.
4. Resolve the Qlib evaluator's unattended shutdown behavior before scheduling it as automation. The target-aligned CSV reconciliation itself exits successfully.

No production database, supplier, live service, collection job, or trading/portfolio path was used.
