# C6 forecast archive input-lineage closeout — run-35 (2026-11-07)

## Outcome

The formal daily-forecast write path now persists the normalized model input rows inside the immutable forecast snapshot, binds their SHA-256 into the input reference/forecast identity, and verifies the embedded input hash when the archive is read. B0/B1 baseline forecasts now carry the SHA-256 of the daily forecast implementation file rather than only a model-name string. Formal application writes require the embedded input snapshot; legacy/incomplete research fixtures remain loadable so the evaluator can keep missing-evidence rows in its denominator and reject them for scoring.

This closes a local archive-lineage code gap. It does **not** confirm forecast effect and does not admit the exploratory BaoStock R02 market bundle to the trusted resolver. Overall C6 remains `not_accepted`; forecast effect remains `not_confirmed`.

## Targeted regression evidence

Run directory: `lab_tmp/c6_f4_immutable_input_closeout_r03_20261107-004120/`.

Six test files completed with exit code 0: **121 passed, 10 subtests passed, 0 failed, 0 skipped**.

| Test file | Result |
|---|---:|
| `tests/test_daily_forecast_service.py` | 34 passed |
| `tests/test_daily_forecast_repo.py` | 38 passed |
| `tests/test_daily_forecast_application_service.py` | 7 passed |
| `tests/test_c6_kronos_daily_adapter.py` | 5 passed |
| `tests/test_c6_p3_forecast_adapter.py` | 21 passed |
| `tests/test_c6_f5_archive_evaluator.py` | 16 passed, 10 subtests |

Raw per-file logs and `test-results.json` are preserved in the run directory. `test-results.json` SHA-256: `EAA39D9820783B2FA3A239295CE2FAF8080E869B5EB3ECEBE80981A3328DDAD7`.

The captured before/after source-hash manifests match for the five listed paths (forecast service, repository, application service, repository test, application-service test). Current SHA-256 values for the three source files are:

- `analysis/daily_forecast_service.py`: `56994787EC45B7BCA5AC5E0F9081F715062E3F6DC3D09879D0749781EF3D89BC`
- `data_store/daily_forecast_repo.py`: `CE8EFDB82EFA6A463F106277F0C3739AAEBC07FFDAE422864ABACA7EF116A428`
- `webui/services/daily_forecast_application_service.py`: `6AEC3F29FFC745B18B37D6042FC63DEECE60CE652625382CCFBFEA3BABD83ED8`

The first setup attempt (`.venv-webui` had no pytest) and the initial incompatible enforcement regression (run-02) are preserved in their original directories and are superseded by run-03; they have not been deleted or relabeled as passing.

## Scope and remaining gates

- No market-data download, crawler, Docker image, production service, or production database was used in this run.
- This regression verifies snapshot persistence/integrity, adapter contracts, and evaluator behavior on deterministic fixtures. It does not establish source rights, PIT membership/knowledge time, corporate-action completeness, or genuine forecast skill.
- F3 still requires admissible source-use basis, supported PIT/knowledge-time provenance, price/adjustment/action semantics, and resolution of the R02 coverage exceptions before source admission.
- F4 still requires admitted input lineage plus contemporaneous Lumo forecast snapshots and the registered 252-session maturation period. Retrospective Qlib outputs are not a substitute.
- F5 still requires a fresh development runtime and authenticated real-user workflow against an admitted evidence source; isolated synthetic/browser checks are narrower evidence.

No quantitative trading, portfolio, order, or execution capability was added.
