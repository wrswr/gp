# C6 F3 Qlib TAR path-collision hardening — 2026-11-05

## Scope

A code review found that the bounded TAR.GZ auditor rejected traversal and duplicate paths but did not reject a regular-file member that is also a parent path of another member. Such an archive cannot be safely extracted with ordinary file/directory semantics. The auditor now records all path prefixes and regular-file paths, rejecting the conflict in either member order. It also rejects overlong paths, paths deeper than 16 components, and aggregate path/prefix metadata beyond the configured 64 MiB / 2,000,000-prefix limits. The report schema is now `c6-qlib-tar-structural-audit-v3`.

No archive data was extracted or modified for this change. The real archive was scanned read-only.

## Changed development files

| File | SHA-256 |
|---|---|
| `research/c6_qlib_tar_audit.py` | `7cf96f3071fd71331f17739772af12c517abaac5b0f0e23ac4be6a5174a297cf` |
| `tests/test_c6_qlib_tar_audit.py` | `a2ddf29c192c43ddd9d3dcb77e85845ea392238ff81221a06f955507d00f9541` |
| `scripts/research_c6_qlib_tar_audit.py` (unchanged CLI) | `7e653f3dd4ab5bb64449582c1e760f6f50b6586d7b0b6a2ec7347beb4c784281` |

Pre-edit copies were preserved under `lab_tmp/c6_qlib_tar_prefix_conflict_fix_20261105/`:

- `research__c6_qlib_tar_audit.py.before`, SHA-256 `3d1859224d277d49bc857a27a5143b64ce6777015e7610b2d7cacf1a85881ecc`
- `tests__test_c6_qlib_tar_audit.py.before`, SHA-256 `503377940f2627b37cb4adf91f1ff3cbe21adc902329b50bfb81f5928d4ca0a8`

## Verification evidence

### Focused auditor tests

All 20 focused cases passed, including file-as-parent collisions in both TAR member orders and path depth/length bounds. No cases were removed or weakened.

- Run directory: `lab_tmp/c6_qlib_tar_prefix_conflict_fix_20261105/run-01/`
- Pytest log SHA-256: `c6239aef0b1f1aecc621c5f114c051959f43bbbcb63597152bad5cbd4fde05c6`
- JUnit SHA-256: `5e3040059bf68b0e3a1a80fb5653715e467d9a18aee86f230ad07c00c8b1eb40`

### Full development regression

The source-pinned regression completed with Python and Node exit code 0. Python: 43 selected test files, 456 passed plus 15 passing subtests, 0 failures/errors/skips. Node: 3 scripts passed, 23 UI contract scenarios total. The run pinned 94 source/test paths and recorded zero post-run hash drift.

- Run directory: `lab_tmp/c6_qlib_tar_prefix_conflict_fix_20261105/run-02-full-regression/`
- Run ID: `c6-qlib-tar-prefix-collision-fix-full-regression-run-17`
- Manifest SHA-256: `488a110de72b4be7065f6f5bdac630a4f722e9b5e066b588b6014ec48927ae5a`
- Execution JSON SHA-256: `617e49a672577519045a6ceb5e7000efa2c62f52e19bb44db3d4b8080ad53875`
- Pytest log SHA-256: `23ab9f25f830ef6c63c531a7607c63e542fb4e4e2253ad51fad33c6e64a0cc01`
- Node log SHA-256: `699347bee74c8a06e66bc3f67f08e31cf7791e35b9ed49ba50138e9359ca2f52`
- JUnit SHA-256: `3817f63131e32bdaa69f497aa0d94b2d2248a0664e8a8e42cc6b2aa3c1d16c1e`

### Read-only scan of the Qlib archive

The updated auditor scanned the existing archive and wrote receipt `lab_tmp/c6_public_data_intake_20261105/qlib_bin_2026-11-04/qlib-bin-tar-structural-audit-r09.json` (SHA-256 `0dd9dde0f681a74b883e42ee132adfc874a8e7dff93ac9075e4551ae2ac96efb`). Archive SHA-256 remained `dc917293925635189e982f47d35b960c3db8a9c3f11312c937673c8afdec21aa`; the scan confirmed stable identity and size. The new scan reports zero validation errors but retains the known `index_symbols_not_in_all_instruments` discrepancy: `SHT00018` appears in `csi300.txt` but has no matching row in `all.txt` or corresponding feature series. CLI status is `discrepancies_reported` (exit 3), not a clean pass. The r09 scan log is `lab_tmp/c6_qlib_tar_prefix_conflict_fix_20261105/real-archive-audit-r09.log`, SHA-256 `6a9142bd4e1a7984cc3c8a462927b9bd5221f9025f465b7bf6fe22aab24552b0`.

## Acceptance boundary and remaining gates

This closes the identified TAR path-type-collision defect and passes the focused plus full code regressions. It does **not** accept the Qlib data source or C6:

- The real archive still has the disclosed `SHT00018` index-coverage discrepancy.
- Project data-use rights and point-in-time correctness remain unproven.
- No real Lumo forecast-effect cohort was evaluated; effect remains `not_confirmed` and the 252-session confirmation clock is not evidenced as started.
- A separate independent review of this updated auditor has not yet been recorded.
- Overall C6 remains `not_accepted`.

No production data, services, real providers, models, collection, or trading behavior were used.
