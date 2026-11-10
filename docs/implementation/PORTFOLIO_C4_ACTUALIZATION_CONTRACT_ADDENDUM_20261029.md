# C4 fill-backed actualization contract addendum

Status: BINDING CLARIFICATION to `docs/implementation/PORTFOLIO_C4_TASK_CARD_20261029.md`; it narrows the missing evidence format for slots 17–20 and does not relax any acceptance slot. Synthetic fixtures only. No order creation, account access, trading, or production effect.

## Distinct result

Forecast/scenario output, label maturity, research simulation, and fill-backed actual P&L remain separate records. `evaluate_maturity` may report whether target labels are mature. A new pure domain operation `actualize_fill_evidence` reports fill-backed P&L and reconciliation; it must not infer fills from forecasts or scenarios. No fills or unreconciled evidence means `realized_net_pnl=null` and an explicit incomplete status.

## Explicit evidence case

The evaluator receives one JSON-compatible `actualization_case` with an explicit `as_of`, `currency`, nonnegative `cash_reconciliation_tolerance`, portfolio snapshot ID/hash, target date/session, calendar ID/hash, price basis, and these complete collections:

- `starting_state`: timezone-aware `observed_at` and `recorded_at`, source ref/hash, `cash_balance`, and a complete per-security position list of code, signed quantity, dated mark price and its source ref/hash/basis.
- `requested_deltas`: every requested positive-weight security exactly once, with code, signed target quantity delta and source ref/hash. This is a research accounting denominator only; the CLI never places or simulates an order from it.
- `fills`: immutable fill IDs, code, `side` (`buy`/`sell`), strictly positive quantity and price, nonnegative actual fees, currency, source ref/hash, timezone-aware observed/recorded times, target/session and basis identity.
- `cash_flows`: immutable IDs, signed amount, currency, kind (`external_capital` or `investment_income`), source ref/hash and timezone-aware observed/recorded times.
- `actual_costs`: immutable IDs and nonnegative actual non-fill cost amounts with currency, source ref/hash and timezone-aware observed/recorded times. A cost that duplicates a fill fee is invalid; estimated costs never enter realized P&L.
- `corporate_actions`: immutable IDs, code, signed quantity delta and signed cash-in-lieu amount (zero must be explicit), currency, source ref/hash, effective session, and timezone-aware observed/recorded times.
- `terminal_state`: target-session timezone-aware observed/recorded times, source ref/hash, ending cash, and a complete per-security list of code, signed quantity, dated terminal mark price, currency, basis and source ref/hash.

All event IDs must be unique. The requested, fill, cash-flow, cost, action, starting-position and ending-position counts remain visible. Missing or malformed rows are counted and make the case incomplete/invalid; never silently drop or zero-fill them. Every evidence timestamp must be at or before explicit `as_of`; the target session must be strictly past under the supplied calendar; all source, currency, security, calendar, session, and price-basis identities must match.

## Reconciliation and P&L

For each code, signed fill quantity is `+quantity` for buy and `-quantity` for sell. Expected ending quantity is starting quantity + signed fill quantity + corporate-action quantity delta. It must equal terminal quantity within the explicit quantity tolerance (if any; absent means exact equality). Requested residual quantity is requested delta minus signed fill quantity; preserve positive/negative residual and do not claim it filled. Residual holdings/cash remain as evidenced in terminal state.

Expected ending cash is starting cash + fill cash movements + all signed cash flows + corporate-action cash-in-lieu − actual non-fill costs, where buy movement is `-(quantity*price)-fees` and sell movement is `+(quantity*price)-fees`. It must reconcile to terminal cash within the explicit cash tolerance. Investment income remains investment performance; external capital flows are excluded from P&L.

`starting_nav = starting_cash + sum(starting_quantity * starting_mark_price)`.
`terminal_nav = terminal_cash + sum(terminal_quantity * terminal_mark_price)`.
`realized_net_pnl = terminal_nav - starting_nav - sum(external_capital_flows)` only when cash, quantity, evidence-time, identity, and denominator reconciliations all pass. Fill fees and actual costs are already reflected in cash and must not be subtracted a second time. Report gross trading movement, fill fees, actual non-fill costs, external capital flows, investment income, terminal cash, residual requested quantities, requested/filled/partial/unfilled member counts, and each reconciliation result separately. Any mismatch or absent fill keeps realized P&L null.

The actualization case is append-only evidence and must be hash-bound to its portfolio snapshot. The repository and CLI must validate this exact shape before commit or evaluation. No default times, cash, costs, prices, corporate actions, or reconciliation tolerance.
## CLI boundary

The CLI must keep label maturity and fill actualization as separate outputs. Expose an explicit `actualize-fills --root <absolute-local-root> --snapshot-id <id> --as-of <timezone-aware-time>` operation. It reads the full append-only evidence collection for the named snapshot, requires exactly one matching `actualization_case`, invokes the pure domain operation, and reports every requested/filled/partial/unfilled member plus evidence denominator. Missing case returns structured incomplete with null P&L; malformed, conflicting, future, or cross-snapshot evidence fails closed. The CLI must not calculate P&L or derive missing state fields. `show` may display the append-only actualization case, but must not claim it was reconciled unless the pure evaluator says so.
