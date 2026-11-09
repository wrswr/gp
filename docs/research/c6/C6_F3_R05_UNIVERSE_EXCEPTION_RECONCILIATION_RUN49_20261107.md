# F3 R05 universe exception reconciliation — run 49 (2026-11-07)

## Scope

Read-only check of two carry-forward issues in the current capability status audit. No R05 data, provider source, trusted resolver, runtime database, or product code was changed.

## 2026-11-04 universe snapshot

- Raw file: universe/day=2026-11-04.csv.gz
- SHA-256: BF7E91A225409A43F1B230836D0BBA2223DC4FB2AABAFCC90B989533E0AD97FD
- Decompressed data rows: 7,448 (not empty).
- 2026-11-03 snapshot also contains 7,448 rows; SHA-256: 9CFC2EEE8AAEBF0606DF3A74120C87A1031F25EE4A1AAA3313AC455B54F090A3.

This resolves the earlier empty-snapshot carry-forward for the current R05 package. It does not prove the provider's historical snapshot methodology or PIT completeness.

## sh.516480 classification

- R05 bar artifact SHA-256: 1BE768C9D0FBAD0EAB4CBC731884B6BC06F0C73F0F37D439EA8367EEAF3FC2F5.
- It contains only three rows, dated 2025-10-09, 2025-10-10, and 2025-10-13; all have zero volume and halted/non-trading status.
- It is absent from the R05 2026-11-03 and 2026-11-04 universe snapshots.
- The Shanghai Stock Exchange issuer/exchange disclosure identifies code 516480 as the Guolian An CSI New Materials ETF and states that it terminated listing on 2025-10-14.
- Official SSE PDF downloaded to lab_tmp/c6_public_data_intake_20261104/baostock_crawl/source_documents/universe-exception-516480_20261107-r01/sse_516480_delisting_2025-09-30.pdf; SHA-256: 298D44B3537AA1B6731C1EF9B41B5D9B07ABBFC27F9FEFDBDC3AA04003B931E2.
- Receipt SHA-256: FD779E3DF403F8E6FCD52209D47D6113A25FC733DE64900A0C4C1E1207A25E74.

Classification: this is a terminated ETF, not an A-share company. Its three zero-volume rows should not be treated as missing stock bars. The file is retained in the raw intake and is not silently removed from the denominator.

## Remaining F3/F4 gates

This classification and the run-48 seven-date supplement do not admit R05 into the trusted resolver. BaoStock data-use rights remain not independently confirmed; R05 selected the 100-code sample from a provider-returned 2026-11-03 snapshot and does not establish historical PIT membership completeness; provider publication/knowledge-time revisions are absent; and the adjustment-factor plus sampled dividend files are not a complete corporate-action/announcement/revision ledger. F3 remains not_accepted. F4 remains not_confirmed because this package contains no joined contemporaneous Lumo forecast/input archive and the preregistered fully matured 252-session cohort is still outstanding.

No provider collection, production access, service start, model claim, or forecast-accuracy calculation occurred.

## Source binding

- R05 manifest SHA-256: 782D44E4B6502CA06ABA0530E81AC55C4F407E36141D81E9CF47848CFFD3456F
- R05 summary SHA-256: 8B5459F86886062D5A6307443E2CA4615CAB18CB93750713BAE76BF432AE1F24
- SSE official notice: https://www.sse.com.cn/disclosure/fund/announcement/listing/c/c_20251014_10794536.shtml
- SSE official PDF: https://www.sse.com.cn/disclosure/fund/announcement/c/new/2025-09-30/516480_20250930_SJAW.pdf
- BaoStock security-basic API type definitions distinguish type 1 stocks, type 2 indexes, type 3 other instruments, type 4 convertible bonds, and type 5 ETFs: https://www.baostock.com/mainContent?file=stockBasic.md
