# C4 actualization early-return audit revision 9

Date: 2026-10-29 (Asia/Shanghai)
Applies to C4 frozen card SHA-256 `B907F07843973DD101F2F9E65CC7D49F4777C7630511E06E615E4A560025AC1C`.

## Authorization and exact scope

- Sole writer: W1, thread `01a10c77-aaf7-7c12-8268-a79de9cb741d`.
- Sole writable source: `analysis/portfolio/forecast.py`.
- Required before SHA-256: `BD1981E8E71AE05AC2FF9D36EDAFAC7AE709BEB6F660D1426F984C703EDFD6E2`.
- Finding from W3's correctly scoped read-only review under `docs/implementation/PORTFOLIO_C4_REVIEWER_SUBSTITUTION_ADDENDUM_20261029.md` SHA-256 `393EB1AAD42C21E4B8615FE270A007388229EDB6CB4A0A5F1FE466BB68FD7E27`, independently confirmed by the supervisor at `actualize_fill_evidence` lines 864–912.

## Required minimal correction

The function initializes one `invalid` disposition per raw requested-delta row and reconciles its counts. However, when `starting_state` or `terminal_state` is missing, it returns before creating a per-row requested-delta audit entry. Keep the early failure and `realized_net_pnl=None`, preserve all existing raw/requested and invalid/filled/partial/unfilled counters, and before returning append exactly one invalid audit record for every raw requested-delta row, with its original index and a reason such as `starting_or_terminal_state_missing`. Do not infer fill status or P&L from missing state. The audit-row denominator must equal `requested_deltas_raw`; duplicate or malformed rows remain separately auditable by original index.

## Stop conditions

- Verify this card, C4 card, the exact reviewer-substitution addendum path and hash above, and the exact before source SHA before editing; stop on any mismatch.
- Edit no other file. Do not change tests, fixtures, guard, runner, manifest, sidecar, plan, or another source.
- Do not run tests/pytest, import the module, invoke CLI/runner, probe, or access production.
- After the narrow edit, stop writing and report exact after SHA, changed path, and an explicit no-execution statement. W3 must re-review that exact hash read-only.

