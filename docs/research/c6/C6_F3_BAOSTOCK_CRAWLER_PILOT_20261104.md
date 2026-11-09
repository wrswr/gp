# C6 F3 BaoStock crawler pilot — 2026-11-04

> Follow-up: the interrupted pilot below was later resumed as a completed October selected-scope pull, then checked with an independent v1-aware auditor. A one-session v2 receipt smoke also passed on the same date. See [the follow-up report](C6_F3_BAOSTOCK_RECEIPT_V2_SMOKE_20261104.md). The earlier interruption and partial artifacts remain preserved as attempt history.

## Implementation

Added an isolated, resumable research collector at:

- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/baostock_pit_crawler.py`
- Usage and limits: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/README.md`

The collector uses BaoStock's documented API for exchange calendar, security-basic records, date-specific security lists, unadjusted daily OHLCV, and adjustment factors. It writes partitioned gzip CSVs one row at a time; each completed artifact has a receipt and SHA-256. Requests are serial, rate-limited, resumable, bounded by a local daily call cap, and stop on the provider's access-block response. Output is constrained to this isolated `lab_tmp` package. No product source, application database, service, or formal resolver was changed.

Code SHA-256: `BDB1AF03589980B813219AF81771C15DA7246F10C97F47B5BE834C1A08755499`  
README SHA-256: `1E16A461068F75CC5BAC7A4E61E2954725180606A6451B7487435BAC001CFF20`

## Pilot result

The venv's BaoStock SDK imported and login succeeded. The bounded pilot made five API method calls before it was interrupted because responses were much slower than expected:

- Calendar: 31 date rows.
- Security-basic snapshot: 9,030 rows.
- Daily universe: two completed snapshots, 2026-10-08 (7,423 rows) and 2026-10-09 (7,424 rows).
- Bars and adjustment factors: 0 files completed.
- Requested universe dates: 17; completed: 2.
- Crawl status: `partial_or_resumable`; F3 acceptance: `not_accepted`.

The output is at `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/2026-10-01_2026-10-31/`. Calendar/basic files and both completed daily snapshots have per-file receipts. The interrupted 2026-10-12 snapshot remains as a partial artifact and is not counted. No collector process or lock remains.

The script passed Python syntax compilation. This is a collector pilot, not the F3 Qlib runner or a data-acceptance test.

## Why the broad crawl is paused

The public API returned slowly enough that completing even the 17-date pilot range would take many minutes; the full multi-year scope also needs roughly one call per trading day plus per-symbol history and adjustment-factor calls. I stopped before launching that broad crawl to avoid leaving a long-running, low-throughput job. The saved partial output can resume with the same command and is not presented as complete.

The local development environment reports `TUSHARE_CONFIGURED=False`. Tushare's official daily endpoint can return the whole market by trading date and documents a 120-point minimum; its docs recommend date iteration rather than per-symbol history calls. That is a faster path if an authorized Tushare account/token is available locally, but no token was present here and I did not request or expose one.

## Acceptance limits

BaoStock's published access rules limit usage to 50,000 API requests/day and prohibit concurrent connections. The collector defaults to a 10,000-call cap and serial requests. Its data-use rights remain `not_independently_confirmed`; source publication/knowledge timestamps are not present in these receipts. The date-specific lists and market bars still require source/alias/delisting/corporate-action reconciliation before F3 admission. Coverage is SH/SZ only, not all A-shares.

This cannot provide immutable Lumo forecasts made contemporaneously, so it does not solve F4 true-effect evaluation or start the 252-session confirmation period. Keep these files in `lab_tmp`; do not load them into the formal resolver or product runtime.

## Provider references

- BaoStock API documentation: https://github.com/baostock/baostock/blob/master/docs/pythonAPI.md
- BaoStock published access rules: https://www.baostock.com/blacklist
- Tushare daily API: https://tushare.pro/document/1?doc_id=27
- Tushare data access thresholds: https://tushare.pro/document/1?doc_id=108

