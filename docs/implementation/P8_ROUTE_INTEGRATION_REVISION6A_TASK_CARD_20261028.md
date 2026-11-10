# P8 Route Integration Revision 6A — review-fix task card

Date: 2026-10-28 (Asia/Shanghai). Status: FROZEN FOR IMPLEMENTATION BY W3 ONLY after ACK.  
Parent behavior card: `docs/implementation/P8_ROUTE_INTEGRATION_REVISION6_20261028.md` SHA-256 `11C4DD2BA21545C881C2CFFD08066DD9479074274535FF2F5FD8D604DC3D71AC`.  
Rev6 hash-refresh supplement: `docs/implementation/P8_ROUTE_INTEGRATION_REVISION6_TASK_CARD_20261028.md` SHA-256 `E7167CB81A29CFF351FD69116543F3B5A7D93463CE03C783ACDA3FEAC6691671`.

## Why this narrow follow-up exists

Independent review found that the unchanged service has a legacy fallback from `raw_prediction["evaluation"]` if the matched snapshot's top-level journal evaluation is absent. Rev6 currently passes persisted prediction horizons through unchanged. That could make embedded prediction data look like a journal evaluation. The service path is frozen by the parent card, so this follow-up fixes the boundary in W3's already user-authorized route/template scope; it does not change the service.

The same review flagged target timestamps assembled into `pieces` before HTML insertion. Static re-trace found the complete `pieces` value is passed through `escapeHtml(pieces)` before `innerHTML`; this is not a confirmed XSS issue and no escaping patch is required. The UI's `maturity_unknown` value counts horizon rows, unlike snapshot-level requested/mapped/unmatched/unavailable; label it explicitly as horizon-level to avoid mixing units.

## Sole owner, scope, and before hashes

W3 (`01a16dfb-5192-7891-9d2c-6bc9b5d43e2a`) is the sole writer. Only these two files may change:

| Path | Before SHA-256 |
|---|---|
| `webui/robyn_app.py` | `934BDD0080AA3D6252FE11B42E8EB0703F450CCFFB18E32DD5A9753EDD2157A0` |
| `webui/templates/stock_analysis_home.html` | `76B53884242874F391B5CCE2DFA78FE4696E5D05B5ACBDF81A8A37662F646E6D` |

If either SHA differs, stop and report actual hash; do not overwrite or rebase. The chart remains frozen at `80A9FC4540DE9BE8A71D6525F45087506E42DF291CA751C7FA42E3FF2920EA1C`; the service remains frozen at `1AB561939B4F995C463E29E874E7C840ABA8884DD76459AC1C4F1451D6E190DD`.

## Required changes

1. Project each saved forecast horizon to an explicit forecast-only allowlist before passing it to `map_prediction_audit`. At minimum, use the same forecast-only fields as the service's `without_label_evidence` projection (`minutes`, `state`, `probability`, `point_available`, `price`, `change_pct`, `target_at`, `target_time_basis`, run/model/feature/input references and non-label provenance). Do not pass nested `evaluation`, `actual`, `label`, `realized`, `maturity`, score/result or other outcome evidence from the prediction row. Preserve supported forecast values and snapshot identity.
2. Use that sanitized projection both in the mapper input and in the mapped response's `predictions`. Evaluation/maturity may be exposed only from the matched snapshot's top-level journal evaluation. If absent, it remains `unknown`/unavailable; never backfill from prediction fields. Keep exact snapshot ID/type matching and Rev6 unmatched behavior.
3. In the blocked aggregate status text, explicitly call `maturity_unknown` a horizon count (for example `成熟期限状态未知`) while snapshot mapping counts remain snapshot counts. Keep requested/missing/unmatched/unavailable denominators intact.
4. Preserve the reviewed escaping path: `pieces` must still be escaped before insertion into `innerHTML`; do not weaken any escaping or mapping guard.

## Freeze and test gates

- W3 ACKs this exact card, verifies before hashes, implements only the two paths, reports exact diff/after hashes and stops writing. No testing, imports, service, browser, or runner by W3.
- W1 and W2 independently perform read-only reviews of the final hashes, specifically verifying nested-evaluation stripping, preserved top-level journal evaluation, unknown fallback, output sanitization, denominator units, and escaped target text. They do not edit or test.
- The lead owns all lab tests and manifest/plan updates. Do not run until W3 stops, both reviews close, all hashes/sidecar/184-slot denominator reconcile, and the supervisor approves one exact-hash single-process serial run.
- On that one run, use only mocked journal/market inputs and synthetic snapshots in lab temp. Preserve all requested and terminal counts, logs, timings, and guard events. No network, real providers/models, services/collection, deployment/migration, or production writes. No automatic rerun.
- `effect_status` remains `not_confirmed`; browser E2E remains unverified without an approved isolated browser harness.
