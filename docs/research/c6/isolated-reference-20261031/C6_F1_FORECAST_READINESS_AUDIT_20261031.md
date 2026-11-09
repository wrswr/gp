# C6 F1 forecast/data readiness audit — 2026-10-31

## Scope and method

Read-only source and artifact inventory for the forecast-only C6 plan. No Qlib
runner, model, provider, service, or database was executed/read. The only
database observed by file metadata is `data/lumo_data.sqlite` (540,672 bytes,
mtime 2026-10-26 00:17:48); its schema and contents were deliberately not
inspected. Therefore no claim is made that it contains the PIT history or
mature labels needed by Qlib.

## Findings

### Existing Lumo forecast contract

- `analysis/daily_forecast_service.py` defines target version
  `close-session-return-v1`, return `C[t+h]/C[t]-1`, and horizons 1, 2, 3
  sessions. It accepts two local model identifiers: `zero-return-b0-v1` and
  `legacy-drift-b1-v1`. The latter's outer band is explicitly uncalibrated.
- The service is a deterministic calculation boundary over a supplied P1
  snapshot; it does not train a model or fetch data. Retrospective
  reconstruction is marked non-prospective. Calendar/target resolution can
  remain unconfirmed.
- `analysis/daily_forecast_service.py` SHA-256:
  `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`.

### Reusable forecast and evidence components

| Component | What exists | Readiness |
|---|---|---|
| Registered factors | `analysis/factors/registry.py` and `analysis/factors/daily.py`; six P0 daily factors | Reuse definitions; no evidence here that their historical PIT inputs are available. |
| Qlib input contract | `research/qlib_adapter.py`; daily-return and cross-section-rank tasks, horizons 1/2/3, source/universe/feature hashes, availability, label end, and chronological train/validation/confirmation splits | Frozen contract is explicitly `retrospective_reconstruction`; do not use unchanged for prospective forecasts. It validates/adapts historical rows but does not build historical facts. |
| Qlib runner | `research/qlib_runner.py` | Fail-closed. Source records Qlib absent in the host environment, model execution unimplemented, no prediction rows, and CPU/RSS/time limits unenforced. It cannot execute a forecast even if a package were present. |
| Model lifecycle | `research/model_lifecycle.py` | Requires confirmation evidence, mature real out-of-sample labels, complete label accounting, and effect evidence before a model can be validated. |
| Interval calibration | `research/interval_calibrator.py` | Requires matching mature residuals; unsupported estimates remain uncalibrated. |
| Explanations | `research/explanation_adapter.py` | Accepts model-produced additive contributions; ranks/correlations/prose cannot substitute for explanations. |
| Factor diagnostics | `analysis/factor_diagnostics.py` | Can support factor diagnostics but is not proof of forecast lift. |

Relevant SHA-256 values:

- `analysis/factors/registry.py`: `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43`
- `analysis/factors/daily.py`: `83CA695BF3CE2D0A2B26248A384372B5D706B153ABC37F70E246D89570320A0E`
- `research/qlib_adapter.py`: `945A2615600DE93E147C1B916452B36F31D81B57A28D345AEC275B8546C9B521`
- `research/qlib_runner.py`: `AB854AA868AD62E1BA8B254692ACFB341FD282877A25E68743389285A0F5B31A`
- `research/model_lifecycle.py`: `7E175000B080C5AA8D26D34CE6570A2D54DE9A9C63D94514DE14BC6E67D149F2`
- `research/interval_calibrator.py`: `C87B2013CFF2E1C50ED2C0E4CA18950F0813D57391CC208925708478236AB3E8`
- `research/explanation_adapter.py`: `8D7C98DDD2BB8C253014879B806AAC4A5207EB8DE214DB5AA8EB3A8A393B9264`
- `research/requirements-qlib.lock`: `1586670919065721C1E8F5509930B2CC819B5C946B7543CBDDFA7CAEBD00D52E`

### Existing Qlib evidence

- `lab_tmp/qlib_docker_20261029/round-01.json` records 10/10 passing cases and
  explicitly sets `synthetic_only: true`; its stderr contains a constant-input
  correlation warning. It is interface/synthetic evidence, not a forecast
  training/effect result.
- The local C6 CLI smoke run is also explicitly synthetic, 2 requested / 2
  eligible, and returns `effect_status=not_confirmed`.
- The current C6 candidate module makes a cross-sectional research rank, not a
  next-price forecast. Do not surface its score as a Lumo prediction.
- The frozen P6 adapter hard-codes `retrospective_reconstruction`; prospective
  forecasts need a separately reviewed contract and execution path. Do not
  edit the frozen P6 source as a shortcut.

## Data readiness matrix

| Required evidence | Current result | F1 disposition |
|---|---|---|
| Current forecast target/horizons | Close-to-close return over 1/2/3 sessions found in code | **Contract found**; verify this is the intended user-facing forecast task before F2. |
| Historical OHLCV and adjustments | Only `data/lumo_data.sqlite` identified by filename/metadata; not read | **Unknown; not audited**. |
| Historical point-in-time universe/membership | No auditable manifest identified in inspected source/artifacts | **Missing from verified evidence**. |
| Exchange calendar and session status | Forecast code requires a calendar reference; no frozen historical calendar artifact verified | **Missing from verified evidence**. |
| Feature source hashes and available/received times | Retrospective adapter requires them per historical row | **Contract exists; prospective real batch not verified**. |
| Mature target labels and label-end times | Adapter/lifecycle require them | **Contract exists; no real mature-label batch verified**. |
| Chronological train/validation/confirmation windows | Adapter requires ordered splits and purging | **Contract exists; frozen real windows not verified**. |
| Qlib installed/execution-capable | P6 runner reports host dependency absent; model execution unimplemented and hard limits unenforced | **Blocked; no real model run**. |
| Forecast-quality baseline/metrics | No real confirmation result located | **Not available; effect remains not confirmed**. |

## Decision and next action

F1 is complete as a source/artifact audit, but data readiness is **not proven**.
Proceed to F2 by freezing the forecast target contract (recommended default:
the existing 1/2/3-session close-return target) and a new prospective dataset
manifest separate from the retrospective P6 adapter. Then define a validator
for a non-production, point-in-time dataset. Before any user data is read or
any Qlib training starts, obtain an explicit local export with
historical universe membership, adjusted daily bars/calendar, feature
availability, mature labels, and provenance hashes. If the export cannot
provide those fields, stop at synthetic contract verification and keep all
effect claims `not_confirmed`.

## Upstream documentation checked

- Qlib data handlers/datasets: <https://github.com/microsoft/qlib/blob/main/docs/component/data.rst>
- Qlib configured workflow: <https://github.com/microsoft/qlib/blob/main/docs/component/workflow.rst>
- Qlib strategy/backtest: <https://github.com/microsoft/qlib/blob/main/docs/component/strategy.rst> (reviewed for scope exclusion only)

Trading/portfolio strategy and execution remain deferred by
`C6_FORECAST_ONLY_SCOPE_20261031.md`.
