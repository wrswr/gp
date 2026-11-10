# Portfolio C2 contract review — W4

Date: 2026-10-29 (Asia/Shanghai)  
Scope: static review of the C2 interface proposal against strategy plan §6, the C1 frozen public contract, and `analysis/trading_plan.py`. This is a contract review only; it is not implementation authorization or business acceptance.

## Inputs and hashes

| Artifact | SHA-256 / observed status |
|---|---|
| `lab_tmp/portfolio_c2_20261028/c2_interface_test_proposal.md` | `7066CE384BF7F35E5228FE4D77F50F9F36065DEBFBE7428D3F19CCA460BABD21` |
| `docs/research/LUMO_BATCH_PORTFOLIO_STRATEGY_FEASIBILITY_20261028.md` | Present in the isolated working copy; the presumed sibling path outside that copy does not exist. Section 6 was read from the working copy. |
| `docs/implementation/PORTFOLIO_C1_TASK_CARD_20261028.md` | `114873F41EF0B66D18E3C453F4F22374D531DB223F428DB4375A27886752887F` |
| `analysis/trading_plan.py` | `8BF88980B67D3BA0EE28F208C632818CA0F682AEBA8EE255D8192469267EC5A7` |

No tests, imports, business-code probes, dependency installs, network calls, or source edits were performed.

## Review conclusion

The proposal has the right high-level separation: point-in-time risk input, deterministic bounded selection, a weight baseline, independent validation, and distinct `search_exhausted`/`timeout`/`data_incomplete`/`solver_infeasible` states. It is not yet a freeze-ready interface contract. The public signatures omit the exact policy snapshot, risk dates/diagnostic matrices, selected locked holdings, weight/turnover units, solver-free projection method and residual equations, as well as machine-readable status detail. The numerical policy settings and case denominators also remain explicitly unfrozen.

Below is the smallest concrete contract I recommend freezing before implementation. All percentage-valued policy fields should be normalized to fractions in the C2 JSON contract; do not pass the `trading_plan.py` tuple’s percentage numbers through as fractions without dividing by 100.

## Exact contracts to freeze

Use JSON-compatible dictionaries, UTC aware ISO-8601 instants, six-digit canonical codes, sorted arrays/maps, no implicit clock, and deterministic hashes. Every result has `schema_version`, `snapshot_id`, `input_hash`, `as_of`, `status`, `reason_codes`, `input_refs`, and `effect_status: "not_confirmed"`. All references to C1 must include its `snapshot_id` and `input_hash`; C2 must reject a changed body under an unchanged hash.

### `risk_model.py`

```python
build_risk_model(*, candidate_snapshot: dict, returns: dict, as_of: str,
                  config: dict) -> dict
```

Freeze these inputs:

```text
config = {
  "window_observations": 120,
  "min_pair_observations": 60,
  "min_asset_observations": 60,
  "return_basis": "simple_close_to_close_total_return_v1",
  "outlier_policy": "reject_nonfinite_only_v1",
  "covariance_estimator": "sample_covariance_v1",
  "risk_group_method": "connected_components_abs_corr_threshold_v1",
  "risk_group_abs_corr_threshold": <required finite [0,1] value>,
  "risk_group_min_pair_observations": 60,
  "tie_break": "lexicographic_code_v1",
  "diagnostics": ["near_60_v1", "long_120_v1", "down_market_common_v1"],
  "down_market_reference": {"series_id": <required>, "source_id": <required>},
  "annualization_periods": 252
}
```

The threshold and whether the 60/120 values become the official first-run settings require explicit supervisor freeze; 60/120 are engineering starting candidates, not validated optima. `returns` is a code-keyed mapping to rows `{date, return, observed_at, basis, source_id}`. `date` is a canonical market session date, `observed_at` is an aware instant no later than `as_of`, all rows use the exact configured basis, and the return is a finite decimal fraction (e.g. 0.01 = 1%). Same-date duplicate rows with identical normalized content collapse to one; conflicting duplicates exclude that asset/date and produce row-level audit. Do not forward-fill missing sessions or use price carry to synthesize zero return.

Return at minimum:

```text
eligible_codes: sorted list[str]
dates_by_code: dict[code, list[date]]
pair_counts: dict["CODE1|CODE2", int]
correlations: dict[pair, float|null]
covariance: {"codes": list[str], "matrix": list[list[float|null]], "unit": "daily_return_fraction_squared"}
asset_stats: {code: {"n": int, "mean_daily": float|null, "vol_daily": float|null,
                     "vol_annual": float|null, "status": str, "reason_codes": list[str]}}
risk_groups: [{"group_id": str, "codes": list[str], "edges": [pair]}]
diagnostics: {"near_60": ..., "long_120": ..., "down_market_common": ...}
excluded: [{"code": str|null, "date": str|null, "reason_codes": list[str]}]
counts: {"candidate_requested_raw": int, "candidate_unique": int,
         "candidate_eligible": int, "return_rows_raw": int, "return_rows_accepted": int,
         "return_rows_rejected": int, "asset_eligible": int, "asset_excluded": int,
         "pair_total": int, "pair_valid": int, "pair_unavailable": int}
```

Pair statistics use only the exact date intersection for that pair and require at least the frozen pair minimum. Correlation is Pearson on those synchronized daily returns. Sample covariance uses the same intersection and denominator `n-1`; output must disclose each pair's `n`. A non-finite/constant column has `null` correlation and covariance entries, never zero. If any selected/eligible pair needed by the configured risk constraint is unavailable, downstream selection/allocation must return `data_incomplete`; standalone single-name inverse volatility is allowed only when that name passes `min_asset_observations` and has finite strictly positive sample volatility. Risk groups are connected components over edges `abs(correlation) >= threshold`; missing edges are not edges and do not imply diversification. Since missing pair data cannot establish the absence of shared risk, callers enforcing a max group count/weight must fail closed if any relevant pair is unavailable.

The “near” and “long” diagnostic values must each carry their own `window_start`, `window_end`, `n`, status, and pair map; down-market diagnostics use only common dates where the frozen reference series has return `< 0`, and disclose those dates/count. Missing reference data yields diagnostic `unavailable`, not a substituted market series. `status` is `ready` only if every requested candidate has an explicit eligible/excluded result and required diagnostics/pairs are complete; otherwise `data_incomplete`. Store row-level reasons; do not silently omit short history.

### `selection.py`

```python
select_candidates(*, candidate_snapshot: dict, risk_model: dict,
                   account_snapshot: dict, constraints: dict, search: dict) -> dict
```

Freeze `constraints` fields: `max_positions`, `min_positions`, `max_total_weight`, `max_single_weight`, `max_industry_weight`, `max_risk_group_weight`, `min_cash_weight`, `max_turnover`, `max_cost_weight`, `correlation_pair_policy`, `unknown_industry_policy`, `existing_position_policy`, `locked_position_policy`, `tolerance_abs`, `weight_precision`. Fractions are decimal [0,1]. `max_total_weight` must be no greater than `trading_plan` total cap. Single/industry caps must be no greater than its single/sector caps, except where the caller explicitly supplies stricter values. Industry unknown is one shared `unknown` bucket, not a unique bucket per symbol. Multi-label industry is rejected unless a deterministic primary industry field is provided; overlapping themes do not create separate sectors.

The `policy_ref` input must be frozen as `{level, source_as_of, partial, total_cap_pct, single_cap_pct, sector_cap_pct, risk_budget_pct, entry_allowed, policy_source}`. Semantics are copied from `market_plan`: stale/missing/degraded market index makes level `unknown`; partial index coverage downgrades `risk_on`/`neutral` to `caution`; `unknown` has total/single/sector caps 0 and disallows new entry. Existing locked holdings remain represented even if they already exceed the cap; report `existing_constraint_conflict` and allow cash/zero additions, never imply the old position is made feasible by selection.

Initial ordering: eligible new candidates by score descending, canonical code ascending; score is ranking metadata only. A candidate without valid C1 assessment/score is excluded. Existing unlocked holdings that are retained need an explicit `retain_existing` flag and reason. Search input is `{algorithm: "bounded_replace_v1", max_evaluations: positive int, deadline_ms: positive int, seed: null, ordering: "score_desc_code_asc_v1"}`. No randomized choice is used. Count one evaluation for each complete proposed set, including infeasible proposals; expose `evaluations`, `max_evaluations`, `elapsed_ms`, `last_complete_evaluation`, and deterministic `search_trace_hash` (not wall time in identity unless timeout outcome itself changes).

Status rules: `ready` means a feasible set was found and deterministic search completed under its declared stop condition; it does not imply global optimum. `search_exhausted` means the evaluation budget ended before the defined finite neighborhood was exhausted and at least one feasible set exists; return the best feasible incumbent and mark `optimality: "not_proven"`. `infeasible` may mean only a directly checkable static contradiction, e.g. `min_positions > max_positions`, required positions exceed max_positions, or frozen bounds are arithmetically inconsistent; include a minimal conflicting constraint set. It is not `solver_infeasible`. `solver_infeasible` is reserved for a later actual solver with a certificate/status recognized by its adapter. If no feasible set is found within the bounded search, return `search_exhausted` plus `feasible_incumbent: false`, not mathematical infeasibility. `timeout` is only a deadline stop and must preserve whether a feasible incumbent exists. Missing/as_of-inconsistent C1 or required risk pairs => `data_incomplete` before search. If all new candidates are excluded and zero new positions are allowed, an all-cash proposal is a valid incumbent; if `min_positions > 0`, return explicit infeasibility only when the contradiction is static, otherwise search exhausted.

Return `selected_codes`, `retained_positions`, `exclusions`, `evaluations`, `budget`, `stop_reason`, `optimality`, `feasible_incumbent`, `conflicts`, `input_refs`, and `status`.

### `allocation.py`

```python
allocate_portfolio(*, selection: dict, risk_model: dict, account_snapshot: dict,
                    constraints: dict, method: str) -> dict
validate_allocation(*, allocation: dict, account_snapshot: dict,
                    constraints: dict) -> dict
```

Freeze units: `target_weights` are decimal fractions at full precision; only serialized display fields are rounded. `cash_weight = 1 - sum(stock target weights)` before display rounding. Existing holding weight is `market_value / equity`; locked weight is `locked_market_value / equity`. An unlocked target below its existing value implies a sell; a locked holding's target is at least its locked weight. If locked weights alone violate a single/industry/group/total cap, emit the violation and return infeasible/data-incomplete status; do not fabricate a sale. If account is missing, equal-weight/inverse-volatility may return a research-only normalized model portfolio with `account_status: "not_provided"`, `cash_weight: null`, `turnover: null`, and no currency/order quantities. It cannot claim a funded, constraint-feasible account allocation.

Define turnover as `0.5 * sum_i(abs(target_weight_i - current_weight_i))` over all names, including names entering/leaving the portfolio; locked quantities are in both current and target exposure and cannot be traded. Define estimated transaction cost weight as `sum_i(buy_weight_i * buy_cost_rate_i + sell_weight_i * sell_cost_rate_i)`. Rates are required finite nonnegative decimals and carry `source_id`, `effective_at <= as_of`, and `schedule_id`. If cost schedule or current quote is missing, cost and turnover-dependent feasibility are `null`, and status is `data_incomplete`; do not assume zero. C2 proportional turnover does not claim executable shares: lot-size, T+1, liquidity and fill constraints are explicitly `not_modeled` until C3/execution scope.

### Deterministic no-library constraint projection

For equal-weight and inverse-volatility reference vector `r` (stocks plus cash), use Euclidean projection `min 1/2 ||w-r||_2^2` over a frozen convex set. Start with hard constraints `w_i >= lower_i`, `w_i <= upper_i`, `sum(w)=1`, `cash >= min_cash`, single-stock bounds, industry/group sum bounds, and total-stock cap. For locked holdings `lower_i = locked_weight_i`; for selected new symbols lower is 0. Define an ordered list of halfspaces `a_j·w <= b_j` and equality `1·w=1`. Use Dykstra cyclic projections in fixed order (stock-code bounds, cash bound, sorted industry constraints, sorted risk-group constraints, total-stock cap, equality last), with one correction vector per set; freeze `max_cycles=10000` and `projection_tolerance=1e-10` as numeric engineering defaults. Projection onto a halfspace is `x - max(0,(a·x-b)/||a||²)a`; equality projection is `x - ((1·x-1)/n)1`. Reject zero-norm constraints. Check cancellation/deadline only between full cycles. This is a deterministic convex projection method, not proof of infeasibility when it does not converge.

Return `projection: {algorithm: "dykstra_halfspace_v1", cycles, converged, correction_norm, order_hash}`. If not converged within the cycle/deadline budget, status is `projection_not_converged` or `timeout`, never infeasible. After projection, independently recompute all residuals from the serialized full-precision weights:

```text
sum_residual = abs(sum(stock_weights) + cash_weight - 1)
negative_weight_residual = max(0, -min(all_weights))
single_residual_i = max(0, w_i - single_cap_i)
industry_residual_g = max(0, sum(w_i for i in g) - industry_cap_g)
risk_group_residual_h = max(0, sum(w_i for i in h) - risk_group_cap_h)
cash_residual = max(0, min_cash - cash_weight)
total_residual = max(0, sum(stock_weights) - total_cap)
lock_residual_i = max(0, locked_weight_i - w_i)
turnover_residual = max(0, computed_turnover - max_turnover)
cost_residual = max(0, computed_cost_weight - max_cost_weight)
```

`validate_allocation` must re-derive these values and pass only when every residual `<= tolerance_abs`, every required input/provenance is complete, and no locked/cap conflict exists. Return every named residual, tolerance, violated constraint identifiers, `recomputed_turnover`, `recomputed_cost_weight`, and `status`. Do not call an optimizer's `success` flag sufficient. Round only after validation; if an external display rounding would violate a constraint, either keep higher precision in the machine contract or report the residual/violation rather than silently repairing with clip-and-renormalize.

### `trading_plan.py` compatibility

`POLICIES` values are percentages `(total, single, sector)`, not weights, and do not set a minimum cash target. `market_plan` computes current invested amount from market values over `total_equity`; headroom is also capped by cash/equity. The C2 adapter must use C1's matching account snapshot and must not substitute `avg_cost`, missing quote, or cash=0. The `unknown` tuple `(0,0,0)` means no new allocation budget; do not reinterpret it as “zero existing position” or a forced sale. `entry_allowed` is false for unknown/stale/degraded market state. Partial coverage downgrades optimistic levels to caution. The policy cap is a ceiling; it is not an instruction to deploy the full amount. Freeze whether `total_cap_pct` maps to `max_total_weight` and whether `risk_budget_pct=0.5` has any C2 meaning; the proposal currently carries neither field nor mapping. Recommended minimal rule: do not consume `risk_budget_pct` in C2 until a separately defined risk unit/stop-distance model exists.

## Cross-cutting gaps to close before C2 freeze

1. **PIT and correlation:** Proposal has `observed_at`, basis and source, but not a market-session calendar/version, explicit canonical return date semantics, total-return/corporate-action basis version, source revision identity, or rule for duplicate session rows. `as_of` alone does not prove a row was available at the decision cutoff. Require `observed_at <= as_of`, session date <= local cutoff session, source revision/provenance, and no forward-fill. Return pair-specific `n` and missing reasons; do not call an asset diversified when a needed pair is unavailable.
2. **Shrinkage / outliers / group semantics:** “shrinkage method version, outlier rule, group threshold and ordering” are placeholders without algorithms. C2 mock baseline can freeze `sample_covariance_v1` and reject nonfinite only; that is not shrinkage. If the strategy requires shrinkage, name the exact estimator and parameters (e.g. a fully specified Ledoit-Wolf version/target/intensity contract) and include it in identity. Define correlation group as connected components and define the absolute-correlation threshold. Do not imply exact industry relation from unknown labels.
3. **Diagnostics:** Proposal says report near/long/downside but supplies only one `window=120`; add separate 60/120 windows, down-market series identity and dates, counts, and explicit unavailable states. No negative correlation should be represented as a persistent hedge.
4. **Projection and arithmetic:** “Simple clip then renormalize forbidden” is correct, but no C2 no-library method or residual contract is specified. Freeze the deterministic projection and independent formulas above, or explicitly defer constrained projection and return only unconstrained reference weights with no feasibility claim.
5. **Locks, existing exposure, turnover and costs:** Require per-position current/locked market value and quote refs from C1; distinguish locked exposure from sellable exposure; include existing names in caps/industry/groups and in `target-current` turnover. No transaction cost schedule is given. Missing price, cost rate, account equity or as_of match must make funded feasibility `data_incomplete`; never default costs to zero.
6. **Search outcome semantics:** `search_exhausted` currently ambiguously states whether an incumbent exists. Distinguish bounded neighborhood exhausted vs evaluation budget exhausted; return `feasible_incumbent`, `evaluations`, and `optimality`. Do not say solver-infeasible without a solver certificate. A static contradiction may be called `infeasible` only with a minimal constraint core. `timeout` includes incumbent availability and the last completed evaluation.
7. **Policy alignment:** Add the market policy snapshot and exact mapping from percentage caps to fractional portfolio constraints. Preserve unknown/partial/degraded behavior from `market_plan`; do not override user max/mins. `unknown` blocks new purchases but does not liquidate locked holdings or turn missing data into a feasible zero-risk portfolio.
8. **Identity and denoms:** Include sorted C1 refs, return data hash/source revision, config and policy versions, constraints, search budget/order/method, projection version/tolerance, transaction-cost schedule, and output precision in each relevant hash. Separate raw request count, unique valid code count, invalid and duplicate requests, usable assets, valid/unavailable pairs, raw return rows and rejected/conflicting rows. “All inputs present” must be a checkable denominator, not a boolean without counts.
9. **Feasibility vocabulary:** Define common statuses and precedence before implementation: `data_incomplete` for missing/contradictory evidence; `infeasible` only for directly proven static contradiction; `search_exhausted` for bounded combinatorial search without global proof; `projection_not_converged` for iterative projection budget; `timeout` for elapsed deadline; `solver_infeasible` reserved for solver-backed certified results in a later scope. Any residual above tolerance prevents `ready`.
10. **Frozen acceptance cases:** Turn each proposal case into named cases with exact expected status, key fields, denominator and hand-calculated expected values. The proposal names useful slots but does not give counts or expected exact outputs; the supervisor must freeze those before assigning implementation/testing.

## Recommendation to the C2 card owner

Freeze the exact signatures and fields above, choose the still-open numeric values (`risk_group_abs_corr_threshold`, cost rates/budget, single/industry/group caps, cash floor, max/min count, turnover cap, tolerance, precision, search budget/deadline, outlier/shrinkage policy), and specify case-by-case denominators. Mark C2 as research-only, with proportional weights rather than executable shares. This review does not authorize business implementation or tests.
