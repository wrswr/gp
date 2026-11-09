# F3 Qlib TAR streaming preflight — 2026-11-05

## Decision

The current auditor run is **not an acceptance**. It found the expected package layout and integrity, plus one disclosed index-universe discrepancy. The tool deliberately leaves source acceptance `not_accepted`, license `not_confirmed`, point-in-time eligibility `not_proven`, forecast effect `not_confirmed`, and C6 acceptance `not_accepted`. A separate independent review of this updated auditor is still required.

## What the preflight does

- `research/c6_qlib_tar_audit.py` hashes the archive in 1 MiB chunks, checks stable file identity, then streams the gzip TAR without extracting feature data.
- It enforces bounded archive entries, uncompressed bytes, per-file and total metadata bytes, duplicate/path/link/type rejection, and bounded validation diagnostics.
- It validates the publisher manifest shape, pinned Qlib commit, and container image digest; when requested, it also checks the exact release tag.
- It checks historical/future calendar ordering and boundaries, required `all`/CSI instrument files, interval syntax and target-date coverage, and the `close`/`volume` feature-file coverage.
- It reports index symbols absent from `all.txt` as a coverage discrepancy rather than a fatal format error. This follows the upstream validator's documented checks, which do not enforce that cross-file subset relation.
- The CLI only writes a fresh JSON receipt. It does not extract, train, connect to providers, touch application databases, or measure forecast accuracy.

## Current real-package run

Archive: `lab_tmp/c6_public_data_intake_20261105/qlib_bin_2026-11-04/qlib_bin-r03.tar.gz`  
Manifest: `lab_tmp/c6_public_data_intake_20261105/qlib_bin_2026-11-04/qlib_bin.manifest.json`  
Receipt: `lab_tmp/c6_public_data_intake_20261105/qlib_bin_2026-11-04/qlib-bin-tar-structural-audit-r08.json`  
Execution log: `lab_tmp/c6_f3_qlib_tar_audit_20261105/real-archive-audit-r08.log`

- Exit code: **3**, because one coverage discrepancy remains; the audit itself completed and wrote its receipt.
- Structure status: `discrepancies_reported`; no validation errors, unsafe paths, duplicate members, unexpected feature paths, or missing close/volume feature files.
- 67,926 TAR entries: 61,748 regular files and 6,178 directories; 731,885,763 uncompressed regular-file bytes.
- 6,502 historical sessions through 2026-11-04 and 6,543 future-calendar sessions through 2026-12-31.
- 6,174 `all.txt` securities, each with `close` and `volume`; requested samples SH600000, SZ000001, SH601398, SZ000002 all have both fields.
- Single discrepancy: `SHT00018` appears in `csi300.txt` but not `all.txt`. It is retained in the receipt under `index_symbols_missing_from_all`; it is not silently dropped or treated as accepted.
- Archive SHA-256: `dc917293925635189e982f47d35b960c3db8a9c3f11312c937673c8afdec21aa`.
- Manifest SHA-256: `df06bcfd1e5e6ed299cd0bb7fbef6f7d07f745bbe1afcfb5265eada10a342aa4`.
- Receipt SHA-256: `cca1a2000d50bb364654d5f7caf03227ca8d57b1b115d1227eea2b7aa182a09b`.
- Execution-log SHA-256: `5e46340d29da3767cf615c2eec5e175c2fa6bf0a3606f3f225d2d34eb27234e6`.

## Focused tests and preserved iterations

The current focused suite is **16 passed, 0 failed**, exit code 0. It covers manifest and release-tag checks, archive hash/size mismatch, unsafe paths, symlinks and duplicate members, stale target dates, missing features/required index file, future-calendar boundaries, the publisher's three-letter/five-digit instrument symbol, and the disclosed index coverage discrepancy.

Current test log: `lab_tmp/c6_f3_qlib_tar_audit_20261105/pytest-tar-audit-r08.log`, SHA-256 `6142074183c9eb637ad5acf1de695d92493dff56a40182bd46d9099b3c2a133c`.

All prior iterations remain present and must not be overwritten. In particular, the first version-2 real-package runs exposed rejected assumptions about membership dates and index-symbol subset checks; those receipts and logs are retained. Earlier version-1 result `qlib-bin-tar-structural-audit-r03.json` reported `consistent`, but it did not enforce the complete publisher-manifest contract and is superseded by version 2.

## Source hashes

- Auditor module: `3d1859224d277d49bc857a27a5143b64ce6777015e7610b2d7cacf1a85881ecc`
- CLI: `7e653f3dd4ab5bb64449582c1e760f6f50b6586d7b0b6a2ec7347beb4c784281`
- Tests: `503377940f2627b37cb4adf91f1ff3cbe21adc902329b50bfb81f5928d4ca0a8`

## Remaining F3 evidence gates

1. Independent review of the v2 auditor and its bounded-memory / path-safety behavior.
2. Resolve the `SHT00018` cross-file discrepancy from source evidence or keep it as an explicit exception.
3. Establish project-specific rights for the underlying market data; the repository's code license does not by itself grant rights to its upstream datasets.
4. Establish PIT universe and timestamp/provenance suitability for the intended research. Structural completeness is not PIT proof.

The publisher [release](https://github.com/chenditc/investment_data/releases/tag/2026-11-04) and [validator](https://raw.githubusercontent.com/chenditc/investment_data/main/qlib/validate_archive.py) identify the current package contract. The upstream [README](https://github.com/chenditc/investment_data/blob/main/README.md) lists multiple data-source prefixes and says scheduled updates require a Tushare token; it does not supply a project-specific data-rights grant. The repository [Apache-2.0 license](https://github.com/chenditc/investment_data/blob/main/LICENSE) applies to repository code and should not be interpreted as a market-data license.

Until these gates are closed, F3 remains `not_accepted`, F4 remains `not_confirmed`, and C6 remains `not_accepted`.
