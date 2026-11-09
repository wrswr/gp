# C6 F3 R05 Qlib input adapter — run 01

Date: 2026-11-07

## Scope

Added a versioned R05-only converter for the prepared BaoStock exploratory bundle. It streams the source bars, holds only the 100 × 261 coverage index and one security's rows in memory, validates source hashes/receipt links and full denominators, writes a full coverage ledger, and creates time-separated forecast-only Qlib rows. This does not call BaoStock, access production, or produce trading artifacts.

## Bound source bundle

Source: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/bao-r05-mixed-denominator-20261107-r01`.

| File | SHA-256 |
|---|---|
| `manifest.json` | `21356728c187667fe6346bed23b518cef6c265193ba226686bb46fdadaa341ab` |
| `bars.jsonl` | `33d353f639d24e18dfe4b0396f60ea51862cd5b25f32ae87223b20bb3a22898c` |
| `coverage.jsonl` | `c43bed8d6c683674eea282336265852d95bfd69b9d98863c68db3b540be62c99` |
| `preparation-receipt.json` | `9614fb2d12530400a019f244469c61c31fd0532794af6baec6fe7a404cc45ce9` |

Source denominator: 100 selected securities × 261 provider-calendar dates = 26,100 coverage rows; 25,734 observed bar artifacts; 366 dates marked `not_in_provider_snapshot`; zero missing member bars. The source has 26 observed non-trading/suspended rows, which are retained in coverage but excluded from model features/labels.

## R05 conversion evidence

Conversion output is in the isolated staging directory `c6_r05_adapter_stage/real-output-root/r05-conversion-r05`.

| File | SHA-256 |
|---|---|
| `rows.jsonl` | `63c8f6ba7581ac38cdd5ea05a47c293e5b0da2f466cfb52541f439f4640d0e57` |
| `coverage.jsonl` | `ac25573fb16749bf5c43d3fe820d6a1f6326fb3ac5e0adb0a10e4231016fc0e5` |
| `manifest.json` | `012a23f72fb94c0714e04d0ad7452eff876d5d184c21fc59578eed294b1ebad7` |
| `preparation-receipt.json` | `0ef04b7dff6612f44880679085921937260440e004ff19de9e3b5815ac271797` |

The 26,100 output coverage rows reconcile as 25,498 model inputs, 198 temporal-embargo observations, 12 fit rows without a next-session tradable label, 26 non-trading observations, and 366 dates outside the provider snapshot. Model-input split: train 17,676; validation 3,956; forecast 3,866. Forecast labels are null; all fit rows have labels. The return target is next-session raw/unadjusted close return. Two complete session indices are embargoed between segments.

## Tests and source hashes

Staging tests: `pytest -q tests/test_c6_f3_baostock_r05_qlib_adapter.py` — **4 passed**. The suite covers full denominator handling, not-in-snapshot rows, non-trading rows, missing-label exclusion, changed source hashes, and fail-closed acceptance status.

| Staged file | SHA-256 |
|---|---|
| `research/c6_f3_baostock_r05_qlib_adapter.py` | `847b6a55b5f49b2ab058bafee158f5d4c51a8e30ee2f360b52aa1c37a47bc2a4` |
| `tests/test_c6_f3_baostock_r05_qlib_adapter.py` | `19cdbcd3a61dcd1ad2cd49cd6de049836d8678111535faab6ff3652d914991a4` |
| JUnit | `50443553473c9489db0db1503fe4334a0381a93a5839a0005f5b43b53916d01c` |
| Pytest log | `260cc0cf6a7de5c32be04cf5f1bec0af6dbdd9052eb586bab129abddf435f41a` |

## Acceptance boundary / next work

This verifies R05 source-to-Qlib-row conversion only. The Qlib Docker runner still accepts the earlier 17-session profile and does **not** yet validate/execute this R05 261-session profile. A versioned R05 Linux Docker/Qlib runner and a fresh one-use approval bound to the new adapter, input output hashes, entrypoint, image, and run ID are still required. R05 remains exploratory: rights are not independently confirmed, historical PIT completeness and provider knowledge time are unproven, and the sample is not representative. Therefore F3 remains `not_accepted`, F4 remains `not_confirmed`, and no forecast-effect conclusion is made.

No independent reviewer was available in this step; the code received author self-review and targeted tests. Independent review is still required before a production resolver or effect claim can consume this package.

