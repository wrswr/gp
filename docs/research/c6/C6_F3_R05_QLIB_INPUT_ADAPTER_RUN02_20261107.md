# C6 F3 R05 Qlib input adapter — run 02

Date: 2026-11-07

## Result

The R05 converter now resolves the repository root from `<repo>/research/<module>.py` using `parents[1]`. A regression test pins the default source and output roots to the repository. The fixed code was merged to the development tree and tested there. The real-data conversion completed once into a new, non-overwriting development `lab_tmp` run directory.

This is data-shape/plumbing evidence only. It does **not** establish BaoStock licensing/redistribution rights, historical point-in-time completeness, provider knowledge time, representative sampling, Qlib model quality, or forecast accuracy. `acceptance_status=not_accepted`, `effect_status=not_confirmed`, and `trading_artifacts_allowed=false` are retained.

## Input and output

Input bundle: `E:\lumo-trade\lab_tmp\c6_public_data_intake_20261104\baostock_crawl\prepared\bao-r05-mixed-denominator-20261107-r01`.

| Input | SHA-256 |
|---|---|
| manifest.json | 21356728c187667fe6346bed23b518cef6c265193ba226686bb46fdadaa341ab |
| bars.jsonl | 33d353f639d24e18dfe4b0396f60ea51862cd5b25f32ae87223b20bb3a22898c |
| coverage.jsonl | c43bed8d6c683674eea282336265852d95bfd69b9d98863c68db3b540be62c99 |
| preparation-receipt.json | 9614fb2d12530400a019f244469c61c31fd0532794af6baec6fe7a404cc45ce9 |

Output: `E:\lumo-trade\lab_tmp\c6_public_data_intake_20261104\baostock_r05_qlib_inputs\r05-run02-workspace-fix-20261107`.

| Output | SHA-256 | Size |
|---|---|---:|
| rows.jsonl | 63c8f6ba7581ac38cdd5ea05a47c293e5b0da2f466cfb52541f439f4640d0e57 | 6,237,319 bytes |
| coverage.jsonl | ac25573fb16749bf5c43d3fe820d6a1f6326fb3ac5e0adb0a10e4231016fc0e5 | 14,352,901 bytes |
| manifest.json | 012a23f72fb94c0714e04d0ad7452eff876d5d184c21fc59578eed294b1ebad7 | 7,581 bytes |
| preparation-receipt.json | 0ef04b7dff6612f44880679085921937260440e004ff19de9e3b5815ac271797 | 1,246 bytes |

The denominator reconciles: 26,100 security-session coverage cells = 25,498 model inputs + 198 embargo rows + 12 unlabeled rows + 26 non-trading observations + 366 not-in-provider-snapshot cells. Model inputs split into train 17,676, validation 3,956, and forecast 3,866. Forecast labels remain null; fit and validation rows have labels.

## Test evidence

Development-targeted command: `python -B -m pytest -p no:cacheprovider --basetemp D:\电子书\服务器\c6_r05_adapter_stage\tmp-pytest-r10 -q tests\test_c6_f3_baostock_r05_qlib_adapter.py` — **5 passed in 0.83s**.

| Artifact | SHA-256 |
|---|---|
| development adapter | 76ed3d69a11faea965c2c192cb7c1884acc7d5cc9dc0d5f86b204e5470232b48 |
| development tests | 9bb80142179c7919d20c11f3f4a55fe0bb9c558975e96e17be750d3e0c008220 |
| pytest log | 841dee71668af61870eb061e98714ac6f5338c9c95ddca200411eb1d04e22155 |
| converter log | 88ff48f015a25339606e083617630f78107ac1e2551864cb1926e5d296ef9098 |

## Retained failures and correction

- An initial development CLI attempt failed closed with `R05AdapterError:PATH_COMPONENT_MISSING`; log SHA-256 `03839b28f721fef748f162fa46dc8a41e328befb1206b442eceb4447718f1b11`. Root cause: the development copy used `Path(__file__).resolve().parents[2]`, which resolves to `E:\` for this module location. It was changed to a repository-root helper using `parents[1]`; a regression test now checks the default paths.
- One pytest collection attempt was launched with the staging test directory as the working directory, so `research` was not importable and collection stopped with `ModuleNotFoundError`. Running from the staging project root passed 5/5; the merged development-tree run independently passed 5/5. This is a test invocation/setup failure, not a product-test pass.

## Remaining F3 work

The Qlib Docker runner still needs a versioned 261-session R05 profile, pinned image/dependency evidence, complete per-output verification, and a fresh one-use approval bound to the runner, entrypoint, source lock, source bundle, converted outputs, image ID, and unique run ID. Then an independent reviewer must inspect the frozen source and the complete original test denominator before any approved isolated container execution. Until those steps pass, F3 remains `not_accepted`; F4 forecast-effect status remains `not_confirmed`.

