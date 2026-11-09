# C6 forecast-only execution plan — 2026-10-31

## Goal and scope

Build a reproducible, evidence-gated forecasting workflow that improves Lumo's
market judgment and forecasts. Borrow Qlib's data-handler/dataset, time-split,
model workflow, experiment-recording, and forecast-evaluation ideas.

Out of scope: stock-picking as an order instruction, portfolio optimization,
account allocation, order generation, execution simulation, and live trading.
Forecast metrics are not trading returns. The existing C6 cross-sectional rank
builder is research-only and is not a user-facing forecast.

## Recommended first prediction task

Start with the existing Lumo forecast contract and audit its actual target and
user-facing horizon. If no documented forecast target already governs the
page, use **next 1, 2, and 3 trading-session close-to-close return/direction**
as a research candidate because those horizons are already representable in
the frozen P6 adapter. Do not interpret the output as a buy/sell instruction.
Emit a point estimate only when calibrated evidence supports it; otherwise
show an uncalibrated estimate/status and its limitations. Emit prediction
intervals only when matching mature residuals pass the existing calibrator.

## Ordered work packages

### F1 — Forecast/data readiness audit (start here; read-only)

- Inventory the actual Lumo forecast target, horizons, feature path, data
  sources, available-at semantics, missing-data behavior, and UI response.
- Compare `analysis/factors/registry.py`, `analysis/factors/daily.py`,
  `analysis/daily_forecast_service.py`, `research/model_lifecycle.py`,
  `research/qlib_adapter.py`, `research/qlib_runner.py`,
  `research/interval_calibrator.py`, and `research/explanation_adapter.py`.
- Record which components can be reused, which are merely synthetic/fail-closed,
  and the exact missing evidence. Do not fetch data or alter forecast services.
- Deliver a hashed inventory and a machine-readable data readiness matrix.

**Exit:** one unambiguous forecast target/horizon contract; source, time,
universe, adjustment, and label provenance mapped; all missing gates listed.

### F2 — Freeze a point-in-time forecast dataset contract

- Define full requested universe/date denominator, exchange calendar, corporate
  action/adjustment rules, suspension/missing states, currency and units.
- Require `available_at`/`received_at`, prediction origin, target interval,
  label maturity and label-end date. No feature may become available after the
  prediction cutoff.
- Freeze chronological train/validation/confirmation windows before viewing
  confirmation metrics. Purge overlapping target intervals by label end.
- Reuse registered Lumo factors and schemas; do not silently invent weights or
  treat rank/score as a probability.

**Exit:** deterministic manifest and validator; tests preserve all requested,
available, missing, invalid, immature, and excluded denominators and reject
future information, duplicate keys/rows, wrong versions, and split leakage.

### F3 — Forecast-only Qlib workflow in isolated Docker

- Pin the Qlib image/version, dependency lock, model config, random seeds, and
  resource limits. Mount source and approved data read-only; write each run to
  a fresh isolated directory. Disable network access during execution.
- Adapt only forecast features: data handlers/processors, dataset segments,
  model fit/inference, and experiment records. Do not load Qlib portfolio
  strategy, exchange, account, or execution modules.
- Keep the current P6 fail-closed runner frozen until a separate implementation
  card, source review, exact denominator, and one-use run approval are prepared.

**Exit:** deterministic synthetic forecast run with hashed config, inputs,
predictions, logs, and receipt; no trade/portfolio artifacts; failures retain
their original run evidence.

#### F3 sequencing clarification — draft, not execution authorization

Use this order to satisfy both the synthetic F3 exit and the real-data-first
runner gate in the Linux preflight design:

1. **Intake and approval to stage:** the data owner supplies the licensed,
   immutable, non-production bundle, manifest, and aggregate counts. Obtain
   read-only scope approval before placing the bundle in the isolated research
   root. Do not copy credentials, production database contents, or user data.
2. **Independent data reconciliation:** verify source authority, license,
   historical PIT membership and exclusions, calendar/status, adjustment and
   corporate actions, feature availability, mature labels, chronological
   splits, and all denominators. If any required evidence is missing or
   unreconciled, stop before runner implementation.
3. **Runner implementation and review:** only after the real-data bundle has
   passed the independent intake gate, use a separate forecast-only
   implementation card. Independently review the runner, entrypoint, dependency
   lock, config, output schema, resource enforcement, and confirmation-label
   isolation. This gate permits implementation; it is not run approval.
4. **Read-only preflight:** verify the exact immutable image digest is already
   available locally, plus architecture, network-none capability, non-root
   identity, read-only source/data mounts, fresh output root, and hard resource
   limits. Do not start a container during preflight. Do not pull or install an
   image or dependency. If the pinned image is absent, fail closed.
5. **Synthetic F3 exit:** after runner review, run the F3 exit with synthetic
   fixtures only; do not mount or read the real-data bundle during this run.
   Obtain a separate valid Ed25519 one-use approval before container start,
   bound to this synthetic run ID and exact source/fixture/image/command/limit/
   output hashes and expiry. Run one serial job.
6. **Real-data F3 run, if separately approved:** perform a new preflight and
   obtain a different one-use approval bound to the real bundle and exact run.
   Never reuse the synthetic-run approval.
7. **Failure handling:** retain all evidence; a failed run consumes its
   approval. Diagnose the failure before seeking a new approval and run ID.

At this writing, the real-data bundle, runner implementation, independent
runner review, and one-use run approval are absent; F3 execution remains
unapproved and not started. This clarification is a draft only. It neither
freezes the plan nor authorizes data intake, container execution, or a real-data
run. Any proposal to implement the runner before the verified bundle requires
a formally reviewed amendment to the preflight design.

### F4 — Forecast quality evaluation (not trading evaluation)

- Compare a frozen simple forecast baseline, the existing Lumo forecast, and
  the Qlib candidate on identical point-in-time samples and horizons.
- Report sample/date denominators and missing/immature labels; MAE/RMSE or
  other target-appropriate errors, directional accuracy, and IC/RankIC where
  cross-sectional ranking is relevant.
- Check calibration and interval coverage only when enough mature, matching
  residuals exist. Slice metrics by horizon, time period, and market regime;
  include uncertainty and limitations.
- Do not report turnover, simulated fills, portfolio P&L, or net trading return
  as C6 acceptance metrics.

**Exit:** untouched confirmation results independently reproducible from
frozen hashes and original denominators. Improvement is not required to pass;
evidence quality and correct disclosure are required. If data are insufficient,
status remains `not_confirmed`.

### F5 — Review and product integration

- Independently review data lineage, split/purge logic, model artifacts,
  metrics, calibration status, explanation provenance, and failure recovery.
- Only after review, connect a forecast-only result to the existing Lumo
  forecast service/UI. Preserve the current API contract and clearly label
  horizon, as-of time, estimate/interval status, missing-data status, and
  explanation limitations.
- Keep model and forecast rollout separately gated; no automatic order path.

**Exit:** browser/API acceptance for the forecast view and an evidence-backed
release note; otherwise keep the result research-only.

## Required data/evidence before real effect evaluation

For each security/session: historical point-in-time universe membership,
adjusted OHLCV and corporate actions, exchange calendar, suspension/status,
feature values and source hashes, their availability/receipt timestamps,
forecast origin, target close/return and label-end/received timestamps, plus
data-use terms. Freeze an untouched chronological confirmation interval. If a
required field is unavailable, report the exact field and denominator impact;
never backfill with current constituents or synthetic data and call it real.

## Environment and approval gates

- No new host installation is needed for source/data-contract review or the
  focused synthetic validator tests. The current host Python runtime ran the
  24-test `unittest` suite; `pytest` is not installed in this host environment.
- Real Qlib execution uses the isolated Linux Docker environment only after F1
  and F2 close, a pinned image and data manifest are reviewed, and an exact
  one-use execution approval is signed. Docker execution itself does not prove
  forecast effectiveness.
- No provider access, production database access, real service startup, or
  deployment is included in this plan.

## Current disposition

- Local C6 rank-candidate/CLI/Skill increment: implemented; 5/5 synthetic
  contract tests pass and the synthetic CLI smoke run is recorded.
- F1 source/artifact readiness audit: complete. It found no verified historical
  PIT universe/calendar/adjusted-price/label export; real data readiness remains
  unproven. The production SQLite database was not read.
- F2 prospective dataset contract: schema v1 and its unintegrated in-memory
  validator are frozen as a local research-contract baseline. The focused
  local synthetic validator suite passes
  24/24 `unittest` cases, including exact partition and conservation of the
  pre-screen candidate frame into requested PIT members and explicit exclusions,
  plus retained missing, invalid, and immature row states.
  This is not real-source completeness proof: source references are shape
  checked, and historical PIT membership still requires independent
  reconciliation. The latest contract/validator and source-hashed UI/API,
  target, horizons, and mature-label crosswalk received independent static
  review; the F2 schema freeze is recorded separately. This does not approve a
  real dataset. Authoritative PIT universe, exchange calendar, adjusted-price/
  corporate-action and availability provenance remain unverified gates before
  F3/F4 consume real data. Resource enforcement,
  execution-level confirmation isolation, and the no-trade-artifact boundary
  are F3 runner tests, not proven by this in-memory validator.
- F3 Qlib runner, F4 forecast-quality evaluation, and F5 product integration:
  execution not started. A read-only Linux Docker preflight design is recorded;
  the runner itself, concrete real-data manifest and one-use execution approval
  are still missing. Real Qlib execution, model training, and forecast
  effectiveness remain `not_confirmed`.
- A real-data evidence intake checklist now specifies the PIT universe,
  calendar/status, adjusted bars/actions, registered features, mature labels,
  chronological splits, terms and artifact hashes needed before F3/F4 can
  consume real inputs. No bundle has been received or verified.
- Quantitative trading implementation: deferred.
- C5 still has separate browser/provider business-integration evidence gates;
  it is not closed by this C6 plan.
