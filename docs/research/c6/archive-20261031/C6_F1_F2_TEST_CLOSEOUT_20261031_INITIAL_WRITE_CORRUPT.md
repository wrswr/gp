# C6 F1/F2 focused test closeout — 2026-10-31

Status: F1/F2 focused synthetic contract tests pass on the current development source hashes. This is not full-project, Qlib, real-data, model-quality, or forecast-effect acceptance.

## Environment and scope

- Target source root: E:\lumo-trade
- Existing interpreter: .venv-intraday\Scripts\python.exe (no dependency installation)
- Bytecode disabled for the run; pytest cache plugin disabled.
- F1 run label: 1-closeout-20261031-01; isolated basetemp: lab_tmp/c6_development_test_runs/f1-closeout-20261031-01 under the approved isolated working root.
- F1 command: python -m pytest -p no:cacheprovider --basetemp=<isolated-basetemp> E:\lumo-trade\tests\test_c6_trend_factor_candidate.py -q
- F1 result: **5 passed, 0 failed, 0 skipped; exit 0**.
- F2 command: python -m unittest discover -s E:\lumo-trade\tests -p test_c6_prospective_forecast_contract.py -v
- F2 result: **24 tests, 0 failures; exit 0**.
- The complete test-case counts are 5 F1 cases and 24 F2 cases. The raw runner output is retained in the Codex execution record for this closeout. No real provider, Qlib runner, production database, or service was used.

## Current source hashes

| File | SHA-256 |
|---|---|
| esearch/c6_trend_factor_candidate.py | d6f84657cb3d20291f9601f3d3a378aa10ad2a1469b9a918c6b19bc461ff385e |
| scripts/research_portfolio_c6.py | 9ec21d7ec5a1cbb9244d68e62316a2029a35b8217917ddd0654a3e0de333d754 |
| 	ests/test_c6_trend_factor_candidate.py | 2bfeb69b0f11f8027f5407900bc5c8bf2a831b1aa6b55f449d24a4b76f25135b |
| esearch/c6_prospective_forecast_contract.py | 706433b005f21a552fc3d9e214a0cd1d281c67219055f6840e871e7c7af0a17c |
| 	ests/test_c6_prospective_forecast_contract.py | ed3816231cb17ede0cfe989c557eaa1d7708dfc5b3111ef9d9eec99571abe5f0 |
| F3 matrix draft (separate, not executed) | a4fabb768563df27fa34f39036c5c4798c45bc4058eeb7837a7bf12e54ad9181 |

## Historical failure retention

The earlier F1 setup attempt remains part of the history: **3 passed, 2 setup errors** because the isolated basetemp parent did not exist. This closeout used a distinct fresh run directory and does not erase or relabel that failure.

## Acceptance boundary

- F1 proves only deterministic local candidate/CLI behavior on synthetic inputs; its rank is not an individual-stock forecast or probability.
- F2 proves only internal consistency of a submitted prospective data contract; it does not prove PIT-universe completeness, source authenticity, real labels, or forecast effectiveness.
- F3 matrix is still DRAFT / NOT FROZEN / NOT EXECUTED, design denominator 49, execution **0/49**. It is not a test run or authorization.
- F3 Qlib/Docker execution remains blocked pending the real licensed data bundle, runner implementation/review, frozen manifest/anchor, and exact single-use approval.
- F4 accuracy/effectiveness remains 
ot_confirmed; no representative 100-stock evaluation can be computed from the 22-code historical prediction cohort.
- F5 product API/UI integration remains unimplemented pending product semantic decisions and a valid forecast artifact.

No package was installed. No network/data collection, live service, production database, trading/portfolio action, or Qlib execution occurred.

