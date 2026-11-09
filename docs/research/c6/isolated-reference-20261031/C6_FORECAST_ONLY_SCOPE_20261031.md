# C6 scope decision: judgment and forecasting only — 2026-10-31

## Product priority

Lumo's current product priority is market judgment and forecasts. Quantitative
portfolio construction, order generation, simulated execution, and live trading
are deferred. Qlib is a research/workflow dependency to borrow selectively, not
a mandate to expose Qlib's trading features in Lumo.

## Borrow from Qlib

Use only the research components that strengthen forecasts:

1. **Data and feature preparation:** explicit handlers/processors, feature
   versions, as-of/available timestamps, missing-value reasons, and repeatable
   transformations. Reuse Lumo's registered factor definitions rather than
   making an untracked parallel feature set.
2. **Forecast datasets:** explicit security universe, prediction horizon,
   target/label definition, and time-ordered train/validation/confirmation
   segments. Purge overlapping labels and keep the final confirmation period
   untouched.
3. **Model workflow and experiment records:** versioned configuration, source
   and input hashes, parameters, seeds, outputs, failures, and reproducible
   run receipts. Qlib execution remains isolated and opt-in.
4. **Forecast evaluation:** report complete requested/available/missing
   denominators; horizon-appropriate IC/RankIC, directional and error metrics,
   calibration/interval coverage, uncertainty, and per-regime results. Compare
   against Lumo's frozen baselines without promoting development-set results.
5. **Explainability:** show only model-supported explanations whose
   contributions reconstruct the model output; a factor rank or correlation is
   not a causal explanation.

## Explicitly deferred

Do not implement or claim as part of this scope: portfolio optimization,
Top-K/Drop trading strategies, target-position generation, order/execution
simulation, account management, transaction generation, or live trading.
Backtest fields that simulate fills/costs are deferred with the trading scope.
Forecast-only statistical evaluation remains in scope; it must not be
described as trading or net strategy return.

## Fit to current Lumo modules

| Forecast concern | Existing Lumo component | Current status/constraint |
|---|---|---|
| Registered features | `analysis/factors/registry.py`, `analysis/factors/daily.py` | Reuse the versioned daily schema; no invented factor aliases. |
| Batch provenance and PIT validation | `research/qlib_adapter.py` | Frozen input adapter; validates a batch, but does not train or predict. |
| Isolated workflow | `research/qlib_runner.py` | Fail-closed runner; real Qlib execution is not implemented/verified. |
| Model promotion/lifecycle | `research/model_lifecycle.py` | Evidence-gated lifecycle; preserve its freeze/review requirements. |
| Forecast serving | `analysis/daily_forecast_service.py` | Existing Lumo forecast path; integration must preserve its user-facing contract. |
| Forecast intervals | `research/interval_calibrator.py` | Requires mature, matching residual evidence; otherwise remain uncalibrated. |
| Model explanations | `research/explanation_adapter.py`, `analysis/prediction_explanations.py` | Accept model-supported contributions only; ranking scores are not explanations. |

The C6 factor-rank candidate remains a research-only intermediate. It is not a
forecast, probability, recommendation, or user-visible prediction until a
separate model/forecast contract and evidence validate that interpretation.

## Completion gates

1. Freeze point-in-time historical inputs, universe membership, calendar,
   adjustments, targets, horizons, and data availability semantics.
2. Connect a forecast-only Qlib workflow inside the isolated Docker environment
   without adding portfolio strategy or execution modules.
3. Reproduce a baseline and candidate forecasts with complete provenance and
   original denominators; preserve failed runs.
4. Evaluate on purged chronological splits and a frozen untouched confirmation
   interval; report predictive metrics, calibration and coverage, regime
   slices, and limitations.
5. Independently review the run manifest, source/data hashes, metrics, and
   user-facing wording. Keep effectiveness `not_confirmed` until this evidence
   exists.

## Current state

The isolated C6 trend/multifactor rank builder, local CLI, and Skill wrapper
have synthetic contract coverage (5/5); the CLI smoke input is synthetic. No
real Qlib training, prediction, or effect evaluation has been performed. The
strategy/trading portions of the earlier Qlib gap queue are deferred under this
decision; the forecast-only gates above remain open.
