# F3 no-token deterministic date-snapshot sample preparation — 2026-11-04

## Change

The isolated BaoStock research collector now supports a deterministic sample from one exact date-specific universe snapshot. Pass `--sample-date`, `--sample-seed`, and `--max-instruments` together. It verifies the selected snapshot file against its receipt, includes only rows explicitly classified as SH/SZ equities, ranks eligible codes by `SHA256(seed || NUL || date || NUL || code)`, and records the sorted frame hash, selected-code list, and selected-code hash in the crawl summary. This avoids the prior lexicographic-first sample and is stable across Python sampling-library versions. The provider-returned dated snapshot is not accepted as complete PIT evidence.

The collector still calls `bs.login()` without a token. This is a no-token BaoStock path; Tushare was not contacted. A deterministic sample is reproducible for software tests but is not asserted to be statistically representative or a complete point-in-time universe.

## Verification

- `python -m pytest -q -p no:cacheprovider lab_tmp/c6_public_data_intake_20261104/baostock_crawl/test_baostock_receipt_lineage.py` — **7 passed**. Coverage includes reproducibility, exact-frame hashing, provider-receipt mismatch, duplicate stock rows, sample bounds, and preserving the original data run ID in a rebuilt summary.
- `python -m py_compile` for the collector and its regression test — passed.
- Offline run against the already audited 2026-10-30 local universe snapshot: **100 selected from 5,223 explicitly classified equity codes**; eligible-frame SHA-256 `634eeae35e2ab3185caea3babfab45857afc34117cede3a2469b51307edfb35c`; selected-code SHA-256 `53e4c2c20337a1678e9069189c9008b313fccb8607d80d44a460de793600f771`.
- Persisted sample receipt: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/sample-100-2026-10-30-seed-c6-internal-research-2026-10.json`, SHA-256 `B499DA9A8ED1391F6A36BCD80E7A9B0B66871C215193C46B0D2E94FE57975A85`. It contains the 100 selected codes and binds the universe file and receipt hashes.
- Regression log: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/sampling-regression-05.log`, SHA-256 `9093D54793293A7217CE031999C019FF67210264B9533D4BB1E0E217E038EC8A`.

## Preserved interrupted acquisition attempt

I started a separate random-100 pull, then found it redundantly requesting the same October daily universe snapshots already present locally. The response rate was about one request per 20 seconds, so I stopped that duplicate attempt before requesting any bars or adjustment factors. Its partial output is retained at `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/2026-10-01_2026-10-31-random100/` with disposition `cancelled_after_partial_collection`: 5/17 expected universe snapshots, 0 bar files, 0 factor files; 8 API calls were attempted (calendar 1, security master 1, universe 6), while the sixth universe request had no completed artifact. The source's stale lock and all received artifacts are retained as attempt evidence; do not resume this duplicate output. The completed October selected sample remains untouched.

The previous local-snapshot approach avoids re-fetching the 17 universe files. A separate new output can reuse those hash-bound source artifacts if a small random stock-history acquisition is later justified; this change alone does not perform that acquisition.

## Acceptance boundary

This closes a reproducible sample-selection code gap only. The incomplete duplicate pull produced no new price bars. Source-use/redistribution rights, BaoStock point-in-time completeness and knowledge time, complete corporate-action history, source admission, contemporaneous Lumo forecast snapshots, and F4 effect confirmation remain unproven. F3 remains `not_accepted`; F4 remains `not_confirmed`.

## SHA-256

- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/baostock_pit_crawler.py`: `99088AD9460078C3A5FD97E8583130DEF2ABAF167F149C94554E03FE1D204A82`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/test_baostock_receipt_lineage.py`: `A0102D1B92205BFBCBB45E70FDF0E6FFBC96533C41F8A716089683FC43532075`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/README.md`: `55F8F896230D861EFC1CB2F69C3B0EE0CC6E11AEC2E5E84463C7ED367E87CEBE`
- partial attempt manifest: `60CC89B4B732E72732634DA6E86B11C5BF7246EA4E7ACF681BEF54EBD9D546D0`
- partial attempt summary: `99588DAE20E7186B7AE88E590CB8FF7F65293C2713A9A24789B291D866E88B77`
- partial attempt disposition: `7C155BEBDFA06F911B17611FC9574ED638F0317C539D81E1D9B5CB0DD9483654`
