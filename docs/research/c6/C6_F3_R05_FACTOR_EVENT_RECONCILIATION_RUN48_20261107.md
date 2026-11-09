# F3 R05 factor date classification supplement — run 48 (2026-11-07)

## Scope

Read-only reconciliation of the seven factor_dates_without_dividend_detail rows in the preserved R05 cross-audit. Seven issuer disclosure PDFs were fetched from official CNINFO endpoints, checked for a PDF header, and SHA-256 hashed. The failed SSE direct-download attempt for 688029 (anti-bot HTML, not a PDF) remains in the earlier r01 attempt directory; the valid issuer filing was downloaded from CNINFO into the clean r02 evidence directory. No original intake, factor, dividend, audit JSON, or provider data was edited. No provider collection, service start, or production access occurred.

## Source binding

- R05 raw manifest SHA-256: 782d44e4b6502ca06aba0530e81ac55c4f407e36141d81e9cf47848cffd3456f
- Preserved history cross-audit SHA-256: 7001e9468d67c60ef00742664f40b10f11961a6016aa68c67701d9f8e32f7701
- Download receipt: lab_tmp/c6_public_data_intake_20261104/baostock_crawl/source_documents/corporate_action_crosscheck_20261107-r02/source_receipt.json
- Receipt SHA-256: 5ED75047F8149ACA21C3D27EF41FD7D16066097CE0C6A8AFD85368595EA31E4B
- All 7 listed files have valid %PDF- headers; per-file digests and official source URLs are recorded in the receipt.

## Classification of the seven flagged dates

| Code | Date | Disclosure category and verified fact | Local evidence |
|---|---|---|---|
| sh.601628 (中国人寿) | 2026-10-19 | Cash-dividend ex-date; issuer notice states RMB 0.358/share | sh.601628_2026-10-19_cash_dividend.pdf |
| sh.688029 (南微医学) | 2026-10-23 | Cash-dividend ex-date; issuer notice states RMB 0.50/share | sh.688029_2026-10-23_cash_dividend.pdf |
| sh.688811 (有研复材) | 2026-04-10 | Initial listing date | sh.688811_2026-04-10_listing.pdf |
| sz.000908 (*ST景峰) | 2026-03-11 | Resumption after restructuring and capital-reserve conversion; issuer gives adjusted reference price | sz.000908_2026-03-11_restructuring.pdf |
| sz.300093 (*ST金刚) | 2025-11-20 | Resumption after restructuring and capital-reserve conversion; issuer gives adjusted reference price | sz.300093_2025-11-20_restructuring.pdf |
| sz.300604 (长川科技) | 2026-10-30 | Cash-dividend ex-date; issuer notice states RMB 0.10/share | sz.300604_2026-10-30_cash_dividend.pdf |
| sz.301660 (粤芯半导体) | 2026-10-13 | Initial listing date | sz.301660_2026-10-13_listing.pdf |

## Result and limits

All 7 dates now have an independently sourced event-category explanation: 3 cash dividends, 2 restructuring/capital-conversion resumption events, and 2 initial listings. This explains why a sampled cash-dividend-operation table does not contain all factor dates. The preserved raw audit remains unchanged and still reports 7 factor dates without a matching sampled dividend row; do not rewrite that historical count as zero.

This is a classification supplement, not a factor-value recalculation or a proof that BaoStock factor series is correct. It does not establish the provider's complete corporate-action ledger, publication/knowledge-time revisions, historical point-in-time universe completeness, or data-use rights. F3 remains not_accepted; F4 effectiveness remains not_confirmed, because no contemporaneous immutable Lumo forecast/input archive was joined and the preregistered mature 252-session confirmation cohort remains outstanding. No accuracy result is claimed.

Official issuer source URLs:
- https://static.cninfo.com.cn/finalpage/2026-10-13/1225600995.PDF
- https://static.cninfo.com.cn/finalpage/2026-10-19/1225610028.PDF
- https://static.cninfo.com.cn/finalpage/2026-04-09/1225086588.PDF
- https://static.cninfo.com.cn/finalpage/2026-03-11/1225003783.PDF
- https://static.cninfo.com.cn/finalpage/2025-11-19/1224815214.PDF
- https://static.cninfo.com.cn/finalpage/2026-10-26/1225626625.PDF
- https://static.cninfo.com.cn/finalpage/2026-10-12/1225600521.PDF
