# C6 F3 BaoStock exploratory bundle preparation and audit — 2026-11-04

## Result

No token is needed for the BaoStock path used here. The Tushare collector was not called. I prepared isolated, hash-bound exploratory bundles from the already collected BaoStock files and ran the independent prepared-bundle auditor against both bundles.

| Scope | Securities | Sessions | Expected rows | Observed bars | Missing selected-member bars | Audit |
|---|---:|---:|---:|---:|---:|---|
| 2026-10-08 smoke | 1 | 1 | 1 | 1 | 0 | passed for selected exploratory scope |
| October selected sample | 10 | 17 | 170 | 170 | 0 | passed for selected exploratory scope |

The October sample is lexicographically selected, not random or representative. Its 17 historical v1 universe receipts lack transformation-lineage receipts; the audit reports and preserves all 17 gaps. The one-day v2 sample has complete source receipt lineage.

## Reproduction and data handling

The development-side adapter `research/c6_baostock_intake.py` streams gzip CSV input and emits separate JSONL bars and a full security × session coverage denominator. It verifies source artifact receipts, hashes, byte counts, row counts, and schema before conversion; it also binds each output row to source artifact and receipt hashes. Bounds are 100 selected symbols, 500 sessions, and 50,000 selected membership keys. It does not use pandas or load the full market dataset into memory.

Prepared bundle directories:

- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/receipt-v2-smoke-2026-10-08-final2/`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/october-selected-sample-final2/`

The independent audit tool is `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/audit_prepared_baostock_bundle.py`. Its two audit receipts are:

- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/prepared-v2-smoke-final2-audit.json` — receipt SHA-256 `C7EDE8861E06AEEEFF7898D85ED189499922B70217DD135AA8457D74FE2D6587`
- `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/prepared-october-final2-audit.json` — receipt SHA-256 `6E5320BF6AA38ABA4A7F4CDD8EF754F361F31AA79AA13E36221F203DC2C55751`

The audit checks prepared manifest/receipt consistency, source-manifest binding, source artifact and receipt hashes, exact output fields, duplicate/unexpected keys, complete coverage denominator, and observed/missing bar consistency. It does not establish source rights, point-in-time completeness, or predictive value.

## Tests

Final focused regression: **23 passed in 6.78 seconds**. The command covered the BaoStock receipt-lineage tests, adapter tests, F3 real-market runner tests, and F3 public-market sample tests. Python compilation of the adapter, collector, both auditors, and test modules also passed. Full output is retained at `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/f3-baostock-final-verification-run-03.log` (SHA-256 `98E72AD4E28C2A2BE4DE5B7F307FB3A8291EFEF8921B6AE5E6CFE454960F3EBE`). An earlier adapter test exposed path-check ordering; the check was fixed and this final suite passed. The earlier failure is not represented as a pass.

## Integrity hashes

| Artifact | SHA-256 |
|---|---|
| `research/c6_baostock_intake.py` | `F0D84E4657881067760B618D074CB51CBF1AEAE58DF6C8CA8ADC6D220FCF3D98` |
| `baostock_pit_crawler.py` | `545383F33E2C16CF3D697A01CE59DD478D69786F9009DDF36C01FD1DFBC3B532` |
| `audit_baostock_selected_scope.py` | `7CEF7DED1A58788E263A9E5319A5E165666495759BCD43D97A23E893EDCC4BC8` |
| `audit_prepared_baostock_bundle.py` | `52616AFBCE92908B4E37513271651979B5A8339043954FC996FB6EF3B9A409FB` |
| `test_baostock_receipt_lineage.py` | `94E96347E0E62B9244B969ED243207A0F166DAE05305C047AC7C90068964693` |
| `tests/test_c6_baostock_intake.py` | `CE7470A50DA40218E4CBBD9F753E12561631B1F115EBB8286888CFECE51F00AD` |
| final test log | `98E72AD4E28C2A2BE4DE5B7F307FB3A8291EFEF8921B6AE5E6CFE454960F3EBE` |
| one-day prepared bars | `C4D08CAD8FE6AD65AB93D2A425EB309972AC5AF1C92A2132CE26E09830341AD1` |
| one-day coverage | `7BE6E34A4BCF7C8E6658DCD6C15C77651F287964C195A7CE5A2B75CAD6078234` |
| October prepared bars | `9112476D43C21E9D56A49CFFD31E1ECB69094679BEE0E39D714078297F775CF3` |
| October coverage | `0D0C5D0FACDE9B250A0F9482C49A207A816AB27805D0870438A00B90FA7C977E` |

## Acceptance boundary

Both prepared bundles explicitly retain `acceptance_status=not_accepted`, `effect_status=not_confirmed`, `pit_eligibility=not_proven`, and `product_resolver_admission=false`. The adjustment-factor endpoint returned zero rows. Source-use rights and source knowledge time remain unconfirmed. This work validates bounded ingestion, receipt lineage, conversion, and selected-scope structure only; it does not validate forecast accuracy or admit the bundle to product/runtime data paths. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.

See also `C6_F3_BAOSTOCK_RECEIPT_V2_SMOKE_20261104.md` for raw collection details.

## Authentication and rights recheck — 2026-11-04

No access token is needed for the BaoStock Python API path used by this collector. The collector uses the documented `bs.login()` call without a token field; the official stock-basic API example shows the same no-token login pattern. This is distinct from Tushare, which was not contacted. The official documentation pages inspected here describe API calls and data fields, but do not provide a specific grant for redistribution, long-term caching, or product use. Therefore source-use rights remain `not_independently_confirmed`; no-token access does not change the acceptance gate.

Official references: https://www.baostock.com/mainContent?file=stockBasic.md and https://www.baostock.com/ .
