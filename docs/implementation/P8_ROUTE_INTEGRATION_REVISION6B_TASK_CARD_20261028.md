# P8 Route Integration Revision 6B — restore existing refresh semantics

Date: 2026-10-28 (Asia/Shanghai). Status: FROZEN FOR W3 IMPLEMENTATION AFTER ACK.  
Parent behavior card: `docs/implementation/P8_ROUTE_INTEGRATION_REVISION6_20261028.md` SHA-256 `11C4DD2BA21545C881C2CFFD08066DD9479074274535FF2F5FD8D604DC3D71AC`.  
Rev6A card: `docs/implementation/P8_ROUTE_INTEGRATION_REVISION6A_TASK_CARD_20261028.md` SHA-256 `1943A5B846206D1FDDB22E7817C16698B2DCBBE2B68EA3D0E61C9153DCCC4803`.

## Finding and narrow correction

Independent review observed that Rev6 route currently calls `_get_stock_kline_payload(..., force_refresh=True)`. The pre-existing helper defaults `force_refresh=False` (`webui/core.py:4311-4317`), and the prior page call omitted this argument. For a page-triggered review request, forcing refresh changes provider/cache request behavior and can create additional external data requests. This conflicts with the frozen Rev6 requirement to preserve existing request semantics and add no new provider behavior.

Restore the prior call semantics by removing only `force_refresh=True` from the Rev6 route call. Do not change the helper, provider/service, caching, error handling, route count, or any other code. This retains its original default (`False`).

## Sole owner and exact before hash

W3 (`01a16dfb-5192-7891-9d2c-6bc9b5d43e2a`) is the only writer and may change only `webui/robyn_app.py`, whose before SHA-256 is `6ACFBB6858F544100B4791527F5854D3DB41740B02C555CB11B45420B63096AD`.

If the hash differs, stop and report it; do not overwrite/rebase. `webui/templates/stock_analysis_home.html` remains frozen at `3CDC1DE28BF827F2B5F443BEFFDB75DD283D189799DC12414AF40DA53A90ACB9`; `webui/static/lumo_intraday_review_chart.js` remains frozen at `80A9FC4540DE9BE8A71D6525F45087506E42DF291CA751C7FA42E3FF2920EA1C`; service remains unchanged and frozen.

## Freeze and test gate

- W3 ACKs, confirms the before hash, removes only the explicit force-refresh argument, reports exact diff and after hash, and stops writing. No tests, imports, service, browser or provider calls by W3.
- W1/W2 perform read-only review of the one-line semantic restoration against this card and Rev6/Rev6A requirements. No edits/tests.
- Lead updates its exclusive freeze manifest/plan after reviews close. Any runner use still requires a new one-run supervisor approval bound to exact manifest/plan hashes; no automatic retry.
- The eventual test uses only mocks/synthetic fixtures and lab temp storage. It must assert the route does not request force refresh, while preserving requested/missing/unmatched denominators. No network/live provider, service collection, deployment/migration or production write.
- `effect_status` stays `not_confirmed`; P8 browser E2E stays unverified without an approved isolated harness.
