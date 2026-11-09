# C6 prospective forecast dataset contract — draft 2026-10-31

Status: schema v1 frozen for local forecast-research contract development, as
recorded in `C6_F2_SCHEMA_FREEZE_RECORD_20261031.md`. The validator remains an
unintegrated in-memory component. A source-hashed UI/API/target crosswalk has
passed independent read-only review. This freeze is not approval of any real
dataset, provider, Qlib run, forecast result, or rollout: authoritative PIT
universe, calendar, adjusted-price/corporate-action, and availability
provenance remain unverified and are required before F3/F4 consume real data.
This contract defines forecast research only; it does not create trading
actions.

## 1. Forecast task

- Target version: `close-session-return-v1`.
- Target for horizon `h`: `C[t+h] / C[t] - 1`, matching Lumo's existing
  `close-session-return-v1` definition. `C` is the close series under the
  exact `price_adjustment` declared and hashed in the manifest. Both endpoints,
  feature source, and actual-label source must use that same adjustment basis;
  the contract does not silently assume raw, qfq, or hfq prices.
- Candidate horizons: 1, 2, and 3 exchange sessions, matching Lumo's current
  daily forecast contract.
- Output meaning: a model estimate of a future return over the stated horizon.
  It is not a buy/sell instruction, probability, account allocation, or order.
- The user-facing target/horizon must remain identical to the audited Lumo
  contract; changing it requires a new target version and review.

## 2. Immutable run manifest

Every run must provide these fields before feature rows are read:

| Field | Requirement |
|---|---|
| `schema_version` | `lumo-c6-prospective-forecast-v1` |
| `run_id`, `task_id` | Unique, non-reused identifiers |
| `dataset_kind` | `development`, `validation`, or `confirmation` |
| `target_definition_version` | Exact target version above |
| `horizons_sessions` | Non-empty subset of `[1,2,3]` |
| `decision_cutoff` | Timezone-aware upper bound for all sample prediction cutoffs |
| `validation_fit_cutoff_at`, `confirmation_model_frozen_at`, `dataset_as_of` | Timezone-aware chronology for training labels, frozen confirmation predictions, and label evaluation |
| `prediction_origin` | `prospective_at_cutoff`; retrospective rows cannot satisfy this value |
| `universe_id`, `universe_as_of`, `universe_sha256` | Frozen point-in-time membership records and provenance; recompute the hash from the canonical membership list |
| `requested_securities`, `requested_sessions` | Security ID/session unions of the complete pre-screen candidate request frame, with ordered exchange sessions |
| `candidate_security_sessions`, `candidate_frame_sha256` | Explicit pre-screen security-session request frame and its canonical hash |
| `requested_security_sessions` | Exact membership records: security ID, prediction session, membership availability timestamp, source reference, and source SHA-256; no current-universe cross product |
| `excluded_security_sessions` | Explicit partition of candidates that are not forecast rows, with a fixed exclusion reason and source reference/hash; no silent drops |
| `calendar_ref`, `calendar_sha256` | Versioned exchange session calendar and hash |
| `bar_source_ref`, `bar_source_sha256`, `price_adjustment`, `adjustment_definition_sha256` | Auditable daily close source and exact canonical basis (`raw`, `qfq`, or `hfq`) plus transformation-definition hash |
| `feature_schema_version`, `feature_sha256`, `registered_feature_ids` | Exact registered feature contract, feature ID set, and code/data hash |
| `target_source_ref`, `target_sha256` | Actual target source and hash; scoring labels isolated from model features |
| `splits` | Strictly ordered `train`, `validation`, and `confirmation` intervals |
| `purge_sessions` | At least the maximum scored horizon (3 sessions) at each label-overlap boundary unless a stricter label-end calculation requires more |
| `seed`, `model_config_sha256`, `dependency_lock_sha256` | Frozen reproducibility inputs |
| `parameter_budget`, `run_budget` | Finite limits; confirmation set must not be used to choose parameters |

The manifest hash binds every run artifact. Each requested prediction session
must appear in the hashed calendar with its exact timezone-aware decision
cutoff; every row must use that exact session cutoff. A horizon's
`label_end_session` must equal the h-th subsequent session in the frozen
calendar. Split intervals are non-overlapping
and strictly ordered. `validation_fit_cutoff_at` must precede
`confirmation_model_frozen_at`, which must not exceed `dataset_as_of`. The
canonical `universe_sha256` must equal the hash of the exact ordered
`requested_security_sessions` list; `candidate_frame_sha256` binds the complete
candidate request frame, and each candidate must be partitioned as a member or
an exclusion. Duplicate keys, nonfinite numbers,
unknown schema/model features, unrecognized target versions, missing hashes, or
unbounded parameter/run budgets reject the run.

## 3. Full sample denominator and row states

The pre-screen candidate denominator is the explicit
`candidate_security_sessions` request frame crossed with requested horizons.
Each candidate security-session appears exactly once in either the PIT
membership list (`requested_security_sessions`) or the explicit
`excluded_security_sessions` ledger. The validator rejects missing, duplicate,
or overlapping partition entries and reports candidate, requested-member, and
excluded horizon-slot counts with a conservation check. The forecast-row
denominator is the PIT membership list crossed with horizons. Do not form a
Cartesian product from today's security list: the universe can change by
session. Every requested member slot remains in forecast rows, including
absent or invalid data. Excluded candidates remain in the separate ledger, not
silently dropped or treated as forecast samples. Each requested slot is exactly one of:

- `eligible`: required features were known by the cutoff and the row is in the
  requested split;
- `missing`: requested evidence is absent;
- `coverage_missing`: the point-in-time universe says the security was covered,
  but the required source evidence is absent;
- `suspended`: a verified exchange-status record says the security was
  suspended on that session;
- `delisted`: a verified delisting event prevents resolution of the requested
  target horizon; retain the slot and its event provenance;
- `invalid`: malformed, conflicting, wrong-version, or unverified evidence;
- `purged`: the target interval overlaps a later split boundary;
- `immature`: a label is not yet fully resolved/received for evaluation.
- `late`: a label matured by the dataset as-of time but arrived after the fit
  cutoff for its split, so it is retained but unusable for that fit.

For each slot preserve security, prediction session, split, horizon, a
per-feature `available_at` map, membership-availability timestamp, label-end
session, label-received timestamp, state, stable reason code, source references,
adjustment basis, and row hash. Counts must sum exactly to requested slots for
each split, horizon, and overall. Never silently drop a security or replace
historical membership with today's constituents. `not_in_universe` is not a
sample state because such a pair was never requested; it belongs in the
separate exclusion ledger.

## 4. Point-in-time and label isolation rules

1. Every feature's individual `available_at` and source receipt time, and the
   membership record's `membership_available_at`, must be no later than that
   sample's prediction cutoff. A date label alone is insufficient to prove
   availability.
2. Universe membership, corporate-action adjustments, and exchange status must
   be those knowable at the decision cutoff, not current revised values.
3. A training label is usable only if its `label_end_session` and
   `label_received_at` are both no later than that model fit's training cutoff.
   This draft uses `validation_fit_cutoff_at` for train labels and
   `confirmation_model_frozen_at` for validation labels. Confirmation labels
   are held for post-prediction evaluation. Labels that arrive later are
   retained with `late`/unusable state; they are not backdated.
4. No validation or confirmation target value can enter feature transforms,
   normalization statistics, model fitting, feature selection, or parameter
   choice. Confirmation labels are joined only after the model/configuration is
   frozen.
5. Purge is calculated from each sample's label-end session and the next split
   start, not solely from a hard-coded row count. `purge_sessions >= 3` is the
   conservative minimum for the supported maximum horizon.
6. The dataset uses Lumo's registered factor definitions. Any normalization,
   winsorization, industry/size residualization, or missing-value imputation
   must be separately versioned, fit on training data only, and recorded; no
   such preprocessing is silently assumed by this contract.

## 5. Forecast output and evaluation

Output per requested security/date/horizon: model/config hash, cutoff, point
estimate in decimal-return units, output availability, and uncertainty/calibration
state. For the initial forecast-only increment, interval bounds are always
absent and the state is `uncalibrated`; the existing calibrator has no reviewed
mapping for the full target-adjustment identity. A separately reviewed adapter
may enable intervals only after matching mature residuals, target, horizon,
price basis, and output unit are proven identical.

The initial increment does not emit model explanations. The existing additive
explanation adapter is not populated from factor ranks or correlations. A
separate mapping is required from immutable model contributions, feature-schema
hash, prediction horizon, and target/adjustment identity before explanation
records can be shown.

Required reporting: requested/eligible/missing/coverage-missing/suspended/
delisted/invalid/purged/immature/late-label denominators; MAE/RMSE and directional accuracy for return targets; IC/RankIC
when cross-sectional ranking is evaluated; horizon, period, and market-regime
slices; calibration/interval coverage only when supported by mature residuals;
and a frozen naive baseline comparison. Reports must retain uncertainty and
must not characterize any metric as trading return or strategy profitability.

## 6. Qlib boundary

The frozen P6 `research/qlib_adapter.py` is retrospective and cannot implement
this contract unchanged. A future, separately reviewed implementation may map
this manifest into Qlib DataHandler/Dataset/model/recorder components, but must
not import portfolio strategy, exchange, account, or order-execution modules.
The model runner must enforce Docker CPU, memory, wall-time, filesystem, and
network limits before execution; otherwise it remains blocked. Every run uses
read-only source/data mounts and a new lab-only output directory.

## 7. Draft validator implementation

`research/c6_prospective_forecast_contract.py` is an implemented but
unintegrated draft validator. Its focused local `unittest` suite currently
passes 24/24 synthetic cases. It checks strict metadata, canonical hashes,
candidate-to-member/exclusion partition and denominator conservation,
point-in-time membership provenance, forecast-row denominator completeness,
missing/invalid/immature retention, per-feature availability,
price-adjustment consistency, target maturity, split purging, and a
receipt-ordering gate for confirmation-label joins. It does not inspect training code;
therefore its confirmation receipt check does not alone prove that the runner
kept confirmation labels outside fitting or parameter selection. The runner
must enforce and test that isolation separately before any forecast run.
It also cannot prove that a self-consistent requested membership list contains
every member from the authoritative historical-universe source. That requires
independent source reconciliation/attestation on an approved PIT export.

## 8. Acceptance tests before any real run

Synthetic F2 validator tests must prove: future-feature rejection; membership
availability cutoff enforcement and source-reference shape; target-label
boundary purging; label maturity accounting; full candidate and forecast-row
denominator retention; missing/invalid/immature state retention; deterministic
hashes; and duplicated/malformed input rejection. Resource-limit fail-closed
behavior, confirmation-label isolation at execution, and absence of
portfolio/order artifacts must be tested at the runner boundary in F3; the
in-memory F2 validator cannot establish them. These prove software contracts
only. Real forecast effectiveness still requires a separate
untouched, mature, audited point-in-time confirmation interval.

## 9. Unresolved before F2 can be frozen

- Independent review of this contract and comparison to the full existing
  Lumo forecast UI/API contract.
- Confirm the exact target/horizon and adjustment mapping against the
  user-facing product and label-generation path. The candidate matches the
  current `close-session-return-v1` naming and formula, but the real
  label-generation path has not been verified against source data. A semantic
  change requires a new target-definition version.
- Provide an independently reconciled or attested historical membership
  source; a self-declared hash only proves consistency of the supplied list.
- Interval calibration and model explanations are intentionally disabled in
  this first contract revision. A future feature-enablement change must define
  and review mappings to the existing calibrator/explanation schemas; until
  then intervals remain absent/`uncalibrated` and explanations are not
  fabricated from ranks.
- Separate implementation card/ownership for any prospective adapter/runner;
  do not alter the frozen P6 source in this draft.
- At F3, add and independently review explicit runner-boundary tests for
  resource limits, absence of portfolio/order artifacts, and end-to-end
  confirmation-label isolation before any Qlib run.

These contract-freeze items are separate from the real-data execution gate.
Before F3/F4, an approved non-production export must be independently
reconciled to its PIT membership/calendar/price/feature/label sources and have
provenance and data-use terms. F1 did not inspect `data/lumo_data.sqlite`.
