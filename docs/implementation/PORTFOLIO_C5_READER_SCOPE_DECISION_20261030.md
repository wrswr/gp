# C5 local reader scope decision — 2026-10-30

Supervisor implementation decision under the user's authorization to finish C5:

## User clarification — 2026-10-30

The user confirms that the candidate pool is the existing query-and-save research pool (随查随存), the account is simulated with no automated trading, and after-market prices are acceptable. Each portfolio request freezes an explicit pool roster and the available per-stock research evidence at a defined cutoff; this does not require an all-market screening run or imply all saved rows are eligible. Saved symbols without sufficient research stay in the requested denominator with missing/ineligible dispositions. Select a specific immutable version of each saved research record, preserving query/saved/available times rather than treating a later save as information available earlier.

After-market valuation must identify the actual price timestamp/trading date, source, receipt time and adjustment basis. Prefer the latest eligible completed-session close with its real date; do not present a stale or suspended security's older price as today's close. This is research valuation and simulated account analysis, with no order execution. Price-basis compatibility with protected C1 requires an explicit adapter/contract revision and tests, not relabeling close as live quote. The candidate-pool source is not limited to W4: the existing query-and-save source is the primary desired path; W4 is only an optional explicitly identified pool.

- Initial supported cohort is one explicit immutable **query-and-save** history record, not the full market. Use `source_id=query-save:<history-id>` and `source_kind=batch`; preserve that record's submitted roster denominator. A legacy saved record without the new complete roster/version envelope remains incomplete. W4 `candidate_pool` is optional, never an implicit fallback. No `latest` fallback, source widening, or opportunity-score substitution.
- Server-controlled local writer receipts may establish internal research provenance only when producer, tenant, timestamps, raw references/hashes and complete roster can be independently checked. Caller-supplied self-hashes cannot establish that provenance. Missing evidence remains blocking.
- Paper accounts may be read from the existing tenant SQLite database only. No creation/migration/quotes/ensure_account, historical-state inference, or invented available/locked quantities. Missing available quantities or valuation evidence remains explicit incomplete data; no assumption of zero locked quantity has been approved here.
- Local OHLCV daily close is not relabeled as quote. C1 price-basis semantics remain protected. W0 rights, timestamp semantics and market valuation contract must be satisfied before such a price can become ready.
- First implementation increment is side-effect-free local reading and diagnostics under an explicit authenticated tenant root/run/as_of. It must preserve missing/invalid denominators and cannot claim C5 end-to-end readiness. Existing protected C1-C4 sources are not changed by this decision.

Reference: `PORTFOLIO_C5_READER_CONTRACT_GAPS_20261030.md` SHA256 `38D082D113A1DD9B8D60C822CF24F8CF4015F84D1C8ACCF50EBFABB6007A2C24`.
