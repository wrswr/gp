# C6 P3 timing adapter closeout — run 58

Date: 2026-11-07

## Gap and change

The P3/F2 crosswalk previously checked declared formulas, horizons, price basis,
calendar references, and evidence hashes, but did not compare declared
`generated_at`, `analysis_as_of`, `feature_available_at`, and
`decision_cutoff` chronology. It could therefore report structural compatibility
without flagging a declared post-cutoff feature timestamp.

The crosswalk now reports `temporal_compatibility` separately:

- `incompatible` for malformed/naive cutoff or feature timestamps, generation
  before the cutoff, input as-of after the cutoff/generation, or any declared
  feature available after the cutoff;
- `unconfirmed` when required timing fields are missing or P3 input provenance
  is date-only;
- `declared_compatible` only when supplied timestamp declarations are
  timezone-aware and chronologically consistent.

This remains a diagnostic only. It does not authenticate the timestamps,
complete the feature inventory, create F2 sample rows, or establish forecast
quality. `evidence_status` remains `not_confirmed` and `evaluation_status`
remains `not_run`.

## Verification

- `tests/test_c6_p3_adapter.py`: 13 passed.
- P3 adapter, daily forecast service, and daily forecast preview service:
  59 passed using `.venv-intraday`.
- The system Python lacks pytest. Its attempted combined unittest invocation
  failed during import; this is retained as an environment/test-run record.
- An initial adapter-only run had one test error because the new assertion was
  placed in the target-only helper test rather than the crosswalk test. The
  assertion was moved to the correct test; the full targeted run then passed.

## Hashes

- `research/c6_p3_adapter.py` SHA-256:
  `DDB70853351C0765FF9AF75C11BF4E10C63295C042D1E21ABA550C1C867E5B06`
- `tests/test_c6_p3_adapter.py` SHA-256:
  `FAF2507C0BC35C43DF3954245BD692D40E6BDDF264231B7D1F92D006B2B593B6`

## Acceptance boundary / next work

The temporal consistency code path is implemented and locally tested. The
development container was rebuilt and recreated from the current tree; its
adapter SHA matched the source, health was `healthy`, and `/` plus
`/research/c6` returned HTTP 200. Independent review and browser interaction
acceptance remain outstanding. This change does not close F3/F4, does not
establish authenticated point-in-time input provenance, and does not upgrade
C6 forecast-effect status.

## Development container smoke

- Service/container: `lumo-trade` (`lumo-trade:local`), loopback port 7070.
- In-container adapter SHA matched source:
  `DDB70853351C0765FF9AF75C11BF4E10C63295C042D1E21ABA550C1C867E5B06`.
- Health: `healthy`; `GET /` and `GET /research/c6`: HTTP 200.
- `GET /api/c6/research-summary` and `GET /api/c6/f3-evidence-summary`:
  HTTP 200 with summary JSON. F4 remains retrospective and `not_confirmed`;
  F3 remains exploratory and `not_accepted`.
- Natapp and unrelated containers were not modified.
