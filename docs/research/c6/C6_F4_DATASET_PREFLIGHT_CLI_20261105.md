# C6 F4 prospective dataset preflight CLI — 2026-11-05

## What changed

Added `scripts/research_c6_prospective_dataset_preflight.py` as an operational
read-only entry point for the frozen prospective dataset contract. Given a
manifest JSON, sorted requested-slot JSONL, and a new receipt path, it:

- strictly parses and validates the manifest;
- streams JSONL rows through the contract validator (bounded per-line input,
  no full row materialization);
- hashes the source files before/after validation and refuses changed files,
  symlinks, reparse points, and non-regular inputs;
- writes a fresh receipt exclusively and refuses to overwrite prior evidence;
- always reports `acceptance_status=not_accepted` and
  `effect_status=not_confirmed`.

The earlier code audit also hardened the streamed JSON decoder to reject
duplicate object keys and non-standard `NaN`/`Infinity` values. A successful
preflight proves only that a package matches the local contract. It does not
attest provider rights or PIT completeness, run Qlib, authenticate forecasts,
or establish prediction accuracy.

## Verification

Focused contract + CLI tests: **36 passed, 0 failed**, exit 0.

- Final run: `lab_tmp/c6_f4_preflight_cli_20261105/run-03/pytest.log`
- Log SHA-256: `966F14E523C48EE3B874196CA85278B3F23809277AE5EEC0DB4E881128195147`
- CLI SHA-256: `A60ED552593104B529037C5AF34DEE934A5A1DBC47F5C9A5514D40ABD3048B50`
- Contract validator SHA-256: `2A692FD4F43626BE3CA65D69BD9E828E054F5CEF0577BECFBEDFE855A4F0BB67`
- New CLI test SHA-256: `1BA85C7CC7476E9EE83A6593A5BD767662029A65F0946EB02A3AFF6B90F5530F`
- Contract tests SHA-256: `C8D24B74400279D1D891593C44FF60BBFEF565A5A1DF788A0518C48AB2FB1682`

The first attempt is retained at `lab_tmp/c6_f4_preflight_cli_20261105/run-01/`
and failed test collection because the test helper module was not on
`sys.path`. The corrected test import then passed in run-02; run-03 is the
final run after path/reparse-point checks were added.

## Acceptance boundary

This adds a usable package preflight step for future F4 evidence intake. No
real dataset was admitted or evaluated, no forecast or service was started,
and no market data was collected. F3 source rights/PIT evidence and F4
contemporaneous Lumo forecasts, mature outcome labels, and the registered
252-session confirmation period remain open. Overall C6 remains
`not_accepted`; real forecast effect remains `not_confirmed`.
