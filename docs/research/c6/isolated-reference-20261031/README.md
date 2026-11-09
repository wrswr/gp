# Imported C6 reference material — 2026-10-31

These files were copied byte-for-byte from the isolated C6 work root into the development documentation tree. This is a documentation import only; it does not freeze or approve designs, authorize execution, or constitute C6 acceptance. F1/F2 implementation and tests already live at the development-tree paths recorded in `../C6_MERGE_AND_COMPREHENSIVE_TEST_REPORT_20261031.md`.

## Imported files and SHA-256
- `C5_C6_HANDOFF_20261031.md` — `95ab2a93c7ce0fbc71075044d3eff92384482bf6890bcd18c9fa8f408db6c9ef` (historical pre-F1/F2 handoff; superseded, not current acceptance evidence)
- `C6_F1_FORECAST_READINESS_AUDIT_20261031.md` — `425f588a45b1f6e581969846b5e342749bf70121b203da29a851b236465df4e3`
- `C6_F1_F2_TEST_CLOSEOUT_20261031.md` — `f0937f9b4719fd714ab3cf6e99553966689f2c9b73933e74e6a3f5c5fa532396`
- `C6_F2_CONTRACT_IMPLEMENTATION_CHECKPOINT_20261031.md` — `52284c02f04dce9d49194f3b5a9e9fec3a0d3b7bfd352b5663491993d97b71f0`
- `C6_F2_SCHEMA_FREEZE_RECORD_20261031.md` — `b92a03454cbb480da5c3376afc9b4ac1e4ff4b17042c76a515d718e8d6a51ba2`
- `C6_F3_INPUT_INTAKE_CHECKLIST_20261031.md` — `3fa42e60da134125aca82bdc5ebfad0a96c8374cf27541016ff4701f6ce6e7d2`
- `C6_F3_LINUX_RUNNER_PREFLIGHT_DESIGN_20261031.md` — `958af5678262183b52838fda7de4d15cd60205ee4c14b452f915a3b268583fb3`
- `C6_F3_OFFLINE_SAFETY_ACCEPTANCE_MATRIX_DRAFT_20261031.md` — `8d904c5bf1b89a5d8a2525838a6ee8def23a534c1fb65b9945842a18afa5da17`
- `C6_F5_PRODUCT_SEMANTICS_DECISION_DRAFT_20261031.md` — `339bdb2403cba1e90cdc60cd713692410f66ca88bccb646aa2780a0582483d61`
- `C6_FORECAST_ONLY_EXECUTION_PLAN_20261031.md` — `b3bf9ad2bc76923ffeb769282589e9b1aa66864291f3f5896d6955fc4b95e2d3`
- `C6_FORECAST_ONLY_SCOPE_20261031.md` — `7212939c1ffc1413f33a27603314bf01695d1dfca6802bb3fc2dba35cc056b85`
- `C6_LAST_WEEK_100_STOCK_EVALUATION_READINESS_20261031.md` — `f647939203aedebebab1d3563a29f5be88e0dbd2a426914217b21f9912945b57`
- `C6_PROSPECTIVE_FORECAST_DATASET_CONTRACT_DRAFT_20261031.md` — `e4cbdb849173038bf10007fa88ea5f0dd0be0dcf4437442a7bce1bc12b427600`
- `C6_TREND_FACTOR_CANDIDATE_CONTRACT_20261031.md` — `c9bbd091bf9eac2be6417c89462c58cb67d5b1bae10a8c80fec11e5c20d442a9`

## Current development-tree artifacts (not byte-for-byte imports)

These were refreshed against current development-tree sources or corrected in place; they supersede the matching stale isolated snapshots archived under `../archive-20261031/`.
- `../C6_F1_DATA_READINESS_MATRIX_20261031.json` — SHA-256 `BF0044D9893D4A81DB5BF5EF2BEE7C1F8C32F117C03816183EB42A5D8B20140A`; next gate now records F3 real-data PIT/snapshot/calendar/mature-label intake; readiness remains not ready.
- `../C6_F2_PRODUCT_CONTRACT_CROSSWALK_20261031_CURRENT.md` — SHA-256 `C887E31BC4398F49642F33DD18F87E6EFFBB017A8005884D8AEF4F000C24391E`; current source hashes and static API/UI wiring check.
- `../C6_F2_INDEPENDENT_REVIEW_20261031_CURRENT.md` — SHA-256 `1B9441D2B5528972FCEA184767F1D802A0E6B01C4C6DCE7FB049EA736E2707B4`; disposition NEEDS CHANGE for F2 return-target versus legacy close-price interval calibration. Static review only.
## Important status boundaries

- The F3 safety matrix is explicitly `DRAFT / NOT FROZEN / NOT EXECUTED` and records 0/49 executions. It is not runner approval.
- The F3 execution plan now states a data-first sequence, but its old plan hash is still referenced by existing freeze/matrix records. Treat those old bindings as stale; do not claim a consistent frozen package.
- The F3 preflight requires an approved, licensed immutable data bundle before runner implementation, and separately approved one-use synthetic and real-data container runs. No container execution or image pull is authorized by this import.
- The F5 semantics document remains an unapproved decision draft. It records confirmed forecast-only/no quant trading, query-then-save candidate pool, initial mock account, and after-hours price display excluded from future inputs; remaining product decisions are still open.
- F2 schema freeze is only a local contract baseline. The historical isolated review references an earlier validator hash; the separate current-hash review in the development tree still requires a reviewed target/calibration adapter before compatibility can be claimed.
- The 100-stock readiness report documents missing point-in-time data. Existing 22-code results are not a random 100-stock evaluation.

## Historical archive

Six superseded snapshots are preserved byte-for-byte under `../archive-20261031/`; see that folder's README for hashes and interpretation.

## Superseded isolated snapshots archived

The stale snapshots below are preserved byte-for-byte in `../archive-20261031/`; hashes and status are recorded in that folder's README. They are not current acceptance evidence:
- `C6_F1_DATA_READINESS_MATRIX_20261031.json` (old next-gate value pending F2 freeze)
- `C6_CHANCELLOR_INDEPENDENT_REVIEW_20261031.md` (prior validator hash)
- `C6_F2_PRODUCT_CONTRACT_CROSSWALK_20261031.md` (prior source hashes)

## No code migration in this documentation pass

F1/F2 implementation and tests were already present and hash-identical in the development tree. These merges update documentation and evidence tracking only; no test was run as part of this pass.


