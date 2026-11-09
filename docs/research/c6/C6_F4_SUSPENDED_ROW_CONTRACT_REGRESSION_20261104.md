# F4 suspended-row contract regression — 2026-11-04

## Purpose

The BaoStock delisting-boundary cross-audit found a security can remain in the dated universe with `tradeStatus=0`. Membership therefore cannot imply tradability. This regression checks the F4 prospective-row contract for that case.

## Verification

Command:

```powershell
E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest E:\lumo-trade\tests\test_c6_prospective_forecast_contract.py -q
```

Result: **31 passed in 0.55s** (process exit code 0).

The new suspended-state regression verifies that:

1. `state=suspended` is retained in the full requested denominator when exchange-status reference and SHA-256 evidence are present.
2. Removing the exchange-status hash is rejected as `row_state_evidence_missing`.
3. Supplying a target value for the suspended row is rejected as `noneligible_target_must_be_withheld`.

This is a synthetic contract regression. It does not admit the exploratory BaoStock data, establish provider data rights or historical knowledge times, or confirm forecast accuracy.

## Source hashes

| File | SHA-256 |
|---|---|
| `research/c6_prospective_forecast_contract.py` | `5298946A2CC2BA6FC4B03552E4DDC5943A249B637E4393A75C37729991B4698E` |
| `tests/test_c6_prospective_forecast_contract.py` | `62836224A421D87AD19929084F41C390B9D99CB27F81D9C146537A5F4A6D0783` |

F3 remains `not_accepted`; F4 real-world effect remains `not_confirmed`.
