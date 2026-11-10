# C4 maturity label status and field alignment — minimal revision 2

Status: AUTHORIZED narrow source correction. This is a separate follow-up after the supersession-chain revision. Only the W1-owned forecast module may change. No tests, imports, CLI, or runner until C4 source freeze/review/runner approval completes.

## Finding

After the first label-chain correction, the evaluator chooses a unique leaf by supersedes links but does not check the selected label_status. The repository explicitly excludes pending/incomplete rows from current heads and treats superseded as historical, yet evaluate_maturity can still select such a row and count it mature if actual_return and timestamps are populated. This can turn a pending/incomplete/superseded label into confirmed maturity. Also the repository accepts normalized security aliases (security_code/code/security), while the evaluator indexes and matches only code; an otherwise valid repository label using an accepted alias is silently missing.

## W1 — only analysis/portfolio/forecast.py

Before SHA-256: 98E56143B15E0174B553FF730B79CBA291D4FB792119FC9289CE1674E884B8D2.

Fail closed unless the selected current leaf has the explicit mature status consistent with the existing C1 label_state contract; pending, incomplete, superseded, missing, unavailable, ambiguous, missing, or unsupported statuses must never become mature and must retain a stable reason/state in the denominator. Normalize the same security field aliases accepted by the repository before matching/grouping so repository labels for a requested security do not disappear from maturity evaluation. Preserve the supersession safety checks and all raw evidence denominator/audit fields. Keep effect_status=not_confirmed. Stop and report before/after SHA and exact changed paths. AST parsing only if needed; no imports/tests/CLI/runner.
