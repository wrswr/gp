# C6 Tushare batch crawler preparation — 2026-11-04

## Prepared

An isolated, resumable REST collector is at:

- `lab_tmp/c6_public_data_intake_20261104/tushare_batch/tushare_batch_crawler.py`
- `lab_tmp/c6_public_data_intake_20261104/tushare_batch/README.md`
- offline regression: `lab_tmp/c6_public_data_intake_20261104/tushare_batch/test_tushare_batch_crawler.py`

It requests the exchange calendar and listing-status stock catalog, then walks open dates and fetches unadjusted daily OHLCV, adjustment factors, and suspension records by trade date. It uses only Python standard-library modules, holds at most one date response in memory, waits at least 1.35 seconds between requests, defaults to 200 calls per invocation, writes gzip CSV partitions plus SHA-256 receipts, and resumes only after verifying prior artifact hashes. A response at 6,000 rows stops fail-closed to avoid accepting truncation. Output is constrained to this package's `output/` path.

The script reads `TUSHARE_TOKEN` only from the current process environment. It does not load project configuration and never writes the token into artifacts or logs. No Tushare request was sent: the development shell reported only `TUSHARE_TOKEN_CONFIGURED=False`. Python 3.11.5 syntax compilation passed. The isolated standard-library test file passed **10/10**, including a guard against reducing the request interval below 1.35 seconds. The earlier 9/9 run and its log are retained. The first attempt to invoke `python -m unittest <E-drive path>` failed before collection because unittest could not relativize across the D: and E: drives; the corrected direct-file invocation passed, and the failure is retained in the work log.

## Data limits

Tushare documents that `daily` is unadjusted and does not return bars during suspensions; it recommends date-wise full-market retrieval, with up to 6,000 rows per request and a published minimum of 120 points / 50 requests per minute at the lowest tier. The collector also captures `adj_factor` and `suspend_d` for later reconciliation, but provider receipts do not establish source knowledge timestamps or immutable historical universe membership. License/retention rights and point-in-time completeness remain unconfirmed. This data alone cannot establish F4 forecast accuracy without immutable contemporaneous Lumo snapshots and matured labels.

The separate BaoStock pilot remains partial: 2 of 17 requested October 2026 universe snapshots completed and zero bars were collected; see `C6_F3_BAOSTOCK_CRAWLER_PILOT_20261104.md`. Keep its data and this new collector output isolated in `lab_tmp`.

## Integrity

- Crawler SHA-256: `8AA0E5205A86D3997A4E504B58937C1CDC7B19856367331AEDD95B0A3DF7CBD0`
- README SHA-256: `7F91542802FD66E6890774A186B90D6F04356DE2F0C02A6AFCDE304E0FA26876`
- Offline regression SHA-256: `09A0612DEB2960BFC7920259ED1FB31CBA5B19AB88FD82ADF35BBCBC596242CE`
- Test log SHA-256: `58D6F4C38B2DFFD644FBB3467B4DEBFCAC7956D376BCA9053893336594128676`
- F3: `not_accepted`
- F4 accuracy: `not_confirmed`

## Run after configuring a local token

In WSL, enter the token without echoing it or putting it in shell history, then run the README command. Never paste the token into chat. If Tushare credentials/points are unavailable, the existing BaoStock collector can be resumed, but its pilot indicates materially slower throughput.

## Provider references

- [Tushare A-share daily API](https://tushare.pro/document/1?doc_id=27)
- [Tushare daily indicators / 6,000-row endpoint limit](https://tushare.pro/document/1?doc_id=32)
- [BaoStock API documentation](https://github.com/baostock/baostock/blob/master/docs/pythonAPI.md)
- [BaoStock published access rules](https://www.baostock.com/blacklist)