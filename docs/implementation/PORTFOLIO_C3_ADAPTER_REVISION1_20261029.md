# C3 adapter revision 1 — 2026-10-29

Status: authorized narrow repair. Reviewer finding source: `PORTFOLIO_C3_IMPLEMENTATION_REVIEW_WC_20261029.md`, SHA-256 `36B844F2A0787E8A1B0BF0B74A6175E4034FC237EEC3152A0FB2C72D38E15CE5`. Permitted owner: Worker A only. Permitted path: `research/portfolio_optimizer_adapter.py`; required before SHA-256 `5DA08A36C38764B253D05BA9C4194E02CD3CBC6DBF8A877244FDCC576C10AE6B`.

Resolve only these four findings:

1. Fail closed for direct `OptimizerRequest` construction: centralize field validation and canonical hash recomputation at adapter entry (or reject direct values not created/verified); malformed timestamp, refs, method/constraints, nonpositive/invalid budgets, empty/forged hash must return `invalid_input` without backend call.
2. Enforce evaluation accounting at adapter boundary: require `called <= max_evaluations`, coherent nonnegative called/completed counts and backend-reported completion count; reject a successful result when backend skipped the control counter or counts do not reconcile. Do not claim a hard cap on a noncooperative backend.
3. Reject duplicate normalized output codes before inserting into the canonical weights mapping; no alias overwrite.
4. Map malformed live backend responses to `backend_error` or `postcheck_failed`; reserve `invalid_result` for stored/corrupt result recovery, which this package does not implement.

Preserve all existing valid statuses, cancellation/deadline checks, no-fallback rule, exact one-to-one finite nonnegative unit-sum weights, reference-only labeling, and `effect_status=not_confirmed` / `external_gate=pending`. Do not edit tests, other files, C2, or dependencies. No test/import/probe/runner. Stop writing and report exact final SHA, diff/file list, and AST-only result if already available. W4 must independently review the new exact SHA before tests can be prepared.