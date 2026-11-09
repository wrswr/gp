# Current-source Docker image build and smoke — run-40 (2026-11-07)

## Result

A fresh, separate candidate image was built from the current E:\lumo-trade development tree. It was not started as a service and did not replace or retag lumo-trade:local.

- Build command: docker build --pull=false --progress plain --tag lumo-trade:c6-source-current-20261107-r01 .
- Build definition: repository-root Dockerfile; package import check completed with runtime imports: OK.
- Candidate tag: lumo-trade:c6-source-current-20261107-r01
- Image ID: sha256:2ef4e841214121f970078704d16f74bf2792cb58a5354833ad76aec0f1beb3e6
- Image creation time: 2026-11-06T17:19:21.277179912Z (Docker UTC timestamp; local time 2026-11-07 01:19:21 +08:00).
- Image size: 1,205,362,434 bytes.
- The root Dockerfile dependency install layers were cached. No Qlib data or user runtime database was copied into the image. .dockerignore excludes runtime/, data/, lab_tmp/, tests/, caches, and models.

## Source-to-image verification

All 18 selected C6 product/runtime source artifacts matched the development tree byte-for-byte by SHA-256. The compared set covers the app route registry, candidate snapshots, daily forecast services and UI, P3/Kronos adapter, K-line service, C6 research summary reader/data/template, and C6 evidence/auth helpers.

Full comparison: lab_tmp/c6_source_current_image_20261107_run01/image-source-hashes.txt (SHA-256 1782617F9EFF95AB4707481DDFBEE15C48B431583A287F07C57CEA7AE98CF3F4).

## Isolated packaged-image smoke

A disposable container using only this image passed:

- 9 expected route registrations: candidate snapshot save/list/detail, daily forecast preview/run/evaluation, K-line, and C6 research page/summary.
- GET /research/c6: HTTP 200.
- GET /api/c6/research-summary: HTTP 200; effect_status=not_confirmed; exact summary hash returned.
- No /app/data_store path disclosure.

Container boundary: --rm --network=none --read-only --user 10001:10001, 1 GiB memory, 1 CPU, PID cap 128, disposable tmpfs for /tmp and /data/user, no published port, and only the read-only smoke script mounted. No production/user database or market-data provider was accessed.

Passing log: lab_tmp/c6_source_current_image_20261107_run01/packaged-smoke-run02.log (SHA-256 518C495D010FE3A0524EBC9F2888DB0A7640CFA096E304B4A030D200739FDBFA).

The first smoke attempt is preserved at lab_tmp/c6_source_current_image_20261107_run01/packaged-smoke.log (SHA-256 4B7A803C7C4020EA88352EF2EEA15367B9C35A20177B2DEB7DD8DFBC6ECC8529). It stopped before importing the app because the smoke script was launched outside /app without setting PYTHONPATH; the corrected run-02 passed. This was a harness setup error, not a failed application assertion.

## Active service remains unchanged and stale

Read-only inspection after building confirms:

- Active container: lumo-trade (98c170c7855d3ac7585cec5f48a00d999105b63e279129d4aa949b4475a466bd), exposed only on 127.0.0.1:7070.
- It still uses lumo-trade:local, image ID sha256:04aef25ec3130ff1d4a772fdf94bdf97bcda099191358db79d521ed787e0e3fc, built 2026-10-20T03:56:05Z.
- Container start time is 2026-11-06T16:26:28Z; restarting that same container would still use the old image.
- Its only bind mount is E:\lumo-trade\runtime -> /data/user; it has no application-source mount.
- Direct read-only inspection found the current app hash differs and the new daily-forecast/research source files are missing from that active image.

## Scope and remaining gates

This proves a current-source candidate image can be built and its packaged routes respond in an isolated smoke. It does not deploy the candidate to port 7070, does not constitute full browser acceptance, and does not change F3/F4 data acceptance: provider rights, complete PIT/corporate-action evidence, and genuine prospective forecast-effect confirmation remain open. Keep F3 not_accepted and F4 not_confirmed until their evidence gates pass.