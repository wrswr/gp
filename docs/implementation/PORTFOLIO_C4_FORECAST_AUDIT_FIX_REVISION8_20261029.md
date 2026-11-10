# C4 forecast audit fixes — revision 8

Date: 2026-10-29 (Asia/Shanghai)
Owner: W1 `01a10c77-aaf7-7c12-8268-a79de9cb741d`
Scope: only `analysis/portfolio/forecast.py` in the authorized isolated working root.

## Frozen baseline and authorization

- Required before SHA-256: `73802C804340972E49F7AD18B45B2C62C3F55575029DF7EDBF604081968A41D6`.
- This baseline includes revisions 1–7. Do not proceed if the current hash differs.
- This task is based on the W2 independent read-only review of that exact SHA. W2 reported the security-qualified supersession fix and repository label-alias normalization closed; the findings below remain.
- Do not read or write production `E:\lumo-trade`. The user's disposition is preserve-current-state; no cleanup, copy, rollback, or runtime/deployment action is authorized.
- No pytest, tests, imports, CLI, runner, network, provider/model, service, deployment, migration, or production write. Report before/after SHA-256 and changed paths, then stop for independent review.

## Required minimal changes

1. **Verify source-watermark content integrity.** In `evaluate_maturity`, require the supplied watermark's `content_hash` to equal the canonical hash of its content using the existing helper/protocol (exclude only the `content_hash` field). A missing, malformed, or mismatching digest must make the watermark invalid and keep maturity `source_incomplete`; it must not be accepted merely because it is a non-empty string. Keep the source ID, observed/recorded cutoff, target date/session index, calendar hash and timezone checks. Preserve all evidence and request denominators.
2. **Fix subset grouping and metadata.** In `align_member_forecasts`, mark `subset_reference_excluded_from_full_evaluation` true whenever any compatible group is partial, as well as when requested members have invalid/incompatible evidence. In `aggregate_scenarios`, decide eligibility for the current group, not by asking whether any group is partial; a full group must still aggregate when another separate group is a partial subset. Do not calculate or label a partial group as a full-portfolio scenario. Return per-group completeness/status metadata so the excluded subset and full group remain distinguishable.
3. **Close actualization request dispositions.** Preserve `requested_deltas_raw` as the original request denominator. Add a dedicated `invalid_requested_members` count and classify every raw requested-delta row exactly once as invalid, filled, partial, or unfilled. Ensure `invalid_requested_members + filled_members + partial_members + unfilled_members == requested_members` for every return path after the input collections are established; malformed/duplicate rows must not disappear into the unrelated global `invalid_rows` count. Keep per-row audit records and existing P&L fail-closed behavior.

## Acceptance evidence for this revision (static only)

- W1 reports the exact before/after hash and confirms only the authorized file changed.
- W2 independently reviews the after hash read-only for all three findings and confirms no test/import/CLI/runner was run.
- No C4 test or runner is authorized by this revision; the full frozen 32-slot gate remains unchanged.
