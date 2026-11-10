# P8 Route Integration Revision 6 — proposal pending user authorization

**Status: DRAFT_PENDING_USER_AUTHORIZATION. This document does not authorize source edits or tests.**

Parent freeze card: `docs/implementation/P7_TASK_CARD_20261028.md`, SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`.
Current P8 implementation card: `docs/implementation/P8_REVISION5_20261028.md`, SHA-256 `E4F8BEE4E918EB3BDA5F942D0B486707391A085CD978DF73614C39CF7B13D9CF`.

## Evidence for the scope request

The P8 Rev5 service and chart pass static review, but the real journal page does not call the mapper. `webui/robyn_app.py:713-744` returns `review_day()` output and actual bars without `review_provenance`, `audit_ref`, or per-snapshot mapping results. `webui/templates/stock_analysis_home.html:2838,2877-2879` renders the raw snapshots and passes code-level actual-bar metadata as the chart's `meta` argument. That metadata is not a snapshot-specific audit mapping. The safe chart therefore remains `unmatched` on the actual page. P8 end-to-end integration is blocked and must not be reported as complete until a scoped change is authorized and verified.

## Proposed scope if explicitly authorized

- Sole implementer: Worker 3 (`01a16dfb-5192-7891-9d2c-6bc9b5d43e2a`).
- Only proposed source paths:
  - `webui/robyn_app.py` — before SHA-256 `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC`.
  - `webui/templates/stock_analysis_home.html` — before SHA-256 `18DBA9AEED6967B62D5E041F09B24C6DD1AA13DF8C0947D35724611582F4884E`.
  - `webui/static/lumo_intraday_review_chart.js` — before SHA-256 `687E4CD4A62AE9C7EDD8BA9DB6581D74DD958B66762BBFC31A05E3FA15F661C1`.
- Already reviewed service remains frozen at `webui/services/intraday_review_service.py` SHA-256 `1AB561939B4F995C463E29E874E7C840ABA8884DD76459AC1C4F1451D6E190DD`.

## Proposed implementation and acceptance boundary

1. Wire a per-saved-snapshot mapping result from the immutable persisted forecast snapshot and the journal evaluation for that exact snapshot. Document which persisted API objects supply both sides; do not manufacture an identity from the UI request or join by stock code/horizon alone. If either side lacks a valid immutable ID or their IDs/types differ, keep the row `unmatched`, evaluation/maturity `unknown`, and expose no realized label/evaluation evidence.
2. Pass each selected snapshot's own mapping result to the chart. Keep actual-bar metadata separate. Use `freshness_status` only when explicitly supplied by its upstream payload; otherwise render `unknown`. Do not infer freshness from timestamps.
3. Preserve the existing P8 Rev4/Rev5 allowlist and DOM/SVG escaping. Unmatched output must not show prediction anchors, forecast points, or nested evaluation/label values; actual bars may remain visible.
4. Preserve the page's existing request/error semantics. No new provider, model, inference, persistence, or production behavior. No changes to `webui/core.py`, journal persistence, model logic, services, P3/P5/P6, or other files.
5. Tests/runner remain forbidden until implementation stops, independent review closes, and the supervisor approves the group leader's single serial runner. Eventual checks use synthetic saved snapshots and mocked journal/market inputs in lab temp storage; no network, live service, real provider/model, deployment, migration, or production writes. Preserve all requested/missing/unmatched denominators; effect remains `not_confirmed`.

## Required user decision

Explicitly authorize or decline this exact three-file scope. If authorized, the supervisor will freeze a new card with these before hashes, request W3's ACK, and retain the current blocked/unmapped status until static review and serial runner evidence pass. No source change begins before that approval.