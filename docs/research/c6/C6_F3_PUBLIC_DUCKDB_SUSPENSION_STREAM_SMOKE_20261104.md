# F3 DuckDB suspended-row streaming smoke — 2026-11-04

## Scope and result

Ran the existing bounded DuckDB JSONL stream reader against the locally downloaded, pinned GitHub release artifact. The selected cases are the three actual source rows that the read-only audit found with null OHLC and 	radestatus=0. Each was streamed as a single-row request from its exact date. **All 3/3 rows were preserved as missing_ohlc with all four OHLC fields null and no synthesized price.** Each receipt continues to declare cceptance_status=not_accepted, ffect_status=not_confirmed, source_authenticity=not_confirmed, license_status=not_confirmed, and pit_eligibility=not_proven.

The stream reader opened the database read-only, with DuckDB external access disabled, two threads, 512 MB memory limit, and 2,000-row fetch batches. No rows were scored and no product/runtime database was accessed.

## Source and reproducibility

- Input: lab_tmp/c6_public_data_intake_20261104/external/github_noblechang_asharedata/ashare_pit.duckdb
- Input SHA-256: $(System.Collections.Specialized.OrderedDictionary.source_sha256)
- Streamer SHA-256: $(System.Collections.Specialized.OrderedDictionary.streamer_sha256)
- Cases: CN:SZSE:000022 / 2018-12-26; CN:SZSE:000043 / 2019-12-16; CN:SZSE:300114 / 2025-02-17.
- Run outputs and receipts: lab_tmp/c6_public_duckdb_null_row_smoke_20261104/run-01/.
- Exact per-file hashes and assertion fields: un-01/verification.json.

## Acceptance boundary

This confirms row preservation through the existing streaming reader for three known suspension rows only. It does not establish publisher identity or data rights, point-in-time universe completeness, corporate-action correctness, live-data provenance, or forecast effectiveness. F3 remains 
ot_accepted; F4 remains 
ot_confirmed.
## Evidence-manifest correction

The initial un-01/verification.json contained an incorrectly serialized PowerShell array for the four null flags. The source JSONL rows and per-request receipts were unchanged. Rechecked the four fields individually from each parsed JSON record; all four are JSON 
ull for each of the three rows. The field-level results are in un-01/verification-corrected.json, which supersedes the initial manifest. The first manifest is retained for audit history and must not be used for the null-field booleans.

- Superseded manifest SHA-256: B472CC60C2B7B7770C27F818476203C5BC7AA44D746015D952051D8FE3C03D7B
- Corrected manifest SHA-256: 3CEDFF16052C00F4157A3ABC54C52131B6CB69165A58BE3957523D52A6508690