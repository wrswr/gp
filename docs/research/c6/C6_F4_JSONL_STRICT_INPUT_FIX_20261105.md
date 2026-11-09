# C6 F4 streamed input strictness fix — 2026-11-05

## Finding

The prospective dataset contract validator streams JSONL rows, but Python's default `json.loads` accepts duplicate object keys and keeps only the last value. It also accepts non-standard `NaN`/`Infinity` constants. That could make a serialized row ambiguous before the validator checked its field set and canonical row hash.

## Change

`research/c6_prospective_forecast_contract.py` now rejects duplicate keys and non-finite JSON constants while decoding streamed rows, with stable error codes and the offending line/key. The manifest parser was already duplicate-key strict. Two regression cases were added; no existing cases were removed or loosened.

## Verification

Focused contract suite: **33 passed, 0 failed**, exit 0.

- Run log: `lab_tmp/c6_f4_jsonl_strictness_20261105/run-01/pytest.log`
- Log SHA-256: `49CFDB2FD5C0636E6ECE2EEE4581DFA2FCDEDB0DDFF5009B79875DE38FA4B8DF`
- Validator SHA-256: `2A692FD4F43626BE3CA65D69BD9E828E054F5CEF0577BECFBEDFE855A4F0BB67`
- Test SHA-256: `C8D24B74400279D1D891593C44FF60BBFEF565A5A1DF788A0518C48AB2FB1682`

This is a validator-integrity fix only. It does not supply point-in-time market evidence, contemporaneous Lumo forecasts, matured labels, or establish forecast effectiveness; F4 remains `not_confirmed` and overall C6 remains `not_accepted`.
