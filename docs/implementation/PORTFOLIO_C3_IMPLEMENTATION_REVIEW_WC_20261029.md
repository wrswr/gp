# Portfolio C3 implementation review — WC

Date: 2026-10-29 (Asia/Shanghai)  
Review type: independent static source review only. No tests, imports, runner, execution, network, or source edits.

## Frozen inputs and reviewed identities

| Artifact | SHA-256 |
|---|---|
| C3 frozen task card `PORTFOLIO_C3_TASK_CARD_20261029.md` | `9AD2DF97AAF355D5D39576F8691700D408E1B8D8C09CC5B1EC1DE2730E55B14B` |
| `research/portfolio_optimizer_adapter.py` (W1 revision 2) | `2EC8BF7A4159C168DD2A993EA7B19EA90D67B1B2D285505EEB88C89722F5756B` |
| `analysis/portfolio/scenarios.py` (W2 revision 3) | `7CEAC91EBC0858AC62B380E7D3ACEF47E1654FBC54171613D0B3BA987BA61B01` |

Only these exact source hashes were reviewed.

## Optimizer adapter — W1 revision 2

The four findings against the earlier W1 hash are closed at this revision:

- **Direct request construction:** adapter entry calls `_valid_request` before backend dispatch. It checks canonical sorted unique codes, request field constraints, refs and constraints, budget/deadline, and recomputes the canonical input hash.
- **Evaluation budget/count reconciliation:** `EvaluationControl.begin_evaluation` enforces the cap; success requires control counts within the cap and backend `evaluations_called`/`evaluations_completed` equal to control counts. Mismatches fail without weights.
- **Duplicate normalized output codes:** detected before assignment and rejected.
- **Malformed live response:** non-mapping backend output maps to `backend_error`, not `invalid_result`.

Cancellation/deadline checks still run before backend invocation and after completion, discarding late output. Weights require finite nonnegative values, exact canonical code-set equality, positive total, and absolute sum tolerance `1e-8`. Solver infeasibility is not inferred from budget exhaustion.

**Reserved `invalid_result` status:** it remains in `_ALLOWED_STATUSES` for interface compatibility, but no current code path produces it. The internal `_result` fallback now maps an unrecognized status to `backend_error`; malformed live backend responses also map to `backend_error`. No stored-result validation/recovery or synthetic persistence is implemented, so the reserved status semantics are preserved.

## Synthetic scenarios — W2 revision 2

### Prior findings resolved and preserved

- Missing portfolio industry mappings add a per-scenario reason before calculation, preventing the old uncaught lookup.
- When industry shock is supplied and not declared absent, every mapped portfolio industry must have a shock; `required_industries` cannot waive portfolio-wide coverage.
- Nonfinite computed shocks/contributions/totals mark the audit rejected with `scenario_result_nonfinite`; accepted/rejected/result-record counts reconcile.
- Duplicate normalized industry-map codes are explicitly rejected.
- A mismatch between normalized weight codes and candidate codes is added to each scenario's local reasons, so that scenario is rejected before any missing-code weight indexing.
- A component both declared absent and supplied is explicitly rejected.
- If `specific_shock` is present and not declared absent, every `required_codes` entry must have a normalized specific-shock value; missing values add a per-scenario rejection reason before calculation.

The additive formula remains `market + industry + specific`; calculation and total summation use sorted codes. Assumption hashes, source/date/unit fields, not-a-probability semantics, `not_modeled`, and `effect_status=not_confirmed` remain present.

### New finding at revision 2

**Required specific-shock coverage finding resolved:** lines 196–198 now require each `required_codes` entry to exist in `normalized_specific` whenever `specific_shock` is supplied and not declared absent. Missing values add `required_specific_shock_missing` to the local reasons; the scenario audit is recorded rejected and control continues before line 228 can calculate with a zero default.

## Finding tally and disposition

The initial review recorded 8 findings (adapter 4: 3 P1/1 P2; scenarios 4: 3 P1/1 P2). W1 adapter revision 1 closed its four findings; revision 2 aligned the defensive invalid-status fallback with the reserved-status contract. W2 scenarios revisions 1 and 2 closed the six findings accumulated through those reviews; revision 3 closes the required specific-shock coverage finding. At the current reviewed hashes, **no static source finding remains open**. Independent static review is closed; runtime/tests and the separate supervisor approval gate remain outstanding. No source was changed and no test/import/runner was executed.




