# Portfolio C3 task card — 2026-10-29

Status: **FROZEN / implementation may begin**. Tests and runner remain forbidden until both source files are frozen, independent review is closed, and a new supervisor-approved one-shot manifest is issued. C2 is accepted; C3 is the only active package. Do not start C4-C6.

## Frozen inputs

| Artifact | SHA-256 |
|---|---|
| Strategy feasibility plan `LUMO_BATCH_PORTFOLIO_STRATEGY_FEASIBILITY_20261028.md` | `51A94F859D909E13F0E37D8ED6D458E6E4DEC8DBA6608C6B35CC9EF940647ACE` |
| C2 task card | `147CE043331FEC57614546124306B19C0FBD21CBB5AB6023133AD6C9FEA699DB` |
| C2 supervisor closeout | `2EA46A2A17434E13E2FDB93EC3CE6B263A7A7C8C195CE189FBC8C32443855898` |
| C3 interface proposal | `CF9DD905D9C086FAA9B114829C5BD9B1713015F21CEF625032C717C49A29FDAC` |
| W0-W7 external acceptance gates | `0D449F280BD51E4F5BA580E3B76576999B26CE112D8E0A9463D485E28B95E1E1` |
| C2 contracts | `6AE6B266D59B039F16F0CD592D4DF112232544EE915353DE393B207FA51FD464` |
| C2 allocation | `EF1894416C3A4679BC5DEA6001994A0279196FF554D0C70D9690A408A7CE0C63` |

## Scope and gates

C3 adds (A) a local optimizer adapter that accepts an injected fake backend and emits **research reference weights only**, and (B) deterministic synthetic stress-scenario calculations. No Riskfolio/CVXPY/solver dependency is installed, imported, called, or claimed integrated. The third-party optimizer/license/solver gate remains `external_gate=pending` and is outside the 25 local test slots. HRP weights must never enter C2 allocation, validator, persisted recommendations, or trade actions; using them there requires a separately approved contract amendment and new ownership map.

All execution is synthetic/local. No network, provider/model call, real account/holdings, database/service startup, deployment, migration, production writes, or investment-effect claim. Every result carries `effect_status=not_confirmed`; stress frequencies are not probabilities and scenario losses are not maximum-loss guarantees.

## Exclusive ownership and baseline

| Owner | Exclusive writable path |
|---|---|
| Worker A | `research/portfolio_optimizer_adapter.py` (new file; baseline absent) |
| Worker B | `analysis/portfolio/scenarios.py` (new file; baseline absent) |
| Worker C / independent reviewer | `docs/implementation/PORTFOLIO_C3_IMPLEMENTATION_REVIEW_WC_20261029.md` only |
| Lead | `lab_tmp/portfolio_c3_20261029/**` only: fixtures, 25 tests, guard, runner, manifest, plan, run report |
| Supervisor | This task card and implementation ledger only |

Do not modify C1/C2 files, public APIs/UI, dependency/lock files, services, or another owner's paths. Each source owner reports ACK, exact baseline (absent), final SHA, diff/file list, then stops. Reviewer examines both exact frozen source hashes and this card; no imports/tests. Lead prepares a new frozen manifest, sidecar, and plan with all hashes and `run_approved=false`; only the supervisor may issue a distinct one-shot approval after independent review. Lead runs once, single process, after approval. No reusing any prior C1/C2 token or manifest.

## Optimizer adapter contract

File: `research/portfolio_optimizer_adapter.py`. Public interface names may follow repository conventions, but the semantics below are mandatory.

- Define immutable request/result records and an adapter protocol. Request binds schema/version, `request_id`, `as_of`, canonical candidate codes, canonical input references/hashes for C2 risk outputs, method, constraints, `max_evaluations`, deadline budget, and cancellation token. Canonical identity is independent of input ordering; all decision-affecting inputs change `input_hash`. Never include secrets in hashes, logs, diagnostics, or errors.
- Backend is injected. Local fake backend identifies itself as `fake`; no implicit default backend and no silent fallback to equal-weight, inverse-volatility, or another method.
- A successful result is `completed_reference`, schema `portfolio-c3-optimizer-reference-v1`, sorted by code, with source/backend/version metadata, counts, elapsed metadata, input hash, and `effect_status=not_confirmed`, `external_gate=pending`. It is explicitly an unvalidated reference and cannot be converted into C2 allocation.
- Validate returned codes exactly equal requested unique codes; weights must be finite, nonnegative, have positive total, and sum to 1 within absolute tolerance `1e-8`. Reject invalid outputs; do not clip, renormalize, fill missing codes, or emit partial-success weights.
- Statuses: `completed_reference`, `backend_unavailable`, `invalid_input`, `solver_infeasible`, `search_exhausted`, `timeout`, `cancelled`, `backend_error`, `nonfinite_output`, `postcheck_failed`, `invalid_result`. `solver_infeasible` only follows explicit backend evidence. Budget exhaustion is `search_exhausted`, never inferred infeasibility. `invalid_result` is reserved for a malformed/corrupt stored result if result validation/recovery is implemented; do not synthesize persistence in this package.
- `max_evaluations` is a hard count. Record requested and actual counts. Deadline is cooperative, not a hard kill guarantee; use an injectable monotonic clock in tests. Check cancellation before backend invocation and at defined checkpoints; never accept late completion after timeout/cancel. No automatic retry or budget expansion. Explicit reruns need a new `request_id`; prior results remain unchanged.
- Backend exception is sanitized and mapped to `backend_error`; no partial output. A backend declaring unavailable is `backend_unavailable`. Capability metadata explicitly says supported method, version, and cancellation support.

## Deterministic scenario contract

File: `analysis/portfolio/scenarios.py`, pure functions, no clock/network dependency except explicit `as_of` input. Input includes unique codes, finite nonnegative reference weights summing to 1 within `1e-8`, explicit code-to-industry map, and typed scenario assumptions with IDs, date bounds, units, source label, and canonical hash.

Per-code shock in a scenario is exactly `market_shock + industry_shock[sector] + specific_shock[code]`; absent optional components are zero only when the scenario schema explicitly declares them absent. A missing required code/industry mapping or malformed/nonfinite input returns `data_incomplete` or `invalid_scenario` with reason codes, never silently fills missing data. Per-code contribution is `weight * shock`; portfolio shock is the deterministic sum of contributions in `code_asc` order. Do not clamp or call a scenario probability. Output has scenario-level and per-code results, input/assumption hashes, source, `not_modeled`, and `effect_status=not_confirmed`. Always list execution realities not modeled: slippage/market impact, fill failures/limits, suspension, T+1, taxes/fees, and actual liquidity/exit path.

## Fixed acceptance denominator: 25 tests

Exactly 25 independent, nonparameterized test functions; zero automatic skips. Each slot has an explicit assertion. Missing dependencies or blocked cases remain failures/blocked within the denominator. Do not aggregate counts across runs.

| # | Required case |
|---:|---|
| 01 | Protocol/capabilities: fake identity, schema, supported method and cancellation declaration |
| 02 | Invalid request is rejected before backend invocation |
| 03 | Canonical input hash is stable under ordering and changes for each decision-affecting input |
| 04 | Candidate ordering changes produce the same canonical result identity/order |
| 05 | Duplicate/unknown candidate codes reject before backend invocation |
| 06 | Output code set mismatch is `postcheck_failed`, no weights exposed |
| 07 | NaN/Inf output is `nonfinite_output`, no weights exposed |
| 08 | Negative, zero-total, or non-unit weights are rejected, never auto-normalized |
| 09 | Missing backend returns `backend_unavailable`, no fallback |
| 10 | `solver_infeasible` requires explicit backend infeasible evidence |
| 11 | Evaluation cap returns `search_exhausted`, actual count never exceeds cap |
| 12 | Backend exception is sanitized `backend_error`, no partial weights/secrets |
| 13 | Evaluation counter reconciles requested/called/completed counts exactly |
| 14 | Mid-run cancellation stops at checkpoint and preserves counts/status |
| 15 | Pre-cancelled request invokes backend zero times and returns `cancelled` |
| 16 | Fake-clock deadline returns `timeout`, rejects late success; no hard-kill claim |
| 17 | No implicit retries/budget expansion; explicit rerun has new ID, old result unchanged |
| 18 | Market-only scenario weighted arithmetic hand calculation |
| 19 | Industry shock applies only to mapped members |
| 20 | Single-code shock contribution and portfolio total hand calculation |
| 21 | Combined shocks use the defined sum formula and deterministic ordering |
| 22 | Scenario assumptions/source/date/units/hash preserved; no probability semantics |
| 23 | Missing required mapping/input is `data_incomplete`; missing never becomes zero |
| 24 | Nonfinite/unknown-code/unit/date-invalid scenario fails closed with reasons |
| 25 | Identical canonical inputs hash identically; output labels HRP/reference only, `not_modeled`, `external_gate=pending`, and `effect_status=not_confirmed`; cannot be passed as C2 allocation |

Acceptance requires 25/25 passed, zero skipped, process exit 0, all frozen hashes/provenance correct, guard network/protected-write/child attempts all zero with no blocked paths, and outputs only under the C3 run directory. This proves local synthetic contracts only. External optimizer integration and investment performance remain unverified.