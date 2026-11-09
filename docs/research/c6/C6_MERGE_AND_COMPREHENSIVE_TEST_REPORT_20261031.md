# C6 merge and focused comprehensive test report — 2026-10-31

## Merge result

F1/F2 were already present in `E:\lumo-trade` before this closeout. SHA-256 comparison with the isolated workspace found exact matches for all five implementation/test files below; therefore no duplicate copy or overwrite was needed:

| File | SHA-256 |
|---|---|
| `research/c6_trend_factor_candidate.py` | `D6F84657CB3D20291F9601F3D3A378AA10AD2A1469B9A918C6B19BC461FF385E` |
| `scripts/research_portfolio_c6.py` | `9EC21D7EC5A1CBB9244D68E62316A2029A35B8217917DDD0654A3E0DE333D754` |
| `tests/test_c6_trend_factor_candidate.py` | `2BFEB69B0F11F8027F5407900BC5C8BF2A831B1AA6B55F449D24A4B76F25135B` |
| `research/c6_prospective_forecast_contract.py` | `706433B005F21A552FC3D9E214A0CD1D281C67219055F6840E871E7C7AF0A17C` |
| `tests/test_c6_prospective_forecast_contract.py` | `ED3816231CB17EDE0CFE989C557EAA1D7708DFC5B3111EF9D9EEC99571ABE5F0` |

The development tree has no `.git` metadata, so this is a hash-verified working-tree merge check, not a Git merge commit. The existing F1/F2 migration note remains at `docs/research/c6/C6_PROJECT_MIGRATION_STATUS_20261031.md`.

This closeout changed only `tests/review_home_regression.cjs` to match the current forecast page helper contracts and cover request-local stock context and source-count states. Its development SHA-256 is `A5CF7D4547F5A79BF6CF917ADA470281DE5E716EBC5F25C347C8BEA237F688E7`. The isolated copy intentionally differs because these are maintenance updates to the development test fixture. The page source was not edited in this closeout; current `webui/templates/stock_analysis_home.html` SHA-256 is `A39B0489E44F8B27C02F0021382E8C4258CEECB82AAA53D393EC103D6A60400F`.

## Focused verification

| Area | Denominator | Result |
|---|---:|---|
| F1 candidate builder / CLI pytest | 5 | 5 passed, 0 failed, 0 skipped (short temp path) |
| F2 prospective forecast contract unittest | 24 | 24 passed |
| Forecast-page Node regression script | 1 script | Passed; includes explicit stock context and source-count cases |
| Intraday probability rendering Node script | 1 script | Passed |
| Inline page JavaScript syntax check | 1 extracted script | Passed (`node --check`) |

The first F1 run used an excessively deep Windows temporary path (calculated target path length 263) and produced 4 passed / 1 failed while writing `factor_records.json`. Re-running with a short isolated temp directory passed 5/5; no product code change was made for this path-only failure.

Forecast-page regression testing also exposed stale fixture/assertion assumptions (six-day chart expectation, current label wording, date-input stub behavior, missing extracted helper, and previous admission copy). The test fixture was aligned to the current page behavior; final run passed. Initial and intermediate failure logs are retained alongside the final logs in:

`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working\lab_tmp\c6_comprehensive_test_runs\c6-merge-audit-20261031-01`

Key logs: `f1-pytest.log`, `f1-pytest-shortpath.log`, `f2-unittest.log`, `review-home-regression.log`, `review-home-regression-corrected.log`, `review-home-regression-final.log`, and `intraday-probability-render.log`. The inline script extracted for syntax validation is `inline-script-0.js`.

## Acceptance boundary / remaining work

This is focused verification, not full-system C6 acceptance. No browser-driven run, application service, database, live or licensed data, external provider/model, Qlib training, production service, or collection process was used. F3 real-data/QLib runner, F4 point-in-time forecast-effect evaluation, and F5 product API/UI integration remain unimplemented or unverified. Historical point-in-time universe, prediction snapshots, prices/calendar/corporate actions, matured labels, and their availability timestamps are still required for valid accuracy measurement. The existing 22-code cohort is not a random 100-stock sample and must not be presented as one. The product remains forecast-only; no quant trading or portfolio execution was added.

C6 remains **not fully accepted**. F1/F2 focused checks pass; F3/F4/F5 and real forecast-quality evidence remain open.

## Incremental documentation import

Fourteen byte-for-byte C6 planning, contract, data-readiness, test-evidence, and decision-draft documents have now been imported under `docs/research/c6/isolated-reference-20261031/`. The import index records each SHA-256 and marks the materials as reference-only; draft, stale hash-binding, missing-data, and non-acceptance limits are preserved. The F3 plan and F5 decision draft remain unapproved. No source code was copied in this step because F1/F2 source and tests were already present and hash-identical. See the import index at `docs/research/c6/isolated-reference-20261031/README.md`.



Three older snapshots are now preserved under `docs/research/c6/archive-20261031/` with verified byte hashes and superseded labels; they are excluded from current acceptance evidence.


## Additional isolated-document merge — 2026-10-31

The following current-target artifacts are now present in the development documentation tree. Hashes are for the final development copies:

| Artifact | SHA-256 | Result / boundary |
|---|---|---|
| `C6_F1_DATA_READINESS_MATRIX_20261031.json` | `BF0044D9893D4A81DB5BF5EF2BEE7C1F8C32F117C03816183EB42A5D8B20140A` | Updated `next_gate` to missing F3 PIT/data intake; readiness still not ready, no DB/provider/QLib/effect claim. |
| `C6_F2_PRODUCT_CONTRACT_CROSSWALK_20261031_CURRENT.md` | `C887E31BC4398F49642F33DD18F87E6EFFBB017A8005884D8AEF4F000C24391E` | Current source-hash static crosswalk; documents missing API/UI wiring and incompatibilities. |
| `C6_F2_INDEPENDENT_REVIEW_20261031_CURRENT.md` | `1B9441D2B5528972FCEA184767F1D802A0E6B01C4C6DCE7FB049EA736E2707B4` | Independent static review: target definition aligns, but return-space F2 cannot feed the legacy close-price interval calibrator; requires a reviewed adapter/design choice. |

The three superseded isolated snapshots (old F1 matrix, prior-hash Chancellor review, and stale-hash F2 crosswalk) were copied byte-for-byte to `archive-20261031/`; the archive README records their source hashes. The isolated-reference index now distinguishes current artifacts from historical snapshots. No code changed, and no tests or runtime checks were run in this documentation merge step. C6 acceptance remains open for F3/F4/F5 and real-data evidence.
