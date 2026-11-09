# C6 F3 BaoStock no-token dividend supplement — 2026-11-04

## Result

BaoStock requires no API token for this collector. Its documented `login()` call uses SDK defaults (`user_id="anonymous"`, `password="123456"`); `query_dividend_data(code, year, yearType="operate")` returns dividend/ex-date records for an operation year. The installed SDK was `baostock==0.9.4`, and it exposed `query_dividend_data`.

Added an optional, isolated `dividends` phase to `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/baostock_pit_crawler.py`. It requires a reproducible date-snapshot sample of at most 100 codes, runs serially with the existing call cap and delay, writes one gzip CSV and SHA-256 receipt per code/year, and is excluded from the broad `all` phase.

Acquired the 100-code sample's 2024, 2025, and 2026 operation-year records:

- 300/300 requested code-year files have manifest and sidecar receipts.
- 262 dividend/ex-date rows across the 300 files; 88 code-year files contain no rows.
- 0 rows had a missing `dividOperateDate`.
- The full output directory occupies 1,044,469 bytes (including 300 receipts, manifest, summary, copied source snapshot, historical failures, and quarantined orphan files).
- The read-only integrity audit verified all 300 data hashes, row counts, headers, code/year parameters, and the 100-code sample hash.

## Execution history

The first collector run made 300 serialized API calls. Three calls raised `MemoryError` and left 142-byte data files without receipts. Those files were not accepted. Their hashes and originating errors were recorded in `output/dividends-2024-01-01_2026-11-04-random100/recovery/orphaned-2026-11-04/quarantine-manifest.jsonl`; the files were moved intact to that quarantine directory. The initial failures remain in `failures.jsonl`.

The first resume stopped before making a new request because the collector correctly rejected the first orphaned output. After quarantine, a fresh process rechecked and skipped the 297 hash-verified files, fetched only the 3 missing code-year files, and completed. The final manifest contains all 300 dividend artifacts plus the exact copied source universe snapshot. Historical failure records were preserved rather than rewritten.

The first unit-test invocation from `D:` failed because Python's unittest path resolver cannot compute a relative path across Windows drives. Running the test file from the `E:\lumo-trade` project root then exposed one bad test assertion that counted the copied universe receipt as a dividend receipt. The assertion now filters by `phase="dividends"`; final targeted suite passed 9/9.

## Verification evidence

| Evidence | SHA-256 |
|---|---|
| `baostock_pit_crawler.py` | `8c6e25225c7edb3046979d9ee59f77aa09f0d03fbb6c4a7d81cdeafe7d70a543` |
| `test_baostock_receipt_lineage.py` | `9ad69b77fed4cf01bd41817c72442576dbac7080114d9196016eba6cef1958b4` |
| `audit_baostock_dividend_bundle.py` | `aa6e29a26a44e53d0a765f3209feeeaffa036fb9c15179e10a98996e7b7f4169` |
| `README.md` (after adding two-year price/factor command) | `a6d2368cd48f5e84774781c09b6b59abc02cc5b7e5e5c82cc35bc7a02de29d4a` |
| final targeted test log (`dividend-stage-unit-01.log`) | `5b50a388cb31a31799b4080e73c4555daa818aed020a3c69f3dd819924ad5e76` |
| first crawl log | `f06a3dbc6e5623db91e3b2be536eb533526e93de0c394891513561e5bb3d9d8e` |
| first resume failure log | `9ed31b9612a6253bb1c1983bc8652e3f63dc4e97e9fddc0cb32b8a80cc617122` |
| successful resume log | `405f00a8d138587440cb13d6c7f34f474b5ba6dff09f3603eca39c52c5625019` |
| machine-readable audit result | `3aeb765b3a72557b4a6f3ed1b7da421d42f901485ccac7168b90d2e9fa43b592` |
| final manifest | `010f935d0ed0a7efecd3d13da7e6ee22062fa05f8338edc658fc25760c7f998a` |
| final crawl summary | `209c6e26dd3cb09eedc3391641f759b87df4ac23b142a57e86704b94f9897dc0` |
| quarantined-orphan manifest | `4939c2be59dcced3220ea1801e4d3934330bc336da7d506e70994986e7ebfe86` |

Full output:
`lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/dividends-2024-01-01_2026-11-04-random100/`

## Limits and acceptance

This establishes a hash-checked exploratory data supplement for this selected sample. It does not establish source reuse/redistribution rights, complete corporate-action coverage, immutable provider publication/knowledge-time history, historical point-in-time membership completeness, or forecast accuracy. Empty code-year files mean the endpoint returned no rows for that request; they are not proof that no corporate action existed.

Formal F3 remains `not_accepted`; F4 real forecast effect remains `not_confirmed`. The package contains no contemporaneous Lumo forecast snapshots and no mature labels. Do not load it into the product's trusted resolver or runtime.

## Provider documentation

- BaoStock Python API: https://github.com/baostock/baostock/blob/master/docs/pythonAPI.md
- BaoStock access restrictions: https://www.baostock.com/blacklist
