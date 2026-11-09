# F3 BaoStock adjustment and action evidence requirements — 2026-11-07

## Current local intake facts

Read-only inspection of `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/universe-252ish-2025-10-01_2026-11-04-roundrobin-r02/crawl_summary.json` confirms:

- `bars_completed=5252`, `bar_collection_order_status=complete_current_order`, 5,515 completed artifacts, 3,234,986 total rows.
- `adjustment_factor_files_completed=0` and `dividend_event_files_completed=0`.
- `formal_f3_acceptance=not_accepted`; `collection_status=partial_or_resumable`.
- The package receipt still says rights are not independently confirmed and does not provide provider publication/knowledge timestamps. The bundle is an intake-integrity pass, not admitted F3 evidence.

The summary, manifest, and source receipt hashes are recorded in `C6_F3_BAOSTOCK_ROUNDROBIN_R02_INTAKE_AUDIT_20261106.md`.

## Official API fields and existing local tooling

BaoStock's API documentation describes `query_adjust_factor(code, start_date, end_date)` with operation date plus forward/back/adjust factors. It describes `query_dividend_data(code, year, yearType)` with announcement, registration, operation/ex-date, pay-date and share/cash distribution fields. The local collector already implements serial, resumable `factors` and bounded deterministic-sample `dividends` phases in `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/baostock_pit_crawler.py`.

Local validators exist:

- `audit_baostock_history_bundle.py`: checks 100 sampled securities' raw bars and adjustment-factor receipts, row keys, dates, factor values, hashes, and coverage.
- `audit_baostock_dividend_bundle.py`: checks the same 100-security sample's operation-date dividend artifacts for 2024–2026, hashes, row identity and denominator.

The dividend audit is deliberately supplementary: it does not establish a complete corporate-action ledger or immutable publication-time history. The crawler's own `fetch_dividends` docstring also states that this endpoint does not prove complete corporate-action coverage or publication-time snapshots.

## Evidence still required before F3 admission

1. Collect adjustment-factor artifacts for the frozen intended stock universe/date range (or provide an equivalent provider-supported adjusted-price package), with receipts and reproducible transformation definition.
2. Collect dated corporate-action/distribution evidence for the intended evaluation sample, including event dates and announcement/publication dates; reconcile every factor date to the action records and preserve missing/unmatched rows.
3. Provide an independently reviewable source-use basis for internal research and product evaluation. The existing machine-generated `rights_status=not_independently_confirmed` is not proof of permission.
4. Provide point-in-time membership and provider publication/knowledge-time evidence. A date-stamped current download receipt does not establish what was knowable on each historical forecast date.
5. Reconcile the zero-row 2026-11-04 universe snapshot and classify or exclude `sh.516480` under the frozen universe policy.
6. Re-run the existing streaming auditors over the exact frozen package, preserve all failures, then review/sign a new source bundle whose hashes and validity scope match the admitted artifacts.

Until these checks pass, keep the R02 package exploratory, keep the trusted resolver unconfigured for it, and keep F4 `not_confirmed`. No fetch, collector run, file mutation, or test execution was performed for this note.
