# C6 F3 BaoStock R05 Qlib runner closeout — run 59

Date: 2026-11-07 (host local time, Asia/Shanghai)

## Scope and authorization

Executed one frozen, one-use, offline Qlib plumbing run for the R05 exploratory input bundle after the earlier approval request had expired. The new approval request was bound to the exact source hashes, input hashes, immutable image ID, run ID, non-root UID/GID, resource limits, claim root and Docker command. Under the user's prior explicit full-operation delegation, the matching local Ed25519 key produced a one-run signature; the private key was not printed or copied. OpenSSL verification succeeded before the runner consumed the approval.

This was an isolated research execution only. The Docker invocation used --network=none, read-only root filesystem, read-only input bind, no output bind, non-root UID/GID 1000, dropped capabilities, no-new-privileges, 2 GiB memory/swap, 2 CPUs, 64 pids, 64 MiB tmpfs, 100 MiB file-size cap, and 900-second timeout. No provider, production service, order, trade, or portfolio operation was used.

## Result

- Run ID: c6-r05-f3-ccef29e36e374ecb8c54f5b1cbf8dbce
- Approval payload SHA-256: c258eecf6f712c73631eb06b48a86d74be2e0dfd4b9f3bffabdef01cdc260137
- Approval signature SHA-256: f2edefa207cb1b0c8d4b3fe503d4152add8745405bf6cf846901d785162724fe
- Immutable Linux/amd64 image ID: sha256:6fa3bb84509a2f3c32c55db685eb9d029aebabac66a5558557f2446c9963b1a1
- Qlib version: 0.9.7
- Exit code: 0; container_result_verified=true; no timeout or output-limit violation.
- Forecast denominator: 3,866 expected / 3,866 emitted.
- Independent artifact audit: all 3,866 (code, session) keys unique, equal to the frozen forecast split, and all prediction values finite.
- The one-use claim was consumed. The --rm test container is absent from docker ps -a after completion. The main lumo-trade app stayed healthy at 127.0.0.1:7070; its research summary API returned HTTP 200.

### Frozen inputs

| File | SHA-256 |
|---|---|
| manifest.json | 012a23f72fb94c0714e04d0ad7452eff876d5d184c21fc59578eed294b1ebad7 |
| rows.jsonl | 63c8f6ba7581ac38cdd5ea05a47c293e5b0da2f466cfb52541f439f4640d0e57 |
| coverage.jsonl | ac25573fb16749bf5c43d3fe820d6a1f6326fb3ac5e0adb0a10e4231016fc0e5 |
| preparation-receipt.json | 0ef04b7dff6612f44880679085921937260440e004ff19de9e3b5815ac271797 |

### Frozen source and dependency hashes

| File | SHA-256 |
|---|---|
| research/c6_f3_baostock_r05_linux_runner.py | 0ca87aef5cd2a1f06d8059fce0549e39ce9c4e4a4fa9b01e93c8e2f42b9b0117 |
| research/c6_f3_baostock_r05_container_entrypoint.py | 376d42add8c5b9aaf7c1689307575a668837ae7b5cc3507c7324e94f7790cb65 |
| research/Dockerfile.c6-f3-baostock-r05 | af734d2e6a84d9007c4ce80f20f67691ec45390d6bfc493d00543eed49555af6 |
| research/c6_f3_linux_docker_runner.py | 7ae1e460f11d509987511f1fab8d9aff934c12802e394743bf72aeb128bf1c15 |
| research/c6_f3_baostock_r05_qlib_adapter.py | 76ed3d69a11faea965c2c192cb7c1884acc7d5cc9dc0d5f86b204e5470232b48 |
| research/requirements-qlib.lock | 027f826a043a28a07b2316b6c45b58d2e40059f8e64a344b9ffb155aad8f26c0 |

## Artifacts

All artifacts are under:

lab_tmp/c6_public_data_intake_20261104/baostock_qlib_runner_r05/runs/c6-r05-f3-ccef29e36e374ecb8c54f5b1cbf8dbce/

| Artifact | SHA-256 |
|---|---|
| launcher_receipt.json | 6550e4a8bfe2014511d8a8b6fd60982e1472fd628b7f084f835ad631c9fd5cef |
| result.json | cf513889711a2b2af4e42827ab58adfd8aa5ceafaad7f2c2a0e547b84437d3bd |
| launcher.stdout.log | 907af1649fa76a31856b83a93572611694f87d435bf5e857cd8fdd7f9befb727 |
| launcher.stderr.log | 8850b56594c3c9b82aeb2cdec2c5de4f902ec7d3ca17c4ede115e029608af117 |

The stderr log contains non-fatal Qlib/MLflow environment warnings: the file-store backend is deprecated, UID 1000 has no passwd entry inside the image, and Git is absent so Qlib could not log a Git diff/status. Qlib initialized, produced the result, and the runner's exact result contract passed. These warnings do not change the source-data or effect status.

## Acceptance boundary

This closes the R05 offline Qlib runner execution and result-integrity step. It does not admit the dataset or establish forecast accuracy:

- F3 source acceptance remains not_accepted.
- Source-use rights remain not_independently_confirmed.
- Point-in-time membership and publication/knowledge-time remain not_proven.
- Corporate-action and adjustment lineage remain incomplete.
- F4 genuine Lumo forecast effect remains not_confirmed; this run is not a contemporaneous Lumo forecast archive and does not count toward the preregistered confirmation period.
- Trading artifacts remain disallowed.

The successful run must not be presented as a prediction-quality result.
