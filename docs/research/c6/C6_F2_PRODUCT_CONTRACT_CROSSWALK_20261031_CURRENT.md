# C6 F2 product-contract crosswalk — current target source — 2026-10-31

**Status: static source crosswalk only. This is not an integration, test, API, data-lineage, or product-acceptance report.**

This report re-reads and hashes the current `E:\lumo-trade` files. It does not reuse the source bindings from the earlier isolated-worktree crosswalk. File hashes identify the bytes reviewed; they do not prove source authenticity, data provenance, or runtime behavior.

## Current source inventory

SHA-256 values recorded during this read-only review:

| Current target path | SHA-256 | Static role |
|---|---|---|
| `analysis/daily_forecast_service.py` | `90A071C0A61694F766D38E613AF69EBBF92B285F60C7581716ACF6C8187C0B12` | P3 B0/B1 daily-close point forecast service |
| `research/c6_prospective_forecast_contract.py` | `706433B005F21A552FC3D9E214A0CD1D281C67219055F6840E871E7C7AF0A17C` | C6 F2 in-memory dataset-contract validator |
| `research/interval_calibrator.py` | **Missing at this path** | No current C6/P3 daily interval adapter at the requested path |
| `data_store/daily_forecast_repo.py` | `62384D09358084D07F4A10FF8992F40E2345E7C0A545102737F2FD3430AEA871` | Immutable P3 daily snapshots and append-only label/status events |
| `webui/robyn_app.py` | `4C981EAE92C726AC5479E8E35AE6B5AB82486519C9EB64471169CD6E79A9F6AF` | Current Robyn API routes |
| `webui/core.py` | `95A8B2094DC56B3B29F6835E8F93C5D3C265F3467DF6CD74F61C470085163DD0` | API payload/service integration layer |
| `webui/templates/stock_analysis_home.html` | `A39B0489E44F8B27C02F0021382E8C4258CEECB82AAA53D393EC103D6A60400F` | Current stock-analysis page and local scenario renderer |

## P3 contract in the current target

`analysis/daily_forecast_service.py` declares target version `daily-close-target-v1`, formula `C[t+h]/C[t]-1`, and horizons 1, 2, and 3. It consumes a complete P1 daily input and returns B0/B1 point estimates anchored at the last accepted input close. Target dates are supplied by the caller; they are marked `calendar_confirmed` only when confirmation and a calendar reference are supplied. Otherwise their status remains `unconfirmed_calendar` or `provided_unverified`.

The service carries `price_adjustment` from the input reference when present, but this service contract does not require the F2 `adjustment_definition_sha256`. Each output interval is `null` and each new label starts `pending`.

`data_store/daily_forecast_repo.py` stores immutable snapshots and append-only JSONL label/status events. Its label states are `pending`, `mature`, `missing`, and `ambiguous`. A `mature` event requires a source object, actual close, target date, and `source_complete_through`; the repository stores and hashes the submitted event. Static code does not show it authenticating the provider or recomputing the F2 row target from an F2 manifest.

## C6 F2 contract in the current target

The validator declares schema `lumo-c6-prospective-forecast-v1` and target version `close-session-return-v1`. Its target formula is the same close-to-close form, `C[t+h]/C[t]-1`, with a non-empty subset of 1, 2, and 3 **exchange sessions**. Its manifest additionally requires a declared `raw`/`qfq`/`hfq` price basis and adjustment-definition hash, point-in-time candidate and membership frames, explicit exclusions, a versioned calendar, source and feature hashes, per-feature availability timestamps, chronological train/validation/confirmation splits, purge rules, and run budgets. It preserves states including `coverage_missing`, `suspended`, `delisted`, `invalid`, `purged`, `immature`, and `late` in addition to eligible/missing.

The module validates caller-supplied manifest/rows and internal partition/denominator consistency. Its module header states that it does not read a data store, calculate features, train a model, start Qlib, or emit actions. It is not a forecast generator and its declared hashes do not authenticate external evidence.

## Compatibility assessment

| Dimension | Evidence | Assessment |
|---|---|---|
| Return equation | Both declare `C[t+h]/C[t]-1` | Formula-level similarity only |
| Horizon numbers | P3 emits 1/2/3; F2 accepts a subset of 1/2/3 exchange sessions | Potentially alignable after the exchange-session/calendar mapping is fixed |
| Contract identity | P3 `daily-close-target-v1`; F2 `close-session-return-v1` | Different version identities; no direct drop-in mapping |
| Anchor and target dates | P3 anchors at last input close and accepts caller target dates with optional calendar confirmation; F2 binds each row cutoff and horizon end to a submitted calendar | Not equivalent as currently encoded; requires an explicit versioned adapter and authoritative calendar evidence |
| Price adjustment | P3 carries an input adjustment label when present; F2 requires a supported basis plus adjustment-definition hash and row consistency | Insufficient evidence for direct mapping |
| Universe and as-of evidence | P3 is a per-security forecast snapshot; F2 requires full PIT candidate/member/exclusion frames and availability times | Different denominator and lineage contracts |
| Labels and maturity | P3 repository event states are pending/mature/missing/ambiguous; F2 row states also preserve late, immature, purged, coverage-missing, suspended, and delisted cases | State and denominator mapping is not defined |
| Forecast/calibration output | P3 produces B0/B1 points with `interval=null`; F2 only validates a dataset contract; `research/interval_calibrator.py` is absent | No current C6 forecast or calibrated interval output to wire into UI |

The shared equation and horizon values are not enough to treat the contracts as identical. An adapter would need explicit version mapping and matching anchor/cutoff, exchange calendar, adjustment method, source receipt times, label maturity, and denominator semantics. Without those, mapping must fail closed.

## API/UI wiring found in current source

Static route and reference searches found:

- `GET /api/stock-kline/:stock_code` in `webui/robyn_app.py`; the page requests this endpoint for daily K-line records.
- Intraday-specific routes including `/api/intraday-review/:stock_code`, `POST /api/intraday-forecast-snapshot`, and `/api/intraday-forecast-journal/:trade_date`.
- No `/api/daily-forecast` route and no reference from `webui/robyn_app.py`, `webui/core.py`, or the stock page to `DailyForecastService` / `DailyForecastRepository`.
- The page's `renderThreeDayScenario` computes historical non-overlapping three-session frequencies and drift/volatility scenarios locally from returned K-line records. Those historical frequencies are not calibrated C6 probabilities, and the scenario band is not a calibrated prediction interval.
- No F2 validator route, C6 run-detail API, or C6 page binding was found.

Therefore the current target has P3 service/repository code and separate intraday APIs, but no daily P3 forecast API/UI wiring and no C6 F2 product wiring identified by this static review.

## Decisions and evidence still required before F5

1. Choose whether to leave P3 and the existing local scenario view unchanged and add a separate read-only C6 research view, or approve a versioned adapter into a P3 surface.
2. Freeze the forecast origin/anchor and per-row `decision_cutoff`; do not infer them from the last bar or a UI date label.
3. Select the exact horizon subset and authoritative exchange-calendar version.
4. Select the price source, `raw`/`qfq`/`hfq` basis, corporate-action method, and adjustment-definition hash for features, anchor, and labels.
5. Define how P3 states map—or do not map—to F2 states, which states count in each denominator, and when a label is mature enough to display or score.
6. Decide whether F5 initially shows only contract/data-run status or a forecast artifact. F2 alone cannot supply point forecasts; a separately reviewed F3 runner/output and F4 evaluation evidence are needed for forecast and quality claims.
7. Keep candidate ranking distinct from individual forecasts: the F1 score is a cross-sectional research rank, not a return or probability.

## Verification boundary

This report was produced by static source reads, route/reference searches, and SHA-256 hashing only. No tests, imports, API calls, service starts, database reads, Qlib runs, provider requests, or runtime integration checks were performed. This crosswalk is not proof that any endpoint works, that a product mapping is approved, that input hashes are authentic, or that a forecast has predictive value.
