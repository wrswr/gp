# C4 independent implementation review — W4

Date: 2026-10-29 (Asia/Shanghai)  
Review mode: static source inspection only; no tests, imports, runner, or execution.

## Frozen identities inspected

| Artifact | SHA-256 |
|---|---|
| C4 task card `docs/implementation/PORTFOLIO_C4_TASK_CARD_20261029.md` | `B907F07843973DD101F2F9E65CC7D49F4777C7630511E06E615E4A560025AC1C` |
| Interface proposal `lab_tmp/portfolio_c4_20261029/c4_interface_test_proposal.md` | `DB03F1E9F0374D9B3C3E5CE8AA52F017A0AB52FD1E83CA00179F310EB260E1BB` |
| Implementation ledger `docs/implementation/PORTFOLIO_IMPLEMENTATION_LEDGER_20261028.md` (dispatch snapshot) | `5FC1498FED7EFAE5807AE6801729025BDD3202489B04998F9815B2E748866C10` |
| `analysis/portfolio/forecast.py` | `B00C7990B63DCC240A384FB8F24B5797EC56A9F021313130CD417C3934E5EFA9` |
| `data_store/portfolio_snapshot_repo.py` | `B209E5379E86C7E3AC460E4793C57665A07EA71EE1B71ABDB278D94CBFE5A34E` |
| `scripts/research_portfolio.py` | `5AD5C446481D1B694BB87ABB893FE2D6969B34BBA56EB08D9394BEC1008C7946` |

The task card and proposal hashes match their frozen values. Findings below are against these exact source hashes.

## Findings

### [P1] Forecast evidence hashes/schema are not verified

`analysis/portfolio/forecast.py:127-139, 168-208` verifies the C2 allocation and assumption snapshots, but forecast rows only need nonempty `forecast_id` and `content_hash` (`:183-195`); no forecast schema is checked and the row body is not hashed against `content_hash`. Arbitrary or altered forecast bodies with placeholder IDs/hashes can enter alignment and contribute to the aligned identity. This misses the card's explicit evidence identity/hash/schema validation. **Minimum correction:** verify the source forecast schema and recompute/validate its canonical identity/hash before accepting the row; preserve failures in the invalid denominator.

### [P1] Different cutoff/horizon groups can be labeled complete subsets

`align_member_forecasts` groups individually valid members by cutoff/horizon/target (`forecast.py:212-230`) but sets `data_incomplete` only for `incompatible` or `invalid` rows. If requested members have valid forecasts at different horizons or cutoffs, they form separate partial groups with no incompatible member; the overall status can remain `aligned_reference`. `aggregate_scenarios` marks a result `is_subset` but still returns `scenario_reference` unless aligned status was already incomplete (`:271-280`). This contradicts the rule that horizons/cutoffs remain separate and any subset reference is explicitly incomplete and excluded from full-portfolio evaluation. **Minimum correction:** compute requested/compatible coverage per group (horizon/cutoff) and mark partial groups/results incomplete; expose per-group requested, compatible, missing, and covered-weight denominators.

### [P1] Assumption provenance and cash-return evidence are not enforced

`_verified_snapshot` (`forecast.py:127-139`) checks schema/hash identity only. `align_member_forecasts` uses calendar target fields and adjustment basis but does not require their source/effective-time provenance, nor source/effective time on cash and cost assumptions (`:141-165`). `aggregate_scenarios` accepts `cash_returns` as an unversioned scenario-ID-to-number mapping (`:238-263`) and reads cost only as a number (`:257-258`); a negative finite estimated cost is also accepted. The card requires explicit versioned calendar, adjustment, cash-return, and cost inputs with source/effective time, and unknown/missing values fail closed. **Minimum correction:** validate required identity/source/effective/unit fields for each assumption, bind cash returns to a versioned cash assumption, and reject negative costs.

### [P1] Maturity cutoff is not bound to the session calendar

`evaluate_maturity` decides whether the target date passed using `target_day >= cutoff.date()` (`forecast.py:398-405`), where `cutoff` is UTC. The maturity identity passed by CLI (`scripts/research_portfolio.py:316-327`) omits the calendar identity/timezone/session, although alignment groups by calendar hash. The source watermark is compared only as a date to target. For non-UTC session calendars this can delay or misclassify maturity and does not prove completeness through the target session. **Minimum correction:** carry the verified target calendar/session identity into maturity evaluation and compare the target session and watermark under that calendar at the explicit cutoff.

### [P1] Fill-realized maturity does not calculate realized P&L or reconcile partial fills

In `evaluate_maturity`, `fill_realized` checks only event presence, timestamps, and numeric fields (`forecast.py:483-506`); a mature response returns the placeholder string `"see_fill_and_cost_evidence"` instead of net realized P&L (`:559`). CLI calls this evaluator directly with events (`research_portfolio.py:344-357`) and never calls `_fill_actualization`. The separate `_fill_actualization` (`forecast.py:567-595`) requires aggregate cash flow/terminal values, does not bind fills to codes/starting target quantities, and does not expose the residual unfilled/cash reconciliation required for partial fills. **Minimum correction:** make fill-realized maturity invoke an independently checked fill/cost/cash-flow calculation, retain per-member filled/unfilled quantities and residual cash, and never label a record realized/mature without that reconciliation.

### [P1] Repository append serialization is process-local only

`data_store/portfolio_snapshot_repo.py:16, 221-260` protects read-count-ordinal-write with a module `threading.RLock`, which does not serialize separate processes. Two processes can both read the same chain length, choose the same next ordinal/predecessor, and atomically create distinct event files; both appends can return while the resulting chain fails `_verify_chain` (`:214-219`). This violates the concurrency slot requiring safe serialization or rejection. **Minimum correction:** use a root-contained inter-process lock or an atomic compare-and-append primitive around chain read, ordinal selection, and commit; on contention, reject before any conflicting append becomes successful.

### [P1] Repository API permits events without required provenance

CLI `_append_review` checks that event type, timestamps, source ref, and source hash keys exist (`scripts/research_portfolio.py:247-269`), but public `append_event`/`append_maturity_label` pass records directly to `_append` (`portfolio_snapshot_repo.py:221-284`), which adds repository identity/chain fields without validating those required evidence fields or their values. Callers bypassing CLI can persist provenance-free evidence that the card says every event/label must bind. **Minimum correction:** enforce event/label schema, nonempty source refs/hashes, and timezone-aware recorded/observed times in the repository API itself before append.

### [P1] CLI maturity silently omits malformed groups

`scripts/research_portfolio.py:309-315` continues past groups with missing/empty member lists or no first forecast, and later returns `status: evaluated` for any remaining evaluations (`:362-374`). The omitted group/horizon is not represented in a denominator or failure result. A malformed or incomplete aligned snapshot can therefore produce a seemingly successful partial maturity response. **Minimum correction:** fail closed or emit an explicit incomplete group result and reconcile expected versus evaluated group/horizon counts; never silently skip a requested group.

### [P2] CLI exception handling does not cover all malformed stored structures

`main` structures only `CliFailure`, `RepositoryError`, `OSError`, `TypeError`, and `ValueError` (`scripts/research_portfolio.py:409-419`). The unchecked group operations above can raise `AttributeError` (for a non-mapping group/member) and escape as a traceback instead of a structured nonzero JSON error. **Minimum correction:** validate nested group/member shapes before access and map expected malformed-input failures to `CliFailure` (do not blanket-catch programming errors).

## Disposition

Independent static review is **not closed**. The findings above identify contract gaps in evidence identity, group denominators, session maturity, fill actualization, repository concurrency/provenance, and CLI fail-closed behavior. At the time of that review, no source had been changed and no test, import, or runner had been executed.

## Implementation delta after review — 2026-10-29

Following the user's explicit authorization to implement without running tests, the C4 source paths were edited. The previously frozen hashes above identify the reviewed baseline, not these current working files:

| File | Current SHA-256 |
|---|---|
| `analysis/portfolio/forecast.py` | `A70F8A783F18B59600EFBF94536F7E4A4B85058B1C21E60B0364990D21EF362F` |
| `data_store/portfolio_snapshot_repo.py` | `1A67D1CFA36A5022D4CD158B90A072D709EE8FA6A1BC3E80E9B82F9FB3B25190` |
| `scripts/research_portfolio.py` | `C973F088A357877A10D9D48A14905231D59CE50E6FD8198BAE0B6D48D9D1F6DE` |

The implementation delta aligns the fill actualizer with the repository's accepted field names (`quantity_delta`, typed event IDs, `ending_cash`, `mark_at`, and `basis`); requires the requested security set to match the positive-weight C2 allocation stored in the snapshot; verifies aligned-result and cash-return hashes and assumption effective times; and makes missing/future evidence or an empty fill collection keep realized P&L null. The repository now requires and validates the actualization session timezone, quantity tolerance, terminal identity and snapshot member denominator. The CLI also structures numeric overflow failures.

These changes have **not** received independent review against the new hashes and have **not** been tested or executed. Findings are therefore pending re-review, not marked closed; C4 acceptance remains gated.

