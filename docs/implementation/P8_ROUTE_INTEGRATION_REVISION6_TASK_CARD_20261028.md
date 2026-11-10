# P8 Route Integration Revision 6 — frozen hash-refresh supplement

Date: 2026-10-28 (Asia/Shanghai)  
Status: FROZEN for implementation by Worker 3 only. User authorized this exact three-file scope in the current task.  
This supplement preserves all behavior and ownership in `docs/implementation/P8_ROUTE_INTEGRATION_REVISION6_20261028.md` (SHA-256 `11C4DD2BA21545C881C2CFFD08066DD9479074274535FF2F5FD8D604DC3D71AC`); it supersedes only that card's three stale before hashes because those files already contain the separately authorized P8 Rev5 changes.  
Parent card: `docs/implementation/P7_TASK_CARD_20261028.md` SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`.  
Scope proposal: `docs/implementation/P8_ROUTE_INTEGRATION_REVISION6_PROPOSAL_20261028.md` SHA-256 `780650B708E75BF289B7342789AA9493848A5F1C3BB0ADEDC4DA790567A9678C`.

## Exact source ownership and before hashes

Worker 3 (`01a16dfb-5192-7891-9d2c-6bc9b5d43e2a`) is the sole writer for this revision and may modify only:

| Path | Before SHA-256 |
|---|---|
| `webui/robyn_app.py` | `1AB97F4DEFCB0ED3647252F2A872F4BF109227DB5B62768BF27C169ED108C3E0` |
| `webui/templates/stock_analysis_home.html` | `76B53884242874F391B5CCE2DFA78FE4696E5D05B5ACBDF81A8A37662F646E6D` |
| `webui/static/lumo_intraday_review_chart.js` | `6C645B035602E78DCEAF53595661C790CC9C808F45BAF768E0F4840CC8E28105` |

If any before hash differs when Worker 3 starts, stop and report the observed hash; do not overwrite or rebase silently. `webui/services/intraday_review_service.py` remains frozen at `1AB561939B4F995C463E29E874E7C840ABA8884DD76459AC1C4F1451D6E190DD`.

## Implementation requirements

1. Wire one mapping result per saved snapshot using its immutable persisted snapshot ID and the journal evaluation for that same ID. Do not invent an ID from the UI request or join by code/horizon alone.
2. If either ID is absent/invalid or IDs/types disagree, keep the row `unmatched`, evaluation and maturity `unknown`, and expose no realized-label/evaluation evidence.
3. Pass each snapshot's mapping result to the chart. Keep actual-bar metadata separate. Use upstream `freshness_status` only if explicitly supplied; otherwise render `unknown`, without inferring freshness from timestamps.
4. Preserve the P8 allowlist, DOM/SVG escaping and existing request/error semantics. For unmatched rows, hide prediction anchors, forecast points and nested evaluation/label values; actual bars may remain visible.
5. No new provider/model/inference/persistence behavior. No changes to `webui/core.py`, journal persistence, services, P3/P5/P6, or other files.

## Freeze and acceptance gates

- Worker 3 must ACK this card before writing, then report exact diff, before/after SHA-256, static source trace and stop writing.
- Worker 1 performs independent read-only review of the three authorized files and these requirements; no edits, tests, service or browser.
- The group lead owns the test tree/runner and updates the freeze manifest. No runner may start until Worker 3 stops, Worker 1's review closes, manifest/plan/sidecar hashes are reconciled, and the supervisor issues a one-run approval bound to those hashes.
- After approval, the group lead runs one isolated, single-process serial suite only, using mocked journal/market inputs and synthetic saved snapshots in lab temp storage. Preserve every requested/missing/unmatched slot and all raw logs/hashes. No network, real provider/model, live service/collection, deployment, migration or production write. Do not rerun on failure; retain evidence and prepare a new revision card.
- This engineering integration does not confirm prediction effectiveness; `effect_status` remains `not_confirmed`. Browser E2E remains unverified unless an approved isolated harness is available.
