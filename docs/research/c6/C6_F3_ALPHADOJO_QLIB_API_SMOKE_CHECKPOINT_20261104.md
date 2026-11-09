# C6 F3 AlphaDojo Qlib API Smoke Checkpoint — 2026-11-04

## Scope and status

This checkpoint covers an isolated, forecast-only Qlib `LGBModel` dataset-API smoke run using a deterministic 32-symbol subset of the user-supplied AlphaDojo Parquet. It is **not** native Qlib `DatasetH`/provider acceptance, source-rights acceptance, historical point-in-time validation, a forecast-effect evaluation, or a trading/portfolio feature.

- F3 data/source acceptance: `not_accepted`.
- F4 forecast effect: `not_confirmed`.
- Trading artifacts: prohibited.
- Docker execution on this bundle: not started; one-use signed approval is pending.

## Input bundle

- Source: `lab_tmp/c6_public_data_intake_20261104/external/huggingface_alphadojo_kline/data.parquet`
- Source SHA-256: `56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e`
- Source size: 333,092,018 bytes; source denominator: 9,412,442 rows.
- Prepared bundle: `lab_tmp/c6_public_data_intake_20261104/prepared/alphadojo-qlib-plumbing-seed-20261104-v2`
- Selection: 32 symbols, deterministically ranked from 7,291 `.SS`/`.SZ` symbol strings. Suffix is not proof that all instruments are stocks.
- Emitted rows: train 7,673; validation 2,722; label-free forecast 2,839; total 13,234.
- `bars.jsonl` SHA-256: `da71702ea6f60c160f80b80d5af1e554d9052586cc0c302c84df8a01081b81d5`
- `manifest.json` SHA-256: `f49942389ad2991c68a0c5b4d0db3d7ea1a61207ab696e56c82be93f3c76c876`
- `selection.json` SHA-256: `7c607fbdf98518ee7b287544eb12daa794e572fe69ef8833645440ce32db4670`
- `preparation-receipt.json` SHA-256: `8ffb675a70acfd61ec3ae7928b306ce2b0cf4732db7440e68f5d9e56aacfeb34`
- Data lineage remains `source_license_status=not_confirmed`, `pit_eligibility=not_proven`, `action_coverage=not_proven`; prices are raw, unadjusted closes.

The bundle loader caught and prevented one defect before approval: manifest date fields initially recorded nominal split cut points instead of the first/last dates actually emitted. The builder now records observed emitted-row boundaries. The corrected v2 manifest passes the same strict chronology check; v1 is retained unchanged.

## Implementation and local verification

Added:

- `research/c6_f3_alphadojo_dataset.py` — batched Parquet scan, bounded SQLite spool, deterministic selection, hash-bound label-free forecast split.
- `research/c6_f3_alphadojo_container_entrypoint.py` — bounded exact-schema/hash/denominator validation and Qlib 0.9.7 `LGBModel` API smoke; explicitly reports `lgbmodel_dataset_api_smoke_without_native_provider`.
- `research/c6_f3_alphadojo_runner.py` — Linux/WSL non-root host runner; one-time Ed25519 approval, trusted signer pin, source/input/image/command hashes, one-use external claim, offline read-only Docker policy, bounded output capture and exact forecast-key/result validation.
- `research/Dockerfile.c6-f3-alphadojo` — derives from the locally pinned Qlib base and creates a non-root image.
- Three focused test modules under `tests/test_c6_f3_alphadojo_*.py`.

Focused local test command:

```text
E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest -q tests/test_c6_f3_alphadojo_dataset.py tests/test_c6_f3_alphadojo_entrypoint.py tests/test_c6_f3_alphadojo_runner.py
```

Result: **11 passed**. Python compilation passed on Windows and WSL. WSL host preflight passed and matched all four input hashes plus 2,839 expected forecast keys.

The Linux image was built with `docker build --no-cache --pull=false --network=none`. Final image: `sha256:6d92ddeabd3c46d1d6fa4e7c549a70bfdd1aedb866d8c165e8304fb8c374cab1`, Linux/amd64, configured user `65532:65532`. The Qlib 0.9.7 `LGBModel.fit`/`predict` API was inspected from this image without mounting the AlphaDojo bundle. It uses a custom duck-typed DataFrame dataset adapter; no native Qlib provider data is used.

## Independent review

Read-only review by `f3_native_provider_independent_review` found no remaining blocker to a **one-use offline model-API smoke run** after the review findings were fixed:

1. The shared Linux Docker approval/security runner is included in signed `SOURCE_PATHS`.
2. The Qlib scratch provider directory is created, avoiding a misleading missing-path message.
3. The output receipt explicitly limits the claim to a model dataset-API smoke without native provider data.
4. The host rejects extra top-level receipt fields; the focused test covers this.

The review explicitly does not certify native `DatasetH` integration, AlphaDojo source rights, PIT membership, corporate-action coverage, or forecast effectiveness. It did not run Docker with the AlphaDojo bundle.

## Approval checkpoint

- Run ID: `c6-alphadojo-20261104-r02`
- Approval request: `lab_tmp/c6_public_data_intake_20261104/f3-alphadojo-runner/approval-requests/c6-alphadojo-20261104-r02/approval.payload`
- Payload SHA-256: `a2ae813a6f0f27e1770c2c55bec74221af647e6484075dbdabd4f717eddec1c4`
- Approval binds the source files, prepared bundle, exact immutable image ID, Linux user, run limits, claim location, and Docker command policy.
- Signature file was absent at checkpoint time; approval expires 30 minutes after issue. Do not reuse this request/signature after expiry or any bound file/image changes.

The approved command will run only with `--network=none`, a read-only input mount, read-only container root, non-root UID 65532, dropped capabilities, no published ports, 2 CPU / 2 GiB RAM / 64 MiB tmpfs / 900-second timeout / bounded logs. It emits predictions for plumbing inspection only. The host must verify exactly 2,839 forecast keys and persist `effect_status=not_confirmed` and `acceptance_status=not_accepted`.

## Remaining gates

1. Receive and verify the user's one-use signature before running this exact bundle.
2. Preserve the run receipt and logs, including failures.
3. F3 still requires source-use rights, PIT universe/instrument identity, and corporate-action evidence.
4. F4 still requires contemporaneous Lumo forecast snapshots and mature, time-aligned outcomes; this bundle cannot establish predictive accuracy.
