# C6 F2 product-contract crosswalk — 2026-10-31

## Purpose and disposition

This is a read-only source crosswalk for the forecast-only C6 dataset contract.
It does not change runtime code, call the forecast service, read production
SQLite, fetch market data, run Qlib, or establish forecast effectiveness.

Static source review confirms that the existing Lumo page already calls
`POST /api/daily-forecast`, consumes the returned `daily_forecast` snapshot,
and renders the three backend horizon rows. The service and repository define
the label formula as close-to-close return `C[t+h]/C[t]-1`, with horizons
`h={1,2,3}` exchange sessions. This closes the *code-semantic mapping* between
the draft C6 target and the existing UI/API contract. The independent static
review confirmed that mapping and the six source hashes. It does not prove that
the calendar, historical membership, adjusted prices, or source evidence are
authoritative or complete. Those remain gates before real data are consumed in
F3/F4, separate from freezing the F2 schema contract.

## Source-to-contract mapping

| C6 item | Existing implementation evidence | C6 handling / limit |
|---|---|---|
| API create/read | `webui/robyn_app.py`: `POST /api/daily-forecast`; `GET /api/daily-forecast/:forecast_id` | Existing envelopes are the integration target. The UI currently calls the POST endpoint; the GET endpoint supports persisted snapshot/label retrieval. |
| Forecast snapshot | `analysis/daily_forecast_service.py`: `daily-forecast-v1`, `target_definition_version=close-session-return-v1`, ordered horizons 1, 2, 3 | Preserve target version and horizon identity. Do not silently redefine “session” or substitute calendar days. |
| Point target | Target identity states `return_definition=C[t+h]/C[t]-1`; anchor is the last accepted input close; predicted point price/return are derived for each horizon | This is a code-defined target, not evidence that input bars use the correct adjustment basis. Dataset rows must retain the declared `price_adjustment` and evidence reference. |
| Target dates | `_calendar_targets` binds target dates to the supplied calendar reference; resolution is `unconfirmed` when target sessions cannot be established | Keep unresolved target dates unresolved. A real calendar artifact/version and exchange-session reconciliation are required before real labels or evaluation. |
| Mature label | `data_store/daily_forecast_repo.py`: target date must equal the frozen horizon date; source must be complete through that date; security code and adjustment must match the forecast snapshot; exchange evidence is optional and, when omitted, inherited from the snapshot; when supplied, it must match. Label return is recomputed from actual close / anchor close - 1 | Retain actual close, source/version/observed time/completion-through, adjustment and label-arrival time. A caller-declared return cannot override the recomputed value. The code validates submitted evidence fields but cannot authenticate an external provider. |
| UI consumer | `webui/templates/stock_analysis_home.html`: `renderThreeDayScenario` sends the forecast request and renders horizon rows from the returned snapshot | UI already has a forecast-result display path. Do not build a parallel C6 endpoint or duplicate local forecast math. Product integration changes remain a later F5 task. |
| Uncertainty/explanation | Current service can emit legacy uncalibrated scenario bounds; UI labels bounds uncalibrated and renders reason/label status. | C6’s initial research output must omit uncalibrated intervals and model explanations unless separately validated. Keep missing/unavailable/status and horizon/as-of labels visible. No ranks or `opp_score` are model explanations. |
| Trading actions | Existing page is a forecast/research presentation; C6 is explicitly forecast-only | No order, portfolio construction, turnover, fills, P&L, or buy/sell automation is in this scope. |

## Static source hashes

SHA-256 of reviewed source files at this crosswalk:

- `analysis/daily_forecast_service.py`: `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`
- `data_store/daily_forecast_repo.py`: `B69EBFFCBC0DBF14D008AA4BF3E3CC2397CA05DF080382BB76AD72470E077956`
- `webui/robyn_app.py`: `8F4D288F03472AD74D1E4A71C891E0767E6805FE7B5847CF586A9930DADC69F3`
- `webui/templates/stock_analysis_home.html`: `88F41B3FB43DD0A7FB5E6A5656C8520520F7644721E0FB721A1E4A6BCDF52318`
- `tests/test_daily_forecast_service.py`: `F0EEB3EC266B7478D0A3E7C016D269494EC32099BA5332CB65EC0B72DC9E58A1`
- `tests/test_daily_forecast_api_contract.py`: `A2E67BB7F59C2CBC3FF2028C2DCAC937C4BBD2E507058F866348791E0720C6C9`

## Disposition and remaining evidence gates

The independent crosswalk review is complete: all six source hashes match, and
the API/UI, target formula, horizon, and calendar-mapping descriptions were
confirmed at code-contract level. F2 schema/validator freeze can proceed on that
basis; freezing F2 does not attest any real dataset or provider export.

1. Resolve the actual exchange calendar artifact/version and prove target-session
   dates; do not infer them from a UI label.
2. Reconcile adjustment mode and corporate-action handling to the selected
   historical price source; current code’s declared adjustment field alone is
   not provenance.
3. Authenticate the PIT universe, source completeness, feature availability,
   and label-arrival evidence before real dataset use. The in-memory validator
   only checks the submitted frame’s internal partition and declared hashes.
4. Keep F3 Qlib execution, F4 forecast-quality evaluation, and F5 product
   rollout separately gated. No real Qlib run or effectiveness conclusion is
   established by this document.

## Verification boundary

This crosswalk was produced by static reads and hashing only. The previously
reported 24/24 focused tests validate the local synthetic contract; they do not
validate these product-source semantics or real data. No test was run for this
document.
