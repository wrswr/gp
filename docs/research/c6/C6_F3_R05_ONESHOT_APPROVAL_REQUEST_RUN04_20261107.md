# C6 F3 R05 One-Use Approval Request — 2026-11-07

## Request state

Prepared one exact approval request; no signature has been created and no data container has run.

- Run ID: `c6-r05-f3-588ca1fab4854e57a5c4df25d288be16`
- Approval payload: `lab_tmp/c6_public_data_intake_20261104/baostock_qlib_runner_r05/approval-requests/c6-r05-f3-588ca1fab4854e57a5c4df25d288be16/approval.payload`
- Payload SHA-256: `579ff777e627bafd9942b557e00beae26bb9bf921e4df97f043c4ea33dd1f99d`
- Expiry: `2026-11-07T04:04:49Z` (one hour after issue)
- Image ID: `sha256:6fa3bb84509a2f3c32c55db685eb9d029aebabac66a5558557f2446c9963b1a1`
- Scope: offline, non-root, read-only input, forecast-only exploratory Qlib plumbing; memory 2 GiB, 2 CPU, 900-second timeout; no trading artifacts or predictive-effect claim.
- Docker execution: `not_started`.

The installed public key SHA-256 and `/etc/lumo-c6/approved-signer.sha256` both equal `efbbf58c8f0c454854f86b6b854bca943e5c54a960f3458f90726e995f31dd2d`. The private key was not opened or used.

## Approval boundary

This request binds the final runner, entrypoint, Dockerfile, shared runner, Qlib lock, R05 adapter, all four input files, Docker image ID, one-use run ID, limits, user/group IDs, and claim directory. Any source/input/image mutation invalidates it. Do not sign if the payload hash differs or if the expiration time has passed.

After the user signs the payload, the runner must still verify the trusted fingerprint and signature before it can create the one-use claim and start the offline container. A signature is approval for this one run only; it is not an acceptance result.