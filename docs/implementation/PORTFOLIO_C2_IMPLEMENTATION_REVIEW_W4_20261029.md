# Portfolio C2 implementation review — W4

Date: 2026-10-29 (Asia/Shanghai)  
Review type: independent static source review only. No tests, Python execution, imports, runner, network, installation, or production access.

## Frozen inputs and reviewed source identities

| Artifact | SHA-256 |
|---|---|
| Frozen implementation card `PORTFOLIO_C2_TASK_CARD_20261029.md` | `147CE043331FEC57614546124306B19C0FBD21CBB5AB6023133AD6C9FEA699DB` |
| Interface revision 2 `PORTFOLIO_C2_INTERFACE_REVISION2_20261029.md` | `5EE9D3F6D066DB632E7982B5DED029517E9EF39FC2590E20580A4A1C86A0EC71` |
| Evidence revision 3 `PORTFOLIO_C2_EVIDENCE_REVISION3_20261029.md` | `B30F4210E96AE2F55E935BD2EB36F7AD9ECAA188A70F7D42FB1D94DEEC2746A1` |
| Risk revision 1 `PORTFOLIO_C2_RISK_REVISION1_20261029.md` | `B4E5E5A6C8AB601BB2B431935BBE454F9DA83A0BC76915A76938FDCDCDFE84B7` |
| `analysis/portfolio/risk_model.py` | `32C4BC1D9158AFC88723F176090AE941D2F9F3D0009E4FB01E76EB7BB1B724C1` |
| `analysis/portfolio/selection.py` | `82C6FF93967558D952BA0AC1E890271975B90F43814F962776283D64FE7787E9` |
| `analysis/portfolio/allocation.py` | `EF1894416C3A4679BC5DEA6001994A0279196FF554D0C70D9690A408A7CE0C63` |

These are the exact source hashes reviewed for this report. W1/W2 were previously stopped and independently rechecked. W3's revised stopped hash was read and reviewed in this pass.

## Findings

### W1 risk model — static review complete

- **R1 PIT/cutoff:** `as_of` is normalized to UTC; the session cutoff is derived in the explicit Asia/Shanghai offset and included in config identity. Return and reference dates after that local session date are rejected. Observation timestamps must be timezone-aware and no later than `as_of`.
- **R1 duplicates/conflicts:** conflicting same-code/date returns exclude the asset and retain row-level audit; identical duplicates collapse with audit. Invalid or conflicting reference dates are excluded from downside calculations. Counts distinguish raw, invalid, conflicting, duplicate, accepted, window, and excluded rows.
- **Variance:** after normalized rows are selected for the configured window, exact equality across all returns sets variance to `0.0`; nonconstant series use the sample variance sum of squared deviations divided by `n-1`. The later `asset_stats` calculation also retains the same `n-1` denominator for eligible nonconstant series.
- **Requested exclusions and top30 clarification:** the modeled universe is the ranked top 30 (`codes = modeled`). The new gate compares this universe with `eligible`, carries each modeled exclusion's reason codes into overall reasons, and sets `data_incomplete`. Candidates beyond the top30 remain `excluded_budget`/`truncation_codes` with full candidate counts and are outside this modeled-universe gate, so budget truncation alone is not mislabeled as missing risk data. This matches the frozen top30 clarification.
- **Downside semantics:** downside diagnostics are explicitly optional and non-gating, with policy/config identity recorded.
- **R3 pair/covariance contracts:** pair counts and audit are keyed by every code pair with exact common-session `n`, status, and reason; aggregate totals remain separate. Near-60 and long-120 diagnostics each carry their own pair counts/audit. Covariance retains its envelope in both branches: insufficient common dates use `matrix: null`, `data_incomplete`, and reasons; sufficient dates use the matrix and `ready`.
- **Estimator preservation:** Pearson uses exact common-date intersections and positive-variance checks. Covariance uses sample covariance with `n-1`; shrinkage remains `(1-shrinkage)S + shrinkage*diag(S)`. No estimator, window, or threshold changes were observed.

**Disposition:** No static blocker found for the R1/R3 items at the updated exact hash. The exact-constant zero-variance handling preserves the sample-variance denominator for nonconstant series; requested-exclusion completeness and the top30 budget clarification remain intact. Full raw-row reconciliation remains present. No runtime or behavioral-test evidence is claimed.

### W2 selection — static review complete

- Candidate ordering remains score descending then code ascending. Subset enumeration remains deterministic `itertools.combinations` under the declared evaluation budget.
- Normal and cash-only subsets retain parent `as_of` and deep-copied parent `input_refs`.
- Flat refs include candidate/risk/account IDs and hashes plus `account_input_hash`. `constraints_hash` hashes a deep copy with only `as_of` canonicalized to UTC microseconds `Z`.
- Snapshot instant comparisons accept equivalent timezone representations but reject naive timestamps and different instants. Body hashes remain checked.
- `request_hash` excludes only `search.cancelled`; risk/account/candidate evidence and other search inputs remain included.

**Disposition:** R2 W2 contract items statically match. C1/permutation/search acceptance behavior was not executed.

### W3 allocation and validator — static review complete at revised hash

- **R2 flat references:** `_flat_refs` requires the frozen candidate/risk/account ID-hash pairs and `constraints_hash`; account refs are nullable only for the explicit no-account mode. `_constraints_hash` canonicalizes only `as_of`. Allocator and validator bind risk ID/hash to the verified risk envelope, candidate ID/hash to the risk envelope's candidate refs, and account ID/hash to the verified original account. Direct refs are preserved and checked.
- **R3 locked holdings:** allocator and validator derive the complete code universe from selected/current holdings before risk group validation. Locked positive-weight holdings must be in the verified risk model's `eligible_codes`; `_risk_groups` also requires an actual group entry for modeled codes and checks that it agrees with the supplied classification. Missing locked coverage cannot produce a success status.
- **Previously reported P1 resolved:** the earlier stopped source used `codes` before assignment in `validate_allocation`. In the reviewed hash, `expected_codes = set(selected) | set(current)` and `codes = sorted(expected_codes)` are established at lines 782–783 before `_risk_groups` is called at line 806. The reported `UnboundLocalError` path is removed; no exception broadening was used to hide it.
- **Independent recalculation:** validator reconstructs account state from the verified original account, canonicalized constraints, embedded hash-checked risk evidence, and target weights. It recomputes cost from absolute position changes and cost schedule, cash from `1 - stock_total - cost`, and turnover from stock changes plus cash change. It checks `stock + cash + cost = 1`, position/lock/single/industry/risk-group/cash/total/turnover/cost residuals, and compares recomputed cash, cost, turnover, current weights, locked weights, and changes with serialized fields.
- **Status contract:** funded allocations can only be `research_preview`; no-account research can only be `feasible_research`; allocator sets either success status only after `validation.valid`. These statuses remain research-only and `effect_status` remains `not_confirmed`.

**Disposition:** No remaining static blocker found for the frozen R2/R3 W3 items at `EF189441...`. This does not establish runtime execution or acceptance behavior.

## Contract checklist

| Contract item | Result |
|---|---|
| Card and R1/R2/R3 treated as binding contracts | Reviewed against the frozen revisions above. |
| W1 PIT, conflict handling, row denominators, optional downside semantics | Static pass at W1 hash; no tests run. |
| W1 pair-level `n`/audit and covariance envelopes | Static pass at W1 hash; no tests run. |
| W2 flat refs, account hash, copied subset refs, UTC-equivalent instants | Static pass at W2 hash; no tests run. |
| W3 flat refs and constraints hash | Static pass at revised W3 hash. |
| W3 locked names require eligible codes and actual risk-group mapping | Static pass at revised W3 hash. |
| W3 independent account/cost/turnover/residual recomputation | Static pass at revised W3 hash. |
| Overall C2 independent review closure | **Static review closed; runtime/test acceptance remains unverified.** |

## Scope and limitations

This review is limited to source inspection against the frozen contracts. It does not establish successful execution, test coverage, synthetic acceptance, integration into the production checkout, investment performance, or supervisor approval. No tests, imports, or runners were run. The reviewed hashes identify the isolated working-copy source state; this report does not merge or deploy those changes.


