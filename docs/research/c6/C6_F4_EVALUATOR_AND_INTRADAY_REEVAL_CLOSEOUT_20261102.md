# C6 F4 evaluator and existing-forecast re-evaluation — 2026-11-02

## Disposition

The reusable forecast-quality evaluator, CLI, and tests are merged into the development tree `E:\lumo-trade` by hash-checked file copy. The development tree has no `.git` metadata, so this is a verified working-tree merge, not a Git commit. Focused tests pass in both the isolated worktree and development tree.

The only matching frozen local forecast artifact was re-evaluated: 2026-10-19 `five-minute-drift-v4`, 20 securities and 700 intraday snapshots, at 15/30/60-minute horizons. The recomputation passed denominator and rounded-MAE cross-checks against the stored summary.

**Scope boundary:** this closes the evaluator implementation and the available intraday artifact check. It does not complete full C6 F4 acceptance: these horizons are intraday rather than the planned 1/2/3-session daily targets, and the later same-row comparison is a retrospective P3 replay, not a contemporaneously archived Lumo daily forecast. No production accuracy claim is made.

## Recomputed findings

All errors are percentage points. Each horizon retains all 700 requested snapshots in its denominator; only explicitly matured/scored labels enter numeric error metrics. Zero-return baseline predicts 0.0% on each scored row.

| Horizon | Scored / requested | Coverage | Forecast MAE | Zero MAE | Forecast RMSE | Zero RMSE | Directional accuracy* |
|---|---:|---:|---:|---:|---:|---:|---:|
| 15 min | 298 / 700 | 42.57% | 0.4427 | 0.3100 | 0.5657 | 0.4245 | 39.51% (243 rows) |
| 30 min | 282 / 700 | 40.29% | 0.8278 | 0.4580 | 1.0346 | 0.6215 | 35.69% (255 rows) |
| 60 min | 223 / 700 | 31.86% | 1.5789 | 0.6569 | 1.8965 | 0.8793 | 24.77% (214 rows) |

* Directional accuracy is recomputed by comparing the sign of predicted and actual percentages, excluding exact-zero values. It is not the original stored `hit` field's definition.

On this single day/model/sample, the frozen zero-return baseline has lower MAE and RMSE at all three horizons. This is a negative exploratory result, not a statistical or out-of-sample conclusion. Low matured coverage and the one-day sample limit inference; uncertainty was not estimated.

## Verification

- Unit tests: **8/8 passed** in the isolated worktree and again in the development tree.
- CLI integration run: **700/700 requested snapshots preserved**; all 3 horizons matched stored requested denominators, scored denominators, and rounded MAE.
- CLI refuses to overwrite an existing output file; this behavior is covered by a test.
- Separate Qlib-layout data probe: 100/100 deterministic daily sample records parsed and mechanically produced 1/2/3-session close returns. That data probe was not joined to the intraday forecast results and is not a forecast-effect test.
- No provider, production database, live project service, or trading path was used for saved-snapshot evaluation. A later read-only, network-disabled Docker run is documented below.

Run the focused tests from `E:\lumo-trade`:

```powershell
python -m unittest -v tests.test_c6_forecast_quality_eval
```

Reproduce the analysis using a fresh output path (the CLI deliberately refuses to overwrite):

```powershell
python .\scripts\research_c6_forecast_quality_eval.py `
  --input .\runtime\results\intraday_forecast_walkforward_20261019.json `
  --output .\docs\research\c6\evidence\C6_F4_INTRADAY_REEVAL_NEW.json
```

## Hashes

- Evaluator `research/c6_forecast_quality_eval.py`: `85f17f7dd700626bca4214525f1456406ffbbcdc19df644e4eb0c4248060433c`
- Tests `tests/test_c6_forecast_quality_eval.py`: `2e1312508aa58928beabe9a53d0c8b92cf479accc9126c32546c9f2f04508825`
- CLI `scripts/research_c6_forecast_quality_eval.py`: `76edd7beb61b4155f388d449b9e818e294f90db34e82e4014eb83141771b687a`
- Input snapshots `runtime/results/intraday_forecast_walkforward_20261019.json`: `775d705f3dc61e92aae7d526952940d5f8360693424d2f3fabf33d8d2adb50f3`
- Final re-evaluation JSON `docs/research/c6/evidence/C6_F4_INTRADAY_REEVAL_20261102_02.json`: `d2d0bb661a84077fdb515d5900f99b8088f1804c927de72c0b38241464d546a3`

## Remaining full-F4 work

The C6 plan requires a frozen simple baseline, existing Lumo daily forecast, and Qlib candidate on identical point-in-time samples at 1/2/3-session horizons. The matching local Lumo artifact is intraday, while the downloaded Qlib archive has no Lumo daily snapshots. Its price adjustment/corporate-action and PIT availability lineage also remains partially reconciled. Therefore the daily comparison, source/label independent review, and full F4 acceptance remain open.

The next concrete experiment is to freeze a daily 1/2/3-session Qlib candidate prediction set on an untouched chronological confirmation interval and join it to mature labels without dropping requested/excluded candidates. It must be compared with a frozen baseline on the same rows. Existing-Lumo daily snapshots must be produced or the evaluation must explicitly remain a Qlib-only retrospective experiment; do not relabel the 2026-10-19 intraday artifact as a daily forecast. No more environment setup is needed for the evaluator tests; the Docker daemon issue only affects a future isolated containerized Qlib run.

## Qlib Alpha158 chronological experiment — 2026-11-02

A Linux Docker replay was run against the locally supplied public Qlib CN data, with the data mounted read-only, networking disabled, a read-only container root, and bounded CPU/memory/PID limits. The image was pinned by digest `sha256:65b93976d81b03ecefe1f14e011b37bb957b5f8a2e55a44b9b61ff499f8830cd`; it contains Qlib 0.9.5 (not the previously proposed 0.9.7).

- Training: 2018-01-01 through 2023-06-30; validation: 2023-07-01 through 2023-12-29; test: 2024-01-02 through 2024-01-31.
- Model: Qlib Alpha158 features + LightGBM, fixed seed 20261102; early stopping chose iteration 1.
- Test denominator: 6,600 aligned CSI300 instrument/date rows across 22 sessions. Deterministic sample selected exactly 100 rows per session (2,200 scored); 4,400 eligible rows were not selected by the seeded sample; 0 rows were unaligned/excluded.
- The handler applies cross-sectional `CSZScoreNorm` to the one-session forward label. On this normalized target, LightGBM MAE was 0.743168 versus 0.743085 for a zero-score baseline; directional accuracy was 52.14% on 2,200 rows. This is a weak, negative exploratory result; it does not establish statistical significance or expected performance.
- The complete 2,200-row prediction/label output is `lab_tmp/portfolio_c6_20261031/f4_qlib_model/out-20261102-04/qlib_alpha158_eval.json` in the isolated work root. SHA-256: `8d60a1ee0bfe4c90507c42579bec7c86a7442c3eb9e7fce3944d31bb6de0194d`. Runner SHA-256: `99c644c98d90d0f9c6b48a2601cc818978fd3cc14935e81a1da9d5e8202f4ec7`. Container log SHA-256: `e7fc04672915077cfd31550d53a36477014390959eccb53e8e993343c0904e90`.

### Limits and disposition

This does not complete F4 acceptance. The run is a retrospective Qlib-only forecast, not a contemporaneously archived Lumo daily forecast; the currently available Lumo forecast file is intraday and cannot be relabeled as daily. Qlib instrument/PIT membership and adjustment/corporate-action lineage are not independently certified. The installed image Qlib version is 0.9.5, so the run is not the proposed 0.9.7 pinned-lock image. The normalized-label metric is not a raw-return error metric. The model stopped at its first boosting iteration and performed only marginally worse than the zero baseline. No product forecast-quality claim is supported.

Two failed output-assembly attempts and one detected date/instrument index-order defect are preserved in isolated run folders `out-20261102-01` through `out-20261102-03`; only `out-20261102-04` has corrected date/instrument fields and passed post-run denominator checks. The two research-only scripts are now merged into `E:\lumo-trade\scripts`: `research_c6_f4_qlib_alpha158_eval.py` and `research_c6_f4_same_row_compare.py`. They are exploratory research tools, not product forecast features. Their SHA-256 values are `99c644c98d90d0f9c6b48a2601cc818978fd3cc14935e81a1da9d5e8202f4ec7` and `60992983ca2db6f9cbafe9bc93fc72f1e6804d5d9b065ab7e9b3e6c9e147b6c5`. The same-row comparator was rerun from the development copy; it reproduced the exact evidence JSON SHA-256 `876cb5b38fba90c203b924881f5295208385c366acd472c27aa7e6501cae8904`, and both scripts pass Python 3.11 compilation. The Qlib training run wrote the complete result JSON, but its idle joblib resource-tracker child kept the container alive after output; the specific test container was then stopped. This cleanup issue is recorded and must be addressed before treating the research runner as unattended automation. The reusable evaluator and daily Qlib probe/test code remain merged in `E:\lumo-trade` as previously recorded.



## Same-row retrospective Lumo P3 comparison — 2026-11-02

The frozen Qlib Alpha158 sample was replayed through the already merged `DailyForecastService` B1 implementation using the same 100 CSI300 instruments on each of the same 22 dates. P3 input consisted of the preceding 21 completed raw daily OHLC bars from the local Qlib package. For comparison with Qlib's `CSZScoreNorm` label, B1 raw forecasts were cross-sectionally z-scored over the complete same-day CSI300 eligible set using sample standard deviation, then scored on the exact selected rows.

- Requested and aligned: **2,200 / 2,200**; 22 dates × 100 each; no unaligned row. Complete date counts are in the evidence JSON.
- Qlib LightGBM: normalized-label MAE 0.743168, RMSE 1.015301, directional accuracy 52.14%.
- Lumo P3 B1 retrospective replay: normalized-label MAE 0.988808, RMSE 1.331872, directional accuracy 55.45%.
- Zero-score baseline: normalized-label MAE 0.743085, RMSE 1.015196, directional accuracy 51.32%.

The two models have different tradeoffs on this sample: P3 B1 has higher directional accuracy but materially worse normalized-label errors; Qlib is marginally worse than zero on MAE/RMSE and has only a small directional edge. The comparison is not statistically conclusive.

Evidence JSON: `lab_tmp/portfolio_c6_20261031/f4_qlib_model/lumo_p3_same_rows_20261102.json` (SHA-256 `876cb5b38fba90c203b924881f5295208385c366acd472c27aa7e6501cae8904`). Comparator SHA-256: `d1f5c2ebdc11e0b7ee7cd5fedd2cfae501b94cccf81028d7590412a6ea5a5a5d`.

This comparison still does not close F4 acceptance: forecasts are retrospective replays rather than contemporaneously archived daily predictions; the universe/history/adjustment lineage is not independently certified; only one month and the one-session Qlib model are covered; the Qlib image is 0.9.5 rather than the proposed 0.9.7; the model early-stopped at iteration 1. Keep the result exploratory and do not claim production accuracy.



## Data intake and target-offset correction — 2026-11-02

A hash-pinned GitHub CSI 300 historical membership/price set was added for internal join testing. Coverage and 2200/2200 sample membership/label joins are documented in C6_F4_GITHUB_CSI300_DATA_INTAKE_AND_RECONCILIATION_20261102.md and evidence/f4_pit_data_audit_20261102/csv_pit_reconciliation_v2.json. The dataset is not product data and does not independently certify corporate-action lineage.

Historical clarification: at that stage the frozen Alpha158 default label was Ref($close, -2)/Ref($close, -1)-1, not the platform contract C[t+h]/C[t]-1. That earlier comparison was target-offset exploratory evidence. The later target-aligned run below explicitly overrides the label for h=1,2,3 and reruns the model; this prior statement is superseded for that new run.

The runner cleanup retry reproduced the prior Qlib result byte-for-byte (SHA-256 8d60a1ee0bfe4c90507c42579bec7c86a7442c3eb9e7fce3944d31bb6de0194d), but the container remained idle after output and was stopped by exact container ID. Unattended clean exit remains unresolved.


## Public CSI300 horizon join — 2026-11-02 correction

The earlier statement above that horizons 2/3 had only label-availability checks is superseded by the new target-aligned retrospective join in `C6_F4_PUBLIC_CSI300_HORIZON_EVAL_20261102.md`. Using the fixed 2,200-row, 22-session cohort and cumulative adjusted close returns `C[t+h]/C[t]-1`, the local Qlib Docker CSV evaluator scored 2,200/2,200 mature rows at each of h=1,2,3. It reported direction-vs-cross-sectional-mean rates of 57.45%, 59.05%, and 59.23%, respectively, with mean daily Spearman IC 0.1478, 0.2075, and 0.2243. Z-score MAE remained worse than a zero-score baseline at every horizon. These are retrospective same-row diagnostics only; they do not constitute contemporaneously archived Lumo forecast accuracy or full F4 acceptance.

The final integrity-checked runner SHA-256 is `3fed4af711a86b823d32fe6e7e2e9e8971aee32fa48f2e2620ae55ee38cd77e8`. Its run verifies all 667 CSV files against the frozen file manifest before evaluating. Final evidence JSON is isolated at `lab_tmp/portfolio_c6_20261031/f4_public_prices_20261102/run-03/public_csi300_f4_eval.json`, SHA-256 `9e6fa29aa169e5aa267ce32cd65ef9fc069633b428bcbcd3521fc6cde9e8c4db9`. The prior corrected run-02 output is retained unchanged. Full sample denominators, provenance and remaining gates are recorded in the horizon evaluation report.


## Qlib target-aligned multi-horizon run — additional evidence

The earlier Qlib run's cleanup and default-label-alignment limitations above are superseded for this bounded runner check by `C6_F4_QLIB_TARGET_ALIGNED_HORIZON_RUN_20261102.md`. The new development-tree runner explicitly evaluates `Ref($close, -h)/$close - 1` for h=1,2,3 and compares Qlib Alpha158/LightGBM, the frozen retrospective P3 same-row score, and zero baseline on the same 2,200 rows. The run completed in isolated Linux Docker and exited 0; post-run checks verified 6,600 rows, 2,200 per horizon, 22 dates × 100, no missing/immature rows, finite values, unique row keys and purged chronological segments.

The run remains exploratory. Qlib daily Rank IC is negative at all three horizons. A 10,000-draw paired date-cluster bootstrap over the 22 confirmation dates found that the Qlib-versus-zero MAE difference intervals include zero for all three horizons, as do Qlib Rank IC intervals. The input and output hashes and bootstrap method are in the target-aligned horizon report. This closes the target-aligned Qlib research-runner execution and its uncertainty check only; full F4 status remains `not_confirmed` pending independent forecast-origin/PIT/adjustment reconciliation and a longer pre-registered confirmation interval. No product accuracy claim is supported.

That same report now records descriptive time and market-regime slices from the frozen sample: the first/last 11 confirmation sessions and seven up versus fifteen down/flat prior-session CSI300 equal-weight return-proxy dates. Qlib's Rank IC changes from slightly positive in the first half to negative in the second half for each horizon. The regime slices are small and not separately powered; the market-state proxy is not an official index. The reproducible slice runner, isolated run output, and postcheck are hash-recorded there. These diagnostics do not change F4's `not_confirmed` status.


## Qlib target-aligned multi-horizon run — 2026-11-02

The earlier Qlib run's cleanup and default-label-alignment limitations above are superseded for this bounded runner check by `C6_F4_QLIB_TARGET_ALIGNED_HORIZON_RUN_20261102.md`. A new development-tree runner explicitly evaluates `Ref($close, -h)/$close - 1` for h=1,2,3, preserving the platform's `C[t+h]/C[t]-1` target, and compares Qlib Alpha158/LightGBM, the frozen retrospective P3 same-row score, and zero baseline on the same 2,200 rows. The run completed in isolated Linux Docker and exited 0; post-run checks verified 6,600 rows, 2,200 per horizon, 22 dates × 100, no missing/immature rows, finite values, unique row keys and purged chronological segments. Evidence, hashes, results and the failed wrapper attempt are recorded in the linked report. The earlier idle-child cleanup problem did not recur in this full run.

Historical note: the target-aligned runner had completed, but date-cluster uncertainty and time/regime slices had not yet been calculated. Those post-processing checks are recorded below; the need for genuine forecast-origin/PIT/adjustment reconciliation and a longer pre-registered confirmation interval remains.

## Requested-slot completeness hardening addendum — 2026-11-03

The evaluator now accepts an optional caller-declared `requested_slots` list of `(code, anchor_at)` keys. When present, it rejects duplicate requested keys and forecasts outside the requested schedule, keeps absent forecast snapshots in the requested denominator as `forecast_snapshot_missing`, and reports the missing count. Legacy records without the schedule remain supported but state that completeness is unknown (`requested_slot_contract_status=not_provided`, `missing_snapshot_count=null`). A caller-declared schedule is not authenticated provenance; this does not promote the evaluator output beyond `exploratory_metrics_only/not_confirmed/not_accepted`.

Focused result: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_forecast_quality_eval` — 14/14 passed. Four new cases cover omitted anchors, unexpected snapshots, duplicate requested slots, and legacy unknown completeness.

- Evaluator SHA-256: `146d7c9234c73842720d8614251d45222bbcd98dff9b1cf7b2c872dea72f598e`.
- Test SHA-256: `7c827be57d1cdb06c6813634c89672236aa23d2dda111b83145aab82a8b8ad89`.