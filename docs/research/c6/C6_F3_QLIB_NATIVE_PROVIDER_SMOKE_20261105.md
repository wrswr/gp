# C6 F3 Qlib dependency and native-provider smoke — 2026-11-05

## Environment

No installation was necessary. The already-built isolated Linux image localhost/lumo-c6-f3-alphadojo-qlib:20261104-r02 was inspected by immutable image ID sha256:6d92ddeabd3c46d1d6fa4e7c549a70bfdd1aedb866d8c165e8304fb8c374cab1.

An offline, read-only, non-root container probe confirmed Python 3.10.22, pyqlib 0.9.7, LightGBM 4.7.0, MLflow 3.12.0, NumPy 2.2.6, and pandas 2.3.3. Probe log SHA-256: f4985ea7aa7418e8ec2e2a404c6cec63910b527562db94b141258b94421c43be. No host venv or application dependency files were changed.

## Test-data intake and safety

Downloaded only the public qlib_bin.tar.gz asset for GitHub release tag 2026-11-04 into lab_tmp/c6_public_data_intake_20261105/qlib_bin_2026-11-04/. Its size is 570,637,931 bytes and SHA-256 is dc917293925635189e982f47d35b960c3db8a9c3f11312c937673c8afdec21aa, matching the release manifest. Manifest SHA-256: df06bcfd1e5e6ed299cd0bb7fbef6f7d07f745bbe1afcfb5265eada10a342aa4.

Before extraction, a streaming tar scan found 67,926 entries (61,748 files; 6,178 directories), 731,885,763 uncompressed regular-file bytes, one top-level qlib_bin, and zero unsafe paths, duplicate names, links, sparse or special entries. Extraction used a 1 MiB copy buffer into the isolated lab_tmp/.../provider-data-r01/qlib_bin directory; it did not load the archive into memory. Inspection receipt SHA-256: 3f97a6ed9261eda2db5f15e80f41d0e43eb8f1d71ea82227c1a81eecb3298bbd. Extraction receipt SHA-256: 17d71e7d59500b794a4972af5c1e27337f99ec3da6a33c7fe22fad386c6ddfda.

## Native-provider smoke

Ran Qlib 0.9.7 from the pinned local image with --network=none, read-only root filesystem, non-root UID 10001, read-only provider-data mount, 2 GiB memory limit, 2 CPUs, and a 128 MiB temporary filesystem. qlib.init succeeded. Qlib read four calendar sessions (2026-10-30, 2026-11-02, 2026-11-03, 2026-11-04) and $close/$volume for four securities (SH600000, SZ000001, SH601398, SZ000002): 16 rows and 32 non-null feature values. Exit code 0.

Final smoke log SHA-256: f8f34fd8f11e48eb07e723fc75259c43ff7fa162eaf8c1db92cabe15ecd8780a.

Two earlier exploratory logs are retained. r01 passed the provider-spec dict keys to the feature API and returned no rows; r02 selected five securities whose membership ended 2025-09-30, outside the requested 2026 window. r03 used active securities and returned the expected data. These are recorded as debugging attempts, not successes.

## Acceptance boundary

This proves that the existing Docker dependency image can initialize Qlib's native provider and read the pinned community data sample with bounded memory and read-only mounts. It is only a technical integration smoke. It did not train a model, generate or score Lumo forecasts, verify historic point-in-time membership, or validate corporate-action adjustments.

The release manifest and archive digest identify bytes but do not establish rights to reuse the underlying third-party market data. The GitHub repository lists Apache-2.0 for its scripts/docs and describes several upstream sources; that code license is not treated as a dataset license. Qlib's own initialization docs warn that its example market data may be imperfect. Keep F3 data acceptance not_accepted, F4 forecast effect not_confirmed, and overall C6 not_accepted.

## Primary source references

- Release assets and manifest: https://github.com/chenditc/investment_data/releases/tag/2026-11-04
- Repository and source descriptions: https://github.com/chenditc/investment_data
- Qlib initialization and data-quality note: https://github.com/microsoft/qlib/blob/main/docs/start/initialization.rst
