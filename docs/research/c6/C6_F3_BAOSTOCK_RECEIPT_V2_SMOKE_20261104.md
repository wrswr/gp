# C6 F3 BaoStock receipt-v2 smoke and selected-scope re-audit — 2026-11-04

## Summary

No Tushare token was configured, so no Tushare request was sent. The already-authorized no-token BaoStock collector was used for a bounded, one-trading-day live smoke in an isolated `lab_tmp` directory. No product source, database, resolver, or service was changed.

The run completed successfully:

- Run ID: `f7798b20-e84d-4e98-9e7e-e47abc0341fd`
- Requested session: `2026-10-08`
- API calls: 5, serial, within a local cap of 20
- Artifacts: 5; each uses receipt schema v2
- Rows: 16,455 total — 9,030 security-basic, 7,423 provider-returned universe members, 1 calendar row, 1 daily bar, 0 adjustment-factor rows
- Sample: one lexicographically selected security, `sh.600000`; this is not a random or representative sample
- Collection status: `complete_for_selected_scope`

The new independent structure audit passed: all 5/5 artifacts matched their receipt SHA-256, byte count, row count, and CSV header. It verified the v2 transform identifier, collector source hash, and dependency hash for the universe-derived fields. The daily bar had valid positive OHLC values and belonged to the one-session provider snapshot.

The existing October sample was re-audited with the updated v1/v2-aware auditor: 39/39 artifacts passed hash, size, row-count, and structure checks; 170 bars across 10 selected SH symbols and 17 open sessions had matching snapshot membership. The auditor retains 17 explicit v1 receipt-lineage gaps rather than modifying historic receipts.

## Artifacts

One-day data directory:

`lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/receipt-v2-smoke-2026-10-08/`

October selected-scope data:

`lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/2026-10-01_2026-10-31/`

Audits and logs:

- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/receipt-v2-smoke-2026-10-08-audit.json`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/receipt-v2-smoke-2026-10-08-audit.log`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/2026-10-01_2026-10-31-audit-v2-check.json`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/2026-10-01_2026-10-31-audit-v2-check.log`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/collector-receipt-v2-offline-tests.log`

## Verification and hashes

- Python compilation of collector and auditor: passed.
- Offline receipt-lineage tests: 2/2 passed. The negative-width test intentionally logs a rejected transformed row and verifies no completed artifact is admitted.
- One-day live BaoStock smoke: 5 API calls; successful login/logout; no failure records.
- One-day independent audit: `passed_for_selected_exploratory_scope`, 5/5 artifacts.
- October independent re-audit: `passed_for_selected_exploratory_scope`, 39/39 artifacts; all 17 historic v1 universe receipts remain marked with lineage gaps.

SHA-256:

| Artifact | SHA-256 |
|---|---|
| `baostock_pit_crawler.py` | `545383F33E2C16CF3D697A01CE59DD478D69786F9009DDF36C01FD1DFBC3B532` |
| `audit_baostock_selected_scope.py` | `7CEF7DED1A58788E263A9E5319A5E165666495759BCD43D97A23E893EDCC4BC8` |
| `test_baostock_receipt_lineage.py` | `94E96347E0E62B9244B969ED243207A0F166DAE05305C047AC7C90068964693` |
| offline test log | `D3ABEBB17BC8F185E86EEEED6F61A475DB9E916FD40E1798745052F05827025B` |
| one-day `crawl_summary.json` | `48CFC956673B8118CCA50E4EF27D6D40AC78B89A5D34FFB0DAD5D64B7232C9FF` |
| one-day `manifest.jsonl` | `59CF88336C72C282AD78B07FB339815B54A546CD0B38A36466830D74E5850EB6` |
| one-day audit JSON | `EEF000D580E9FF06A503A6C26FF5A5536ACA8BDCAA0CB5CEA734E569F971C127` |
| one-day audit log | `85519DAF704863FF5632377B4C013428EDD09599F396EE4F2C9081AC55F2F903` |
| October `manifest.jsonl` | `C1BF4C3789A9D18114C77384CF74CB11C59F595FDD798A2891B4334C6ECF2DA4` |
| October audit JSON | `F7572E20F077089D697202FD12655D561BDEFC3E92BADEE7D824E03677BC5BC1` |
| October audit log | `DA6FA6394A979D35E827C1DB10152284E432B0129AB4EADD35AF72CE290B3DED` |

## Acceptance boundary

This confirms the crawler's bounded request path, v2 receipt lineage, and selected-scope structural consistency only. It does not verify upstream data-use rights, historical point-in-time membership completeness, source knowledge timestamps, full corporate-action/event history, or prediction quality. The adjustment-factor endpoint returned empty files in both collected scopes; that is an explicit data gap. The code-format coverage is SH/SZ only.

F3 remains `not_accepted`; F4 forecast effect remains `not_confirmed`. These data remain isolated under `lab_tmp`; do not load them into the formal resolver or product runtime.

## Source

- BaoStock API reference: https://github.com/baostock/baostock/blob/master/docs/pythonAPI.md
- BaoStock access rules: https://www.baostock.com/blacklist
