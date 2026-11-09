# Kronos-mini CPU Docker smoke — 2026-11-03

## Result

`SMOKE_PASS`: the repository's `model/kronos.py` and `model/module.py` loaded an official, commit-pinned Kronos-mini model and tokenizer, then performed three-step daily OHLCV inference on 64 synthetic business-day rows. This proves local model load/inference compatibility in the isolated Linux CPU image only. It does **not** establish forecast accuracy, market-data validity, or F4 acceptance; `effect_confirmation=NOT_CONFIRMED`.

## Isolation and resource bounds

- Base: `python:3.10.22-slim-bookworm@sha256:5be5aaecb962a41567bc8041f1e9e3432cb085b037fe057f9a562630b2e4b370`.
- Runtime image: `lumo-kronos-mini-smoke:20261103`, image ID `sha256:604ece6b282f244f070a34ce3dcd6f490517690a126d836423a30401515861e0`; local image size about 1.98 GB.
- Dependency lock SHA-256: `0D357DB583C2C4DF3C645167654E621AF42E12A14FEC796ED1CEA19DD90389DB`; 26 wheels, 238,762,487 bytes. PyTorch CPU wheel is pinned by hash. Image build used `--network=none`, `pip --no-index --require-hashes`, then `pip check` (`No broken requirements found`).
- Inference container: `--network=none --memory=4g --cpus=2 --pids-limit=128 --read-only`, only `/tmp` tmpfs writable, model/source mounts read-only, UID 65532 non-root.
- No Lumo service, production database, real quote source, or trading function was started or accessed.

## Model artifacts and source hashes

| Artifact | Pinned revision / SHA-256 |
|---|---|
| `NeoQuasar/Kronos-mini` | `f4e68697d9d5aed55cef5c96aabc3376bcad9f81` |
| Model safetensors | `A7D5F37E2E9FBD9891F7D7D4F72574512DD1F704FEE14223E0A8CD0FBF54197C` |
| Model artifact-tree SHA-256 (excluding downloader `.cache`) | `eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08` |
| `NeoQuasar/Kronos-Tokenizer-2k` | `26966d0035065a0cae0ebad7af8ece35bc1fb51c` |
| Tokenizer safetensors | `B97EC46B3B72160509E289183EAF7BDF5F0DAC5BB9B49522F6D46638A99A8717` |
| Tokenizer artifact-tree SHA-256 (excluding downloader `.cache`) | `2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419` |
| `model/kronos.py` | `8432106409980EDD5053FAFA0A6E4FED5A66A53EAFC83F0A5F7FE87C43587042` |
| `model/module.py` | `2D0D6E3CA19327B0292FFA81E805B7C6DA1C5B1BEE9123B5863465492C913EDF` |

## Smoke output

The model returned three finite positive rows. Forecast close values were `[12.064591407775879, 11.89357089996338, 11.907591819763184]` for the synthetic fixture. These values are a runtime sanity check, not an accuracy score.

## Retained failed attempt

Attempt 1 loaded both local model artifacts, then failed when PyTorch/einops imported `torch._dynamo` and Python `getpass` could not resolve non-root UID 65532 in `/etc/passwd`. The isolated image was minimally corrected with a named non-root passwd entry and a writable `/tmp` cache path; no model source or acceptance threshold was changed. Failure record: `lab_tmp/c6_kronos_mini_runtime_20261103/runs/attempt-01-environment-failure.json`.

## Reproduction artifacts

- Build definition and smoke runner: `lab_tmp/c6_kronos_mini_runtime_20261103/image/`.
- Hash-locked wheelhouse: `lab_tmp/c6_kronos_mini_runtime_20261103/requirements-model.lock`, `wheels/`.
- Pinned model files: `lab_tmp/c6_kronos_mini_runtime_20261103/models/`.
- Successful raw output: `lab_tmp/c6_kronos_mini_runtime_20261103/runs/attempt-02-smoke.log`.

## Remaining boundary

## Product loader and daily adapter integration — 2026-11-03

The development model loader now accepts caller-provisioned `kronos-mini` and tokenizer directories only when their content-tree SHA-256 matches the pinned payload. Environment variables are `LUMO_KRONOS_MINI_MODEL_DIR` and `LUMO_KRONOS_MINI_TOKENIZER_DIR`; if neither is set, the existing ModelScope behavior remains; if only one is set, loading fails closed. The tree hash excludes downloader `.cache` metadata and sorts normalized relative POSIX paths, so Windows and Linux produce the same digest.

An offline Linux Docker integration run invoked the actual `load_model_payload` and `run_kronos_daily_bars` functions with the pinned model/tokenizer, read-only model/source mounts, non-root UID 65532, network disabled, 4 GiB memory cap and 2 CPU cap. It returned `http_status=200`, `daily_archive_ready=true`, loaded the predictor, and generated three finite daily close rows from 64 synthetic OHLCV rows. Raw output: `lab_tmp/c6_kronos_mini_runtime_20261103/runs/attempt-03-app-loader-integration.log`, SHA-256 `B92CCCD6698BBE33AD09E6CD3EEF7D57A9A0DA050F284294E5EEE192E5870B11`.

Loader regression `tests/test_model_runtime.py`: **12 passed**. It covers pinned local load, hash mismatch rejection, content fingerprints, and the existing runtime contracts. During test setup, two initial rounds had fixture/assertion mistakes (10 passed/2 failed, then 11 passed/1 failed); both were corrected and the final round passed. `py_compile` passed for the modified runtime, model profile and tests.

This exercised the product loader and service adapter, but not the HTTP route, browser UI, or trusted daily evidence resolver. Windows still fails closed for formal `/api/daily-forecast/run` until the Linux-only signed evidence resolver is provisioned. True F4 accuracy still requires contemporaneous Lumo snapshots, point-in-time universe, trustworthy price/calendar/corporate-action evidence, mature labels, and a preregistered confirmation period. Do not label the model accurate or F4 accepted from these runtime checks.
