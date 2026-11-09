# F3 BaoStock no-token sample intake and preparation audit — 2026-11-04

## Result

BaoStock collection and offline preparation completed without an API token. The collector uses `bs.login()` with no token. No Tushare credential or endpoint was used.

The source package contains a deterministic, seed-bound selection of 100 explicitly classified SH/SZ equities from the provider-returned 2026-10-30 universe snapshot. The sample frame contained 5,223 eligible stock rows. Across the October date range, the selected 100 codes have 17 open sessions and 1,700 expected security-session bars; all 1,700 are present, with no selected-member bar missing and no returned bar outside the provider snapshot. The prepared bundle is limited to data-structure testing.

## Collection

- Source directory: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/2026-10-01_2026-10-31-random10-seed-c6r1/`
- Final expansion run ID: `9f5142cb-e379-45c2-b63e-a236598603c3` (resumed from the completed 10-code pilot `4ab48e2c-734b-4438-bd1b-9790b35dad4a` using the same deterministic selection).
- Total provider calls: 200 (10 daily-bar and 10 factor calls in the pilot, then 90 daily-bar and 90 factor calls in the expansion); serialized, one process, with the local daily cap of 10,000.
- Source artifact count: 219; completed universe snapshots: 17/17; selected securities: 100/100; daily bars: 100 files and 1,700 rows.
- Adjustment factors: 100 files were requested and recorded, but only 8 rows were returned across the package; the remaining files are empty. This must not be interpreted as proof that all corporate actions are covered.
- Source `manifest.jsonl` SHA-256: `284c7473f40f753701bc316992e47ed949130c104736df13fa7e1ee9943eae2b`.
- Source `crawl_summary.json` SHA-256: `643e6d29c22b90df561f7991f198674d7183fbd98e5114f60538166e0dcd8229`.
- Eligible 2026-10-30 frame SHA-256: `634eeae35e2ab3185caea3babfab45857afc34117cede3a2469b51307edfb35c`.
- Selected 100-code list SHA-256: `53e4c2c20337a1678e9069189c9008b313fccb8607d80d44a460de793600f771`.

## Prepared bundle and audit

- Prepared bundle: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/bundle-random100-2026-10-30-seed-c6-internal-research-2026-10-lineage2/`
- Bundle manifest SHA-256: `EF345DCD3C543549BD81C1B42AD8B6D810090A6E31E4844ED2B3D008B2A56F59`.
- Preparation receipt SHA-256: `0D024C4DF1CD1E87A403769C32A35A7A7CBD332BEE96A04167BC2602E761A63C`.
- Prepared bars: 1,700 rows, SHA-256 `AE505FA114027192E7A154F917092372CD83810879DCDF4FF84A791BB0F4FF73`.
- Coverage ledger: 1,700 rows, SHA-256 `90D2163E9687062FF13EA878852C183784890A69BEDE27D6836C786765F2B1A2`.
- Independent prepared-bundle audit: `audit_status=passed_for_selected_exploratory_scope`; `expected=observed=1700`; `missing_member_bar_rows=0`; `not_in_provider_universe_rows=0`; 100 securities, 17 sessions.
- Independent audit JSON SHA-256: `E9F00614491E004B6260E9E486185120F01DA04EC610B716C277EF2E53ADD4A8`.

The preparation adapter was updated to retain and cross-check the collector's deterministic sample metadata against the selected bar files and the date-specific universe artifact and receipt. The output labels the method `sha256_ranked_date_snapshot_equity_sample_v1`; it explicitly records that the sample is not representative. This change does not modify product runtime or admit the package to the trusted resolver.

## Verification

- `python -m pytest -q -p no:cacheprovider tests/test_c6_baostock_intake.py` — **10 passed**.
- `python -m py_compile research/c6_baostock_intake.py tests/test_c6_baostock_intake.py` — passed.
- Test log SHA-256: `86313FBC0B3DE61CB196EFF67B6BCB8731C4FF0CA13F9323D19FFDCC93ED6286`.
- Adapter SHA-256: `056D018D97693A4F3BF07A69450ADA4C410FDC08829E615EE818FA13342D3B43`.
- Adapter test SHA-256: `EB4ECF18815C02AD64414A7CBC043486A2F930AC8C4C5CC81B0F421DB1C6F8F0`.

## Acceptance boundary

The selected-scope structural audit passed. Formal F3 remains `not_accepted`: the provider's source-use/redistribution basis is not independently confirmed, provider publication/knowledge timestamps are absent, historical point-in-time universe completeness is unproven, all-A-share coverage is not established, and the observed adjustment-factor rows do not establish a complete corporate-action ledger. The bundle is not admitted to the product resolver.

F4 forecast effect remains `not_confirmed`. No contemporaneous Lumo forecast snapshots or matured labels were joined to these bars, and this one-month market-data sample cannot estimate forecast accuracy or represent the requested longer prospective confirmation period.
