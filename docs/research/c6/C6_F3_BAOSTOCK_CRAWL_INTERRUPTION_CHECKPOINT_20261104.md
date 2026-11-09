# C6 F3 BaoStock universe crawl interruption checkpoint — 2026-11-04

## Current state

- BaoStock requires no API token for this collector; the earlier anonymous `bs.login()` succeeded.
- Requested range: 2025-10-01 through 2026-11-04, with 261 trading sessions in the saved calendar.
- 221 universe snapshots have receipt sidecars and hashes; coverage currently ends 2026-09-01. There are 223 total receipts including calendar and security-master artifacts.
- Missing sessions (40): 2026-09-02, 2026-09-03, 2026-09-04, 2026-09-07, 2026-09-08, 2026-09-09, 2026-09-10, 2026-09-11, 2026-09-14, 2026-09-15, 2026-09-16, 2026-09-17, 2026-09-18, 2026-09-21, 2026-09-22, 2026-09-23, 2026-09-24, 2026-09-28, 2026-09-29, 2026-09-30, 2026-10-08, 2026-10-09, 2026-10-12, 2026-10-13, 2026-10-14, 2026-10-15, 2026-10-16, 2026-10-19, 2026-10-20, 2026-10-21, 2026-10-22, 2026-10-23, 2026-10-26, 2026-10-27, 2026-10-28, 2026-10-29, 2026-10-30, 2026-11-02, 2026-11-03, 2026-11-04.
- The original collector process is absent. The lock records PID `36456`, which was verified absent; no `.partial-*` files exist.
- `manifest.jsonl` and `crawl_summary.json` are stale because the process stopped before its final rebuild. Do not treat them as complete evidence.
- The collector verifies existing output/receipt pairs by SHA-256 and skips verified artifacts, so resuming into the same output directory is the intended recovery.
- The assistant execution layer rejected automatic stale-lock cleanup and relaunch. A guarded PowerShell resume command was provided to the user. No second collector was started.

## Checkpoint hashes

| Artifact | SHA-256 |
|---|---|
| `calendar.csv.gz` | `2A7689954E5C0D4C6325463121D680345188C152C82E7869100EFF82A6D32EFF` |
| current `manifest.jsonl` (stale, 2 entries) | `93DEE0A438BC3BC7B8B367228EC07CE1CC207AD665493E196F04816EB0B58AB1` |
| current `crawl_summary.json` (stale) | `C8EBAA698C006217EACE18190CD6545884E7814AB4B4165B439DF8DA0EC7E29A` |
| API budget state | `A1FC0B7DE92E1D813045E5F363C630C9D57033432D22BB7A34AB0C3A038415C0` |
| interrupted crawl log | `E1CBD6ACEF9947A5E6D012A03736D9C0900F7DD2349BB36F4635C04DB9A7BF77` |
| crawler source | `8C6E25225C7EDB3046979D9EE59F77AA09F0D03FBB6C4A7D81CDEAFE7D70A543` |
| guarded resume helper (PowerShell parse check passed) | `EDF6D7F49F7528B6BD4C23187F4FAC2A448E2082CFF39B9CAFA88642A926C16C` |

## Acceptance boundary

The current 221 snapshots are exploratory and incomplete. After resuming, rebuild the manifest and summary, then run the independent exact-denominator audit. Provider use rights, historical membership completeness, publication/knowledge times, and full corporate-action coverage remain unresolved. This crawl alone cannot confirm forecast accuracy. Keep `F3=not_accepted` and `F4=not_confirmed`.

## Recovery and exact-denominator audit — 2026-11-04

The earlier 221/261 checkpoint above is historical. The guarded helper was updated to start fresh anonymous sessions in serial batches of at most eight API requests and stop on a no-progress round. PowerShell parse validation passed. Helper SHA-256: `B3617806E0622001912C14A876D1983E2DA96FA40CC2978367C42EE5B3B3BE1E`; pinned crawler SHA-256 remained `8C6E25225C7EDB3046979D9EE59F77AA09F0D03FBB6C4A7D81CDEAFE7D70A543`.

Five bounded rounds recovered all 33 previously missing date receipts. Final receipt counts are 261/261 universe dates and 263/263 total artifacts (calendar, security master, and universe). Historical 33 provider-error records remain in `failures.jsonl` by design; they are not the current missing-date count. Final summary records 1,879,109 raw universe rows. One caveat: the 2026-11-04 snapshot has a valid receipt but zero rows because the query ran during the current session; treat it as an empty/incomplete current-day result, not proof that the market universe was empty. Thus 260 dates currently have populated rows.

The independent audit exited 0 with `passed_integrity_no_in_window_ipo_samples`, checked 263 artifacts and 261 date denominators, and verified manifest SHA-256 `8113816ABB2E1AEC6B2EE27FC5F121E6DDE0A62E8FE6E73F0121AD2EB12909C9`. Audit script SHA-256: `2C4F15870076546E576129B1B132F26654159E7365C29555B16540588DC649C8`; audit JSON SHA-256: `E4606881AE3E77C9B1A58837A915407E646DED1329418C02B176388EC55AA30C`; summary SHA-256: `F0918589C6BD9A92C80CE21CDF9B4EB15A2660457AD792482396A9E00605B769`.

Five round logs and SHA-256 values:
- `universe-resume-20261104-123643-round-01.log` — `92005AD4071D06ACA4DE3718A807E15D56E82D18304B92A2A0C4250EC10DFAB3`
- `universe-resume-20261104-123906-round-02.log` — `336C331EF3CDD0D172CF5DBC853F727CFA353D533CA0EFC8C0557143ECC3A961`
- `universe-resume-20261104-124407-round-03.log` — `347484AB7871AC303161E0D589F649908DFA6404BFE8F8D75DA4B62F65A6AE0A`
- `universe-resume-20261104-124647-round-04.log` — `8C2D908A754236726B4695ADA29FBFE0EF7ED8ADAFDE533DF259001ABF16DAD5`
- `universe-resume-20261104-124940-round-05.log` — `2689B4B422227BE500B0E813A7FC78559DE63089C6FA3041D4F780E877B70C1E`

This is a file-integrity/denominator audit only. BaoStock reuse rights remain not independently confirmed; publication/knowledge timestamps, historical completeness, immutable as-known-at-time revisions, full delisting-boundary coverage, and full corporate-action ledger remain absent. No in-window predeclared IPO boundary sample was available to check. Keep `F3=not_accepted` and `F4=not_confirmed`.