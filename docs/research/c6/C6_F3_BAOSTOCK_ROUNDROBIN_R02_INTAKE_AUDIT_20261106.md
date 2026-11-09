# F3 BaoStock round-robin R02 intake audit — 2026-11-06

## Scope and method

Read-only audit of `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/universe-252ish-2025-10-01_2026-11-04-roundrobin-r02`. No collector was started or stopped and no intake file was modified. At audit time no BaoStock collector process or `.collector.lock` was present.

The audit parsed `manifest.jsonl` line by line, streamed SHA-256 over each manifested artifact in 1 MiB chunks, compared the artifact with its manifest record and sidecar receipt, and parsed each gzip CSV row by row. It did not materialize the bundle in memory.

## Structural results

- 5,515 unique manifest records, no duplicate artifact paths: 5,252 bars, 261 universe snapshots, 1 calendar, 1 security-basic file.
- All 5,515 manifested files exist. Artifact SHA-256, manifest SHA-256, sidecar receipt path/hash/row count, and decompressed CSV row counts matched: 0 missing, 0 hash mismatch, 0 receipt mismatch, 0 row mismatch.
- No `.partial` files were found.
- Aggregate manifest row count is 3,234,986. By phase: bars 1,355,877; universe 1,869,679; calendar 400; security-basic 9,030. Thus 3,234,986 is the all-phase total, not the bars-only total.
- Manifested artifact payload size: 63,673,206 bytes (about 60.7 MiB, excluding manifests, sidecar receipts, and logs).
- The final resume log contains 317 API progress records, 0 lines marked `FAILED` or `ERROR`, and one `logout success!`; it starts at sequence 4936/5252 and ends at 5252/5252.
- `failures.jsonl` contains 927 retained `failed_retryable` bars records; scanning their error strings found 0 occurrences of provider code `10001011`. Historical failures were preserved.

## Source and acceptance boundary

The bundle summary reports `bar_collection_order_status=complete_current_order`, `bars_completed=5252`, `completed_artifacts=5515`, and `total_rows=3234986`. It also explicitly reports `collection_status=partial_or_resumable` and `formal_f3_acceptance=not_accepted`.

The source receipt declares SH/SZ-only scope, no provider publication/knowledge-time evidence, and `rights_status=not_independently_confirmed`. The summary says historical point-in-time membership completeness is not independently proven. `adjustment_factor_files_completed=0`, `dividend_event_files_completed=0`, and the full corporate-action/announcement/revision ledger was not collected. The data is therefore structurally complete for this intake order but remains exploratory; it is not admitted to the trusted resolver and cannot establish forecast accuracy.

This audit does not independently establish why the earlier collector interruption occurred. The resume log supports that collection continued from sequence 4936; confirming laptop sleep would require Windows power/system event evidence.

## Pinned evidence

| Artifact | SHA-256 |
|---|---|
| `crawl_summary.json` | `1b106efa07f7e0a56a4d0dc2f207dda8531f7f439894c76526336d248ca9d859` |
| `manifest.jsonl` | `4e031b9236d5f0dc300137613cfaf25a6066b16457a43b1fc174c2da793cf49e` |
| `source_receipt.json` | `6645649d2f9c58efd73af632fcac3f5cab938c25ec3d0f56e1ab6b6a064d87a3` |
| final resume log | `e59a90a08f96cbd83a9a09cc048bc7f814f4f88f32a16e72658fb55aa1bbba75` |
| `baostock_pit_crawler.py` | `80a88c4d9d592059d91be5d2bcd7ba3df45a3b81e1f086ecb2b19a4e64b00300` |

## Next gate

Treat this as an intake-integrity pass only. Before F3 source admission, resolve documented data-use basis, PIT membership and availability timestamps, authoritative price/adjustment and corporate-action semantics, and the intended coverage/universe. Preserve this bundle and its old failures unchanged. No F4 real-effect evaluation is justified by this historical market-data bundle alone.
## Post-change affected-path regression — 2026-11-06

The bounded-memory `DailyForecastRepository.list_forecasts(limit=...)` change was checked with the complete repository, application, evaluation-service, and F5 archive-evaluator test files (not only the new test): **60 passed, 10 pytest subtests passed, 0 failures**, 21.20 seconds, using `.venv-intraday\Scripts\python.exe`. The exact new bounded-limit/tie-ordering regression also passed 1/1. This is a focused post-change regression; the earlier run-19 full C6 regression predates this code change and is not represented as covering it.

Current source/test SHA-256 values:

| File | SHA-256 |
|---|---|
| `data_store/daily_forecast_repo.py` | `2635dcc527b7a1b0c9e023feee309cd47674a6cdc6444b775bff804d73a035c4` |
| `tests/test_daily_forecast_repo.py` | `32f74ae8e51e24bdb9e1519660e32f668aa23414bca0d7456060d05521a346ba` |
| `tests/test_daily_forecast_application_service.py` | `4e83c448df928332d91be57d0eed08dca23c938987ef411ee2823621f39a1aa1` |
| `tests/test_daily_forecast_evaluation_service.py` | `08f07d5bfff12dbf111e6eaf7f13402367d85c0551746ecd360a7d753083164e` |
| `tests/test_c6_f5_archive_evaluator.py` | `4c3d45575d140c48d43cd429618bb0aa15c30bbcd9bd733925fd82eb7a67d370` |