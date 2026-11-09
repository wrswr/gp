# BaoStock historical universe window — 2026-11-04

## Acquisition

Collected an isolated, serial date-snapshot window for 2025-03-10 through 2025-06-20 using the existing no-token BaoStock collector. The collector queried 70 trading sessions, with one `query_all_stock(day=...)` response per trading session, and wrote each response as a gzip CSV plus an individual request receipt and a manifest entry. It also retained the requested trading calendar and current security master used only for SH/SZ equity classification. No OHLC bars were fetched in this run. No production database or application runtime was touched.

Output directory: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/universe-boundaries-2025-03-10_2025-06-20/`  
Run IDs: calendar `28dc809d-6347-452d-a2bd-06b9ef439c00`; security master `e7cd4840-b811-4bc0-a193-1dc0fb474b62`; universe snapshots `9d129ef8-21b7-473f-a60c-825587bc83c8`.

## Independent audit

A separate read-only audit verified the complete source manifest and every data artifact: 72/72 manifest entries matched their sidecars; all 72 content SHA-256 values, byte counts, gzip/CSV headers, and row counts matched. The 70-session calendar exactly matched the 70 snapshot files and receipt-bound `query_all_stock` dates. No duplicate security codes were found within any daily snapshot. The audit found 476,761 raw universe rows, of which 360,125 were classified as SH/SZ stock rows using the current security master. Those counts are observation denominators, not unique companies or a claim of all-China-exchange coverage.

Three issuer-confirmed IPO boundaries passed: `sz.301275` absent on 2025-03-10 and present on 2025-03-11; `sz.301629` absent on 2025-03-21 and present on 2025-03-24; `sz.301678` absent on 2025-06-19 and present on 2025-06-20. The audit explicitly rejected use of a non-trading Sunday as a prior-session check.

Audit status: `passed_integrity_and_sampled_ipo_boundaries`. The audit was run against the acquired package and emitted `audits/universe-boundaries-2025-03-10_2025-06-20-audit.json`.

| Artifact | SHA-256 |
|---|---|
| `output/universe-boundaries-2025-03-10_2025-06-20/manifest.jsonl` | `0BFBDD0B71EA5A81A741870105BF6167A37583806787FBE62572B87D7FA755EC` |
| `audits/universe-boundaries-2025-03-10_2025-06-20-audit.json` | `83229896F9E12436F5B35A4CA6B82EB8292457A41EC14559AEF91D8D4EB57BF5` |
| `audits/audit_baostock_universe_window.py` | `475905794B2E6304CC815F99B8F7897368C765FD0966689C9061F8A03B6AC7A3` |
| `baostock_pit_crawler.py` | `8C6E25225C7EDB3046979D9EE59F77AA09F0D03FBB6C4A7D81CDEAFE7D70A543` |

## Acceptance limit

This is stronger, receipt-bound date-snapshot evidence than the prior console-only spot check, and it confirms sampled IPO date transitions. It still does not establish full point-in-time universe completeness, delisted-security transitions, provider publication/knowledge timestamps, historical security-type classification, or rights to use/redistribute the feed. The date span is limited to 70 sessions and excludes OHLC, complete corporate actions, and revisions. The source responses were downloaded in 2026 for historical dates, so the receipts prove when this copy was acquired, not what the provider knew at each historical date. Keep the data isolated; do not admit it into trusted production resolution. F3 remains `not_accepted`; F4 remains `not_confirmed` because synchronized Lumo predictions and matured labels are still absent.
