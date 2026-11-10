# C6 Kronos local CPU loading and inference smoke — 2026-11-05

## Result and scope

`LOCAL_CPU_MODEL_AND_INFERENCE_SMOKE_OK`. This verifies the current isolated-tree C6 model loader can validate its pinned local artifacts, deserialize the real Kronos-mini model/tokenizer and produce three finite daily closes on a tiny **synthetic OHLC smoke input**. It is an integration/runtime smoke only. It does **not** measure forecast accuracy, validate a market-data source, run Qlib, archive a forecast, or satisfy F3/F4 admission. `effect_status` remains `not_confirmed`.

The run used Windows x64, Python 3.11.5, CPU-only PyTorch 2.10.0+cpu, no CUDA. It ran in a new venv under `c6m/smoke_20261105b/`; Chancellor's `lab_tmp/ui-venv` and the development checkout were not modified. The model loader set local model/tokenizer paths and `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, and the source loader calls `from_pretrained(..., local_files_only=True)`. No service, production DB, external model endpoint, market provider, or archival writer was used.

## Pinned assets and dependency provenance

- Model: `NeoQuasar/Kronos-mini`, revision `f4e68697d9d5aed55cef5c96aabc3376bcad9f81`; verified tree SHA-256 `eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08`; `model.safetensors` SHA-256 `a7d5f37e2e9fbd9891f7d7d4f72574512dd1f704fee14223e0a8cd0fbf54197c`.
- Tokenizer: `NeoQuasar/Kronos-Tokenizer-2k`, revision `26966d0035065a0cae0ebad7af8ece35bc1fb51c`; verified tree SHA-256 `2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419`; `model.safetensors` SHA-256 `b97ec46b3b72160509e289183eaf7bdf5f0dac5bb9b49522f6d46638a99a8717`.
- CPU PyTorch wheel: `torch-2.10.0+cpu-cp311-cp311-win_amd64.whl`, SHA-256 `17a09465bab2aab8f0f273410297133d8d8fb6dd84dccbd252ca4a4f3a111847`, fetched from the official PyTorch CPU wheel index; the wheel and all transitive package versions/hashes are retained in `c6m/smoke_20261105b/`.
- Hashed environment lock: 29 exact package entries, SHA-256 `fdccd83907aa0abbcf10ab568e41fb25ee95ad2d74b5778f2bfad0d8f66fad7d4`.

An initial pip resolution attempted to use the PyTorch wheel index as an extra index for all dependencies; that report exposed an un-hashed Jinja2 candidate from the secondary index. No packages were installed from that resolution. Its files are preserved in `c6m/smoke_20261105/`. The accepted smoke environment was resolved against PyPI only for dependencies and used the separately downloaded, SHA-verified PyTorch wheel through a local `--find-links` directory.

## Executed call path and output

The one-off script imported the current `model` and `webui.services.model_runtime` modules from this isolated tree, constructed the frozen local artifact configuration from `webui/core.py`, then called:

1. `load_c6_pinned_model_payload({"model_key":"kronos-mini","device":"cpu"}, context)` — returned HTTP-style status `200`, `success=true`, verified both artifact trees, and marked `daily_archive_ready=true` in the helper response.
2. `run_kronos_daily_bars(...)` with 64 generated OHLC rows and three business-date targets — returned three finite close values; model load took 0.159 s and inference 0.270 s in this environment.

The script's machine output explicitly says `input_kind=synthetic_smoke_only`, `archive_written=false`, and `effect_status=not_confirmed`. The synthetic target dates are test inputs, not verified exchange sessions.

## Reproduction and evidence hashes

Run from PowerShell (all paths below are under the isolated working root):

```powershell
$root = 'E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working'
$trial = Join-Path $root 'c6m\smoke_20261105b'
$env:PYTHONPATH = $root
& (Join-Path $trial 'venv\Scripts\python.exe') (Join-Path $trial 'run_kronos_local_smoke.py')
```

| Evidence | Relative path | SHA-256 |
|---|---|---|
| Lock | `c6m/smoke_20261105b/requirements.lock` | `fdccd83907aa0abbcf10ab568e41fb25ee95ad2d74b5778f2bfad0d8f66fad7d4` |
| Script | `c6m/smoke_20261105b/run_kronos_local_smoke.py` | `ea27bbf42c432eee3ecb6bf87fc4505a6d6ade89feec06c919b88892642a82a5` |
| Raw output | `c6m/smoke_20261105b/model-smoke.log` | `c8654a1d32776bd5d293b789f4b6ec292be2ec0083e1a6eaa9d4f79bce95b180` |
| Current runtime source | `webui/services/model_runtime.py` | `9def962d75a1dd3b32223d8c894b472b0ea1105b62a0d3e605661c456525b23a` |
| Current model registry source | `webui/core.py` | `fe9dee472993a6306098fdcbe4bf2b5014b58203c205ac3e6b929fa94feb5586` |
| Current Kronos implementation | `model/kronos.py` | `8432106409980edd5053fafa0a6e4fed5a66a53eafc83f0a5f7fe87c43587042` |
| Current Kronos modules | `model/module.py` | `2d0d6e3ca19327b0292ffa81e805b7c6da1c5b1bee9123b5863465492c913edf` |
| CPU wheel | `c6m/smoke_20261105b/wheels/torch-2.10.0+cpu-cp311-cp311-win_amd64.whl` | `17a09465bab2aab8f0f273410297133d8d8fb6dd84dccbd252ca4a4f3a111847` |

This report does not upgrade F2 to end-to-end product acceptance: signed resolver installation, real trusted inputs, actual account/browser flow and archive verification remain separate gates. F3 real-data admission remains `not_accepted`; F4 remains `not_confirmed` with no mature prospective denominator.
