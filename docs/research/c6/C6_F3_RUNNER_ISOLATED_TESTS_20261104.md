# C6 F3 runner regression — 2026-11-04

## Scope

Ran the four focused F3 test modules against the current BaoStock/Qlib runner, generic Linux Docker policy runner, and public-market sample parser. These tests exercise preflight, pinned input/denominator checks, approval request binding, result verification, and container-argument isolation using local fixtures/mocks. They did **not** invoke Docker, contact BaoStock, read production data, or upgrade the exploratory bundle's evidence status.

## Command and result

```powershell
E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest `
  E:\lumo-trade\tests\test_c6_f3_baostock_runner.py `
  E:\lumo-trade\tests\test_c6_f3_real_market_runner.py `
  E:\lumo-trade\tests\test_c6_f3_linux_docker_runner.py `
  E:\lumo-trade\tests\test_c6_f3_public_market_sample.py -q
```

Result: **38 passed, 3 subtests passed in 4.47s**; exit code 0. Full captured output: `lab_tmp/c6_f3_runner_unit_20261104/pytest.log` (SHA-256 `64DE0916D9E120FA4871B6B128D9423FFBCC68D6DC60775D6E797EC6EBC0AB25`).

## Source/test hashes

| File | SHA-256 |
|---|---|
| `research/c6_f3_baostock_linux_runner.py` | `C17D5E198F2C73D9CB07378E5B8FC65D18C2077DB55EFA02AD866AAE46461E07` |
| `research/c6_f3_baostock_container_entrypoint.py` | `A22989D749269EC3B9518CD2253519AF3B868D37044E1024D57E75EA10D58CF3` |
| `research/c6_f3_linux_docker_runner.py` | `7AE1E460F11D509987511F1FAB8D9AFF934C12802E394743BF72AEB128BF1C15` |
| `research/c6_f3_real_market_runner.py` | `DE48C804D26032ACFA32FB8B3108C77461A56AA89E654790E077BC3EE0D5F268` |
| `tests/test_c6_f3_baostock_runner.py` | `D965C4EA1CE23DBE331EDEA047F949D910A79633F6F90FC21EFB0A90AEDF6068` |
| `tests/test_c6_f3_real_market_runner.py` | `376138C022598BA2DB4237AA4318ABCC9824F32AD43D74290F9F073DA022101A` |
| `tests/test_c6_f3_linux_docker_runner.py` | `6F60DA1CC9C5680FAB7CE12B58EA597F02CFC0000ABC172056D2BE19ABC921C8` |
| `tests/test_c6_f3_public_market_sample.py` | `16E3A1812641699792D7A03DCD7B08589924ADCC0D463B3F1CD9E4619FBAC038` |

## Acceptance boundary

This proves only the local engineering/test contracts for the runner. The exploratory BaoStock bundle still lacks independently verified data-use rights, complete historical point-in-time membership/publication times, and complete corporate-action evidence. F3 remains `not_accepted`; F4 real-world forecast effect remains `not_confirmed`.
