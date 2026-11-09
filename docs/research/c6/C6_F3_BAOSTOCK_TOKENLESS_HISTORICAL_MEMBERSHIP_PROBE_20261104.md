# BaoStock tokenless historical membership probe — 2026-11-04

Probe time (UTC): 2026-11-04T00:17:45Z  
SDK: installed `baostock` version `00.9.40`.  
Authentication: `bs.login()` with no API token; login and logout both returned `error_code=0`.  
Endpoint: `query_all_stock(day=YYYY-MM-DD)`; no market data was written into the product runtime or production database.

## Observed responses

| Requested date | Response rows | Security | Present | Notes |
|---|---:|---|---|---|
| 2024-01-02 | 6,529 | — | — | Query success |
| 2025-01-02 | 6,695 | — | — | Query success |
| 2025-03-10 | 6,768 | `sz.301275` | no | Trading day before official 2025-03-11 listing |
| 2025-03-11 | 6,770 | `sz.301275` | yes | Official listing day |
| 2025-03-21 | 6,779 | `sz.301629` | no | Trading day before official 2025-03-24 listing |
| 2025-03-24 | 6,782 | `sz.301629` | yes | Official listing day |
| 2025-06-19 | 6,843 | `sz.301678` | no | Trading day before official 2025-06-20 listing |
| 2025-06-20 | 6,845 | `sz.301678` | yes | Official listing day |
| 2025-03-23 | 0 | `sz.301629` | no | Non-trading Sunday; not used as the pre-listing comparison |

Counts are raw provider rows and include indexes/other security types; they are not stock-universe counts. All non-empty queries and the successful empty Sunday response returned success status. The initial attempt to query 2025-03-21 ended in a local Python process failure before output; a repeat with unbuffered output completed successfully. That failure is retained here rather than represented as a clean first attempt.

## What this proves and does not prove

The no-token BaoStock path works. For these three issuer-confirmed listing boundaries, the date parameter returned the new code absent on the prior trading day and present on its listing day. This is useful local evidence that the endpoint can return date-sensitive membership for sampled new listings.

This is only a bounded endpoint behavior probe. It does not prove the full historical point-in-time universe is complete, cover delisted/security-status transitions, establish provider publication/knowledge timestamps, validate data-use or redistribution rights, or produce a replayable full-snapshot evidence package. The spot-check output was console evidence; it did not persist all raw historical response bodies. Do not admit it as trusted product data. F3 remains `not_accepted`; F4 remains `not_confirmed`.

Next F3 step: preserve dated, complete raw endpoint responses with request receipts and hashes over a bounded historical window, then audit IPO/delist boundaries against exchange notices and source-use terms before any product admission.
