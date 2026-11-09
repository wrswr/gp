# C6 F3 two-year BaoStock history cross-audit — 2026-11-04

## Scope

Extended the existing reproducible 100-security sample (selected from the provider-returned 2026-10-30 snapshot, seed `c6-internal-research-2026-10`) with daily unadjusted OHLCV and adjustment-factor data from 2024-11-04 through 2026-11-03. The exact source snapshot and receipt were copied into a separate output package after verifying the source SHA-256. Collection used the tokenless BaoStock SDK in one serial process per phase, 0.75 seconds between calls, and 100 requests for each phase.

## Results

- 100/100 daily-bar artifacts and 100/100 adjustment-factor artifacts completed; 0 fetch failures.
- 47,439 daily bar rows across 485 distinct dates present in this sample. Per-code row counts range from 55 to 485; five codes have fewer rows than the union of observed dates, consistent with later listings or missing/suspended sessions and requiring security-history reconciliation before treating the panel as complete.
- 194 adjustment-factor rows; 262 dividend endpoint rows over the same 100 codes and years 2024–2026.
- The initial cross-check found 183 unique (code, ex-date) keys in both sources, 11 factor dates with no same-date dividend row, and 0 dividend ex-dates without a factor row. A dated external reconciliation below now classifies all 11 dates: 6 are separately evidenced corporate actions (five cash distributions and one restructuring share transfer) absent from the BaoStock dividend response for that exact date; 5 are new-listing dates. This explains the date-level differences only; it does not validate all factor values or establish complete corporate-action coverage.
- No duplicate `(code, date)` daily bars, duplicate factor keys, non-positive/non-finite close values, or invalid factor values were found.
- The isolated history directory contains 2,131,909 bytes across 406 files, including the copied source snapshot, 201 data receipts, manifest, summary, and logs external to that directory.

The read-only audit streamed the gzip files and checked every sidecar, manifest entry, byte count, SHA-256, CSV header, security code, requested date range, and artifact row count. It also confirmed the history and dividend samples use the same 100-code hash.

## Original cross-source mismatch log (initial state; superseded by dated addendum below)

The 11 factor-only dates are:

`sh.601919 2026-10-23`, `sh.603605 2026-10-16`, `sh.688785 2026-01-28`, `sh.688828 2026-08-11`, `sz.300093 2025-11-20`, `sz.300899 2026-10-19`, `sz.301003 2026-10-30`, `sz.301187 2025-04-18`, `sz.301275 2025-03-11`, `sz.301629 2025-03-24`, and `sz.301678 2025-06-20`.

At the initial audit, BaoStock returned no dividend rows or a different operation date for these code/year requests, so the same-date corporate-action join was unresolved. The subsequent reconciliation and its remaining limits are recorded in the dated addendum below; the original feed artifacts and request history remain preserved.

## Evidence

History package: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/hist-bars-factors-2024-11-04_2026-11-03-random100/`.

| Evidence | SHA-256 |
|---|---|
| History manifest | `48cc101f813ad947de21b5a2baeaab78986baceb314eefffb79de59bf925cd5c` |
| History crawl summary | `493fe1986088430e3e17f4e05bdb8c53062b654f29a7b782e7cd64438b56b2eb` |
| Bars crawl log | `899fe97672b0f7c87da1026f56bad10b40b7efdee1588363b554918aaf42bcfa` |
| Factors crawl log | `23b35eb3af468b6d1d1767a704299e17010f0dcb08962b42bd36ad9d11bdef09` |
| Read-only cross-audit JSON | `2f50942c326e4dd18547100b4b9e814461e6930393af038084b48f5622400607` |
| Cross-audit log | `f217d527a2706b637344a084ba4f019a7e9e2f943270748a5e44cc113bbeb644` |
| Cross-auditor source | `b1d4ef87857da81c8f03b6bec5ae6a48a98119ac5167c9e3af128cbf5df511fe` |

The dividend supplement audit is in `C6_F3_BAOSTOCK_DIVIDEND_SUPPLEMENT_20261104.md`; its manifest SHA-256 is `010f935d0ed0a7efecd3d13da7e6ee22062fa05f8338edc658fc25760c7f998a`.

## Dated external reconciliation addendum — 2026-11-04

This addendum supersedes the initial “unresolved” classification for these 11 dates only. It reconciles the event type/date against issuer notices or exchange listing notices; it does not recompute BaoStock adjustment factors.

| Code | Factor date | Reconciled event | Evidence / limitation |
|---|---|---|---|
| sh.601919 | 2026-10-23 | Interim cash distribution, RMB 0.43/share; ex-date 2026-10-23 | Issuer implementation notice on CNInfo: https://static.cninfo.com.cn/finalpage/2026-10-16/1225606711.PDF |
| sh.603605 | 2026-10-16 | Interim cash distribution, RMB 1.18/share; ex-date 2026-10-16. The notice gives an adjusted reference cash amount of about RMB 1.17/share for differential distribution. | Issuer implementation notice on CNInfo: https://static.cninfo.com.cn/finalpage/2026-10-12/1225600426.PDF |
| sh.688785 | 2026-01-28 | Initial listing date, not a dividend | SSE listing notice identifies code 688785 and trading start date 2026-01-28: https://www.sse.com.cn/disclosure/announcement/listing/ipo/c/c_20260127_10806929.shtml |
| sh.688828 | 2026-08-11 | Initial listing date, not a dividend | SSE listing notice identifies code 688828 and trading start date 2026-08-11: https://www.sse.com.cn/disclosure/announcement/listing/ipo/c/c_20260810_10828440.shtml |
| sz.300093 | 2025-11-20 | Court restructuring capital-reserve transfer: 15 new shares per 10 old shares; transfer shares listed 2025-11-20. This is not an ordinary cash dividend; the issuer specifies a special reference-price treatment. | Issuer implementation notice on CNInfo: https://static.cninfo.com.cn/finalpage/2025-11-13/1224804619.PDF |
| sz.300899 | 2026-10-19 | Interim cash distribution, RMB 1.50/share; ex-date 2026-10-19 | Issuer notice reproduced by Sina Finance: https://money.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=12638066&stockid=300899 |
| sz.301003 | 2026-10-30 | Interim cash distribution, RMB 0.30/share; ex-date 2026-10-30 | Issuer notice reproduced by Sina Finance: https://vip.stock.finance.sina.com.cn/corp/view/vCB_AllBulletinDetail.php?id=12656939&stockid=301003 |
| sz.301187 | 2025-04-18 | Special cash distribution: RMB 4.20 per 10 shares; ex-date 2025-04-18; no stock transfer | Issuer implementation notice (announcement 2025-015): https://file.finance.sina.com.cn/211.154.219.97%3A9494/MRGG/CNSESZ_STOCK/2025/2025-4/2025-04-11/10866961.PDF |
| sz.301275 | 2025-03-11 | Initial listing date, not a dividend | SZSE listing notice identifies code 301275 and trading start date 2025-03-11: https://www.szse.cn/disclosure/notice/t20250310_612237.html |
| sz.301629 | 2025-03-24 | Initial listing date, not a dividend | SZSE exchange article identifies code 301629 and listing date 2025-03-24: https://www.szse.cn/aboutus/trends/news/listings/t20250324_612432.html |
| sz.301678 | 2025-06-20 | Initial listing date, not a dividend | SZSE listing notice identifies code 301678 and trading start date 2025-06-20: https://www.szse.cn/disclosure/notice/t20250619_614250.html |

A supplemental tokenless BaoStock yearType=report query was also made for the 11 matching code/year pairs. All 11 requests succeeded; the response had 9 rows and 0 exact matches for the target operation dates. Its manifest SHA-256 is eb6ebb4df9c61140b9bfe56c203a8b6a4ecf4e8be2cbd924c5c32357610af3f0; files are under lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/dividend-report-reconciliation-20261104/. This is corroborating endpoint behavior, not proof that an empty or non-matching response means no event occurred.

The reconciliation resolves why those dates do not join one-to-one to the dividend endpoint: five are IPO listing dates and six are corporate actions not represented as same-date dividend rows in the sampled BaoStock responses. It does **not** prove the 194 factor rows are numerically correct, prove every action has been captured, supply publication/knowledge timestamps, or fix the current-snapshot survivorship limitation. Do not use this as a point-in-time backtest acceptance or as evidence of forecast accuracy.

## Acceptance limits

This audit accepts only internal file integrity and requested-sample denominator checks. It does not establish data-use rights, historical point-in-time universe completeness, source knowledge/publication timestamps, complete corporate-action coverage, or prediction accuracy. The sample was selected from a 2026 snapshot, so its use for 2024–2026 backtesting is survivorship-conditioned. No contemporaneous Lumo forecasts or matured labels were joined.

Formal F3 remains `not_accepted`; F4 real effect remains `not_confirmed`. Do not send this package to the product resolver or runtime.
