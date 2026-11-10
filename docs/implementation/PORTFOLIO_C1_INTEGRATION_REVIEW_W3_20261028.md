# Portfolio C1 integration review — W3

Date: 2026-10-28 (Asia/Shanghai). Status: **static integration review complete for the frozen W1/W2 snapshots; no runtime tests performed**.

## Scope, ownership, and evidence

- Reviewed C1 card `docs/implementation/PORTFOLIO_C1_TASK_CARD_20261028.md`, SHA-256 `114873F41EF0B66D18E3C453F4F22374D531DB223F428DB4375A27886752887F`, and its source plan `docs/research/LUMO_BATCH_PORTFOLIO_STRATEGY_FEASIBILITY_20261028.md`, SHA-256 `51A94F859D909E13F0E37D8ED6D458E6E4DEC8DBA6608C6B35CC9EF940647ACE`.
- W3 did not edit implementation sources. The sole W3 write path is this review document.
- W2 reported that `webui/services/portfolio_snapshot_service.py` is stopped at SHA-256 `DAEC4E66D6ACFBA9D7F939BDB5D38CFFE2F057A23EEB2E3672E2773EECD3C58A`; W3 independently observed the same SHA before reading the file.
- Process limitation: W4 had previously written the W2 service path outside its read-only review assignment. That source was frozen during ownership resolution and later reworked/stopped by W2. W4 cannot be treated as an independent reviewer of source it touched. W3's review is against the current W2-reported byte snapshot; the ownership history remains part of the review context.
- The initial W2-only pass preceded W1's final freeze and was marked preliminary. The frozen-contract review below supersedes that interim status. No test, Python, provider, live service, browser, or runner was used by W3.

## Existing batch behavior and truncation points

1. `webui/services/analysis_jobs.py:74-112` normalizes requested batch codes, then retains only `stock_codes[:100]`. This is an input/job limit, so a future portfolio candidate snapshot must retain the raw requested count and flag any upstream truncation rather than treating the retained 100 as the user's complete universe.
2. `webui/core.py:4867-4921` builds the main review display from `result_df.head(limit)` with default `limit=50`. `_run_batch_analysis_job` iterates the full `result_df` to build assessed candidate rows (`core.py:5409-5446`) and saves full result artifacts, but the returned UI `stocks` list is the bounded display view (`core.py:5673-5687`) with `stocks_truncated` indicating when rows were omitted. C5 must not derive a supposedly complete candidate snapshot from that display list; it should consume a complete frozen job roster/result or explicitly mark the snapshot incomplete and preserve the source total.
3. The condition screener is another bounded source. `webui/services/stock_screener_service.py:615-630` caps technical/quant evaluation at `TECH_CAP` and records a note; `:724-736` separately reports `total_matched` and applies the caller's result `limit`. C5 must carry these coverage/cap indicators into `source_total`/`complete`, not silently treat returned rows as the entire evaluated universe.
4. The current live batch entry is `POST /api/batch-analysis/start` (`webui/robyn_app.py:1175-1185`, template caller `stock_analysis_home.html:4984-5003`). This only starts the existing batch job; it does not call the C1 snapshot facade.

## Account and price side effects to avoid

- Existing `_cc_holdings()` calls `PAPER_TRADING_SERVICE.account_summary()` and then `positions()` separately (`webui/core.py:157-160`), so those reads are not one frozen account/position/quote view.
- `PaperTradingService.account_summary()` calls `ensure_account()` (`webui/services/paper_trading_service.py:227-229`). `ensure_account()` reads the account and inserts a default paper account when none exists (`:196-205`); this is a write side effect and must not serve as a read-only portfolio snapshot source.
- `PaperTradingService.positions()` reads the position rows, invokes the quote provider via `_quotes()`, and on missing or non-numeric quote falls back to `avg_cost` as `last_price` (`:257-285`). This can trigger external quote work and makes cost basis look like a current mark. The C1 reader must instead return a single injected account/positions envelope and leave price evidence to the separate price reader; no quote or cost fallback should be inferred by the facade.
- A one-call `account_reader()` invocation by the facade is necessary for the contract but cannot itself guarantee the reader implementation is atomic. The eventual C5 reader should read account and positions from one consistent read boundary, avoid `ensure_account`/`account_summary`/`positions`/quote calls, and return `None` for an absent account rather than creating one.

## Static review of W2 facade

At observed service SHA `DAEC4E66D6ACFBA9D7F939BDB5D38CFFE2F057A23EEB2E3672E2773EECD3C58A`:

- Imports only the four C1 public contract functions (`build_candidate_snapshot`, `build_price_snapshot`, `build_account_snapshot`, `canonical_hash`); no `webui.core`, JobStore, paper-trading service, database connection, or provider default is imported.
- `capture()` validates source identity/kind/as-of and max-age via pure contract builders before reader callbacks. Candidate, account, and price readers each have one call site. Reader inputs/results and the returned aggregate are deep-copied.
- The code union contains raw candidate requests and position codes. A pure empty price snapshot supplies normalized keys, sorted before the single price-reader invocation. The actual price snapshot receives the original union, preserving invalid/duplicate request evidence for the contract.
- Reader errors are stage-coded; quote-reader exceptions also create per-code `raw_error` records. An account-reader failure produces no positions/account and therefore cannot be mistaken for an empty successful account. Candidate validation errors attempt to preserve the captured raw request cohort with `complete=False`; price/account builder errors have stage-specific incomplete fallbacks.
- No hidden `[:N]` candidate slicing appears in this facade. The facade itself is only an injectable foundation. It does not connect the batch/screener route or page, persist snapshots, or establish live product availability.

These observations were reconciled against the frozen W1 contract SHA below: child success status is `ready`; canonical UTC `as_of` is propagated; candidate fallback preserves the captured request cohort where available and marks it incomplete; and error fallbacks do not make aggregate account equity ready.

## Future C5 integration point (not implemented by C1)

The plan's C5 boundary is `webui/services/portfolio_service.py`, a Robyn/core entry point, and the batch/screener templates plus a separate frontend module. A future build request should bind to a completed batch job or immutable screen snapshot, capture its full source denominator/truncation metadata, and pass explicit injected candidate/account/price readers into this facade. It should not infer a complete roster from the 50-row UI display, reuse account-summary paths with creation/quote side effects, or turn stale/missing/cost-only prices into current market value. C1's existence alone does **not** mean the page or route is live-integrated.

## Frozen W1 contract and W2 compatibility review

W1 confirmed stop and supplied these exact hashes; W3 independently verified them against the current files before review:

- `analysis/portfolio/contracts.py`: `6AE6B266D59B039F16F0CD592D4DF112232544EE915353DE393B207FA51FD464`.
- `analysis/portfolio/__init__.py`: `E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855` (empty file).
- W2 `webui/services/portfolio_snapshot_service.py` remains `DAEC4E66D6ACFBA9D7F939BDB5D38CFFE2F057A23EEB2E3672E2773EECD3C58A`.

Static interface reconciliation passes: W1 exposes `build_candidate_snapshot(*, source_id, source_kind, as_of, requested_codes, records, source_total=None, complete=True)` at `contracts.py:200`, `build_price_snapshot(*, as_of, records, requested_codes, max_age_seconds=86400)` at `:379`, `build_account_snapshot(*, as_of, account, positions, prices, source_id)` at `:477`, and `canonical_hash(payload)` at `:52`. These match W2's call sites and field expectations (`portfolio_snapshot_service.py:89-112, 150-188, 200-212`). The empty `__init__.py` is compatible because W2 imports the contracts module directly.

Hash and ordering invariants: `_snapshot()` hashes the envelope (including schema, UTC `as_of`, status, reasons and counts) plus material before adding `snapshot_id`/`input_hash` (`contracts.py:52-71`); recomputing `canonical_hash(snapshot)` excludes those two self-reference fields and yields the same digest. The W2 aggregate hash is computed over payload including all child snapshots and the aggregate status (`portfolio_snapshot_service.py:217-240`). Time parsing requires an explicit timezone and normalizes timestamps to UTC microsecond text (`contracts.py:75-96`). Candidate request forms, outcomes, candidate rows, exclusions, price records/outcomes, and positions are sorted by canonical keys (`contracts.py:131-159, 296-320, 399-463, 684-692`), so permutations of equivalent input rows do not change the resulting material/hash.

Denominators and failure behavior: price counts preserve raw request count/duplicates/invalids, raw input record count, invalid-code and unrequested rows, duplicate/conflict counts, and per-requested-code outcomes (`contracts.py:392-434, 436-463`). Each valid requested code receives a `missing` outcome if absent. A malformed, stale, future, cost-only, or error quote for a requested code cannot become `available`; duplicate conflicts are invalid (`contracts.py:326-373, 412-434`). Non-finite/overflowing numeric inputs are rejected by `_finite_number`; multiplication, accumulated market-value, and final equity overflow leave valuation incomplete and equity unavailable (`contracts.py:101-109, 578-586, 642-651`). Account positions require integer nonnegative quantities with available+locked equal to quantity and positive finite avg_cost when supplied (`:467-475, 553-563`). Missing account, account reader errors, quote reader errors, and missing price reader cannot produce aggregate `ready`; W2 records stage errors and/or child non-ready statuses (`portfolio_snapshot_service.py:117-188, 194-240`). No tests or runtime callbacks were invoked in this review.

### Previously reported issue — resolved in latest W1 freeze

The earlier review found that `build_account_snapshot()` verified only the supplied price digest and trusted an `available` row. That finding is resolved in the latest source: account capture now rebuilds the price snapshot from its embedded `as_of`, `source_records`, `requested_codes`, and `max_age_seconds`, then requires full object equality, canonical hash equality, `input_hash` equality, and `snapshot_id` equality (`contracts.py:489-520`). This closes the forged-row path by inspection. It is a pure deterministic reconstruction using the same builder, so an unmodified builder output satisfies the comparison; no executable probes were run, per scope. Invalid/missing reconstruction inputs or any field alteration leave `price_hash_valid=False`, preventing position market value and account-ready status. W2 passes the builder-produced snapshot directly to the account contract (`portfolio_snapshot_service.py:180-205`), so the interface remains compatible.

## Final review disposition

W1/W2 interfaces are statically compatible and the injected facade is a sound C1 foundation with explicit incomplete/error outcomes. The previously reported standalone account-price trust-boundary gap is closed in the latest W1 freeze, subject to the static-only verification scope. C1 is **not** live-integrated with batch/screener routes or UI and does not implement C5 persistence/product flow. `effect_status` remains `not_confirmed`. No tests were run.

### Position denominator re-check on final W1 SHA

The final account-position accounting at `contracts.py:522-550, 598-601, 678-692` satisfies the requested identity:

`positions_raw = positions_invalid_code_rows + positions_unique + positions_duplicate_extra`.

Here `positions_unique` is the number of valid normalized code groups, including conflicting groups; `positions_duplicate_extra` sums `len(group)-1` for every such group (including conflicting ones), and invalid-code rows are counted separately. The terms are disjoint and cover every raw input row. `positions_conflicting_rows` separately sums all rows in conflicting valid-code groups, so it is a subset of `positions_raw`; those groups are excluded from `positions_included`. Conflict exclusions preserve sorted original row objects at `contracts.py:543-550`, invalid-code exclusions preserve the original row at `:525-529`, and `raw_positions` independently retains the full sorted input at `:522, 688`. One semantic detail: `positions_invalid` does not add conflict rows; conflict rows have their own explicit count, avoiding treating their denominator as an extra disjoint partition term.

Final W1 `contracts.py` hash `6AE6B266D59B039F16F0CD592D4DF112232544EE915353DE393B207FA51FD464` was independently verified immediately before this focused review. The latest changes were also reviewed: `_finite_number()` catches `OverflowError` when converting oversized integers (`contracts.py:113-121`); candidate `status` values that are not strings are rejected (`:167-172`); non-string price `basis` is marked invalid (`:333-349`). No source changes were made by W3. The forged-price-snapshot hardening issue has since been closed by the verified price rebuild gate described below.

### Latest price-snapshot rebuild verification

W1 latest `analysis/portfolio/contracts.py` SHA-256 `6AE6B266D59B039F16F0CD592D4DF112232544EE915353DE393B207FA51FD464` and empty `analysis/portfolio/__init__.py` SHA-256 `E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855` were independently confirmed. The rebuild gate at `contracts.py:497-520` requires the embedded timestamp, raw source rows, request list, and integer age window; rebuilds via `build_price_snapshot`; and compares the entire supplied object to the rebuilt object plus canonical hash, `input_hash`, and snapshot ID. A forged row with missing/future timestamps cannot pass unchanged builder reconstruction because the builder normalizes it to invalid/future with no usable price; rehashing the forged outer object also fails full-object equality. Conversely, the exact deterministic result from `build_price_snapshot` carries the same raw fields and computed envelope and therefore satisfies the structural checks. W2 supplies such a builder result (`portfolio_snapshot_service.py:180-188`) and its call contract remains unchanged. This is static reasoning only; W3 ran no tests or callbacks.