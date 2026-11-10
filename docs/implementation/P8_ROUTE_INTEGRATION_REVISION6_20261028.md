# P8 Route Integration Revision 6 — frozen source task

**Status:** FROZEN FOR IMPLEMENTATION AFTER W3 ACK. This card authorizes source edits only; it does not authorize tests, a runner, a server, provider/model calls, or production changes.

Parent freeze card: `docs/implementation/P7_TASK_CARD_20261028.md`, SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`.
P8 service card: `docs/implementation/P8_REVISION5_20261028.md`, SHA-256 `E4F8BEE4E918EB3BDA5F942D0B486707391A085CD978DF73614C39CF7B13D9CF`.
Scope proposal authorized by user on 2026-10-28: `docs/implementation/P8_ROUTE_INTEGRATION_REVISION6_PROPOSAL_20261028.md`, SHA-256 `780650B708E75BF289B7342789AA9493848A5F1C3BB0ADEDC4DA790567A9678C`.

## Sole owner and allowed paths

Sole implementer: Worker 3 (`01a16dfb-5192-7891-9d2c-6bc9b5d43e2a`). Obtain explicit ACK and confirm all three before hashes before editing.

Only these source files may be changed by this card:

| File | Frozen before SHA-256 |
|---|---|
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` |
| `webui/templates/stock_analysis_home.html` | `18DBA9AEED6967B62D5E041F09B24C6DD1AA13DF8C0947D35724611582F4884E` |
| `webui/static/lumo_intraday_review_chart.js` | `687E4CD4A62AE9C7EDD8BA9DB6581D74DD958B66762BBFC31A05E3FA15F661C1` |

The already-reviewed mapper remains frozen: `webui/services/intraday_review_service.py` SHA-256 `1AB561939B4F995C463E29E874E7C840ABA8884DD76459AC1C4F1451D6E190DD`. No edits to service, `webui/core.py`, journal/provenance persistence, model logic, P3/P5/P6, or any other path.

## Required behavior

1. Wire a per-saved-snapshot mapping result from the immutable persisted forecast snapshot and journal evaluation for that exact snapshot. Document the persisted objects supplying both sides. Do not synthesize identity from the UI request, join on stock code/horizon alone, or use another snapshot's result.
2. If either side lacks a valid immutable snapshot ID, or IDs/types differ, return/display `unmatched`; evaluation and maturity remain `unknown`; do not expose realized labels, nested evaluation evidence, or audit references from a different snapshot.
3. Pass each selected snapshot's own mapping result to the chart. Keep actual-bar metadata separate from audit mapping. `freshness_status` may be used only when explicitly present in upstream payload; absent/invalid value is `unknown`, with no timestamp inference.
4. Preserve P8 Rev4/Rev5 allowlist and HTML/DOM/SVG escaping. For unmatched output, do not render prediction anchors, forecast points, or nested evaluation/label values. Actual bars may remain visible.
5. Preserve existing page request/error semantics. Do not add providers, model inference, persistence, training, or production behavior.

## Ownership, verification and completion report

- Before editing, ACK this exact card and report verified before SHAs.
- After implementation, report only the three changed files, before/after SHA-256, changed call chain, data/identity/error-state behavior, and any limitation; then stop writing.
- No tests, syntax-check command that imports/runs the app, browser, server, runner, live service, or provider/model calls by W3.
- Independent review and the group lead's serial runner remain separate gates. The runner manifest must be refreshed after this work stops and all P7/P8/P9 source/review files are frozen. Runner execution requires its own exact-hash supervisor approval.
- Planned P8 denominator stays 30; retain requested/missing/unmatched/unavailable/maturity-unknown accounting. P8 page remains blocked/unmapped until verified end-to-end. Prediction effect remains `not_confirmed`; no accuracy claim.

## Safety boundary

Only the isolated work root may be written. No network or dependency installation; no live provider/model, server, collection or monitoring; no deployment, migration, SQLite or production writes. Any before-hash mismatch or need to touch another path is a stop-and-report condition.
