# P7-B Revision — fail-closed execution and synthetic provenance

- Parent freeze card: `docs/implementation/P7_TASK_CARD_20261028.md`, SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`.
- Sole writer: Worker 2 (`01a14088-916f-7363-b052-c5c783d4555e`).
- Scope: only `research/explanation_adapter.py`.
- Before SHA-256: `EC56AF5363C16C70C530DC7588D692574B3820E0DEBAC5B6FFF4BF41E6B3613F`.
- Status: exact revision authorized. Do not run tests, runner, forecast, server, network, provider/model calls, deployment, or production writes.

## Required repairs

1. **P1 — block any nested indication that model execution is unavailable.** The adapter currently checks only selected top-level `record` fields and `run.model_execution_status`. Fail closed when `status`/`model_execution_status` in the run or record indicates `blocked`/`blocked_unimplemented`, or when `MODEL_EXECUTION_NOT_IMPLEMENTED` appears in the supported blocker/error-code fields (including nested `run` fields and list-valued `error_codes`/`implementation_blockers`). Return `blocked_unimplemented` with `MODEL_EXECUTION_NOT_IMPLEMENTED`, zero contributions/citations and no reconstructed numeric output. A contradictory `run.status=blocked_unimplemented` with `run.model_execution_status=complete` must not be reconstructed. Preserve validation for malformed blocker fields; do not treat arbitrary strings as iterable token lists.
2. **P1 — enforce synthetic provenance.** `record.synthetic=true` must never produce ordinary `reconstructed`. Require synthetic records to be explicitly fixture-only and contribution sources to be `synthetic_additive_fixture`; require fixture-only records to carry an explicit synthetic marker. Inconsistent/missing marker combinations reject atomically with no partial contributions. Only a consistent synthetic additive fixture may return `synthetic_fixture_reconstructed`, and it must retain `effect_status=not_confirmed`. Non-synthetic runs may return ordinary `reconstructed` only after all existing same-run/model/input/hash/feature/unit and additive reconstruction checks pass.

## Frozen acceptance examples for later runner (do not execute now)

- Nested run `status=blocked_unimplemented`, `model_execution_status=complete` is `blocked_unimplemented`; no contributions/citations or reconstructed value.
- Any supported root/nested blocker list containing `MODEL_EXECUTION_NOT_IMPLEMENTED` blocks; malformed types do not bypass the gate.
- `synthetic=true, fixture_only=false` cannot return ordinary `reconstructed`.
- `fixture_only=true` without `synthetic=true`, or a synthetic contribution with source kind `model_additive_contribution`, is rejected without partial values.
- A fully consistent synthetic fixture returns only `synthetic_fixture_reconstructed` and `effect_status=not_confirmed`.
- All terminal statuses remain mutually exclusive in the frozen later P7-B denominator; malformed/blocked records remain in requested count.

## Stop/report contract

Edit only the scoped file. Report final SHA-256, changed lines, static AST parse result, and stop. Do not run business tests or claim P7-B package acceptance or model explanation/causal validity. Any additional finding requiring another path needs a new review/card.