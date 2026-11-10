# C4 label-chain canonical security identity — minimal revision 6

Status: AUTHORIZED narrow correction to W1-owned `analysis/portfolio/forecast.py` only. This follows read-only cross-review of revision 5. No tests, imports, CLI, or runner before the full source freeze, independent review, a new frozen bundle, and a fresh one-shot approval.

## Finding

Label lookup now supports normalized `security_code`, `code`, and `security` aliases, but supersession chain identity still compares only the raw `code` field. Two labels for different securities that each provide only a valid `security_code` both have `code=None`; a `supersedes` link between them can therefore be accepted as same-security and allow the wrong security's label to become the active maturity leaf.

## W1 — only `analysis/portfolio/forecast.py`

Before SHA-256: `5B7B27B13CF37CCA8BAC7974C5A73AE3EC58FF1035E629C85AB4654779D36B20`.

Use the already normalized, unambiguous security code as part of each label's supersession identity. For a link to be valid, both parent and child must have valid nonconflicting security aliases and their normalized codes must match, in addition to every existing snapshot/forecast/horizon/target/calendar/units identity check. Different securities must be marked invalid even when both lack a raw `code` key. Invalid/missing canonical security identity in a supersession chain must fail closed and attach stable reasons to the affected audit rows. Preserve valid aliases, requested-label denominators, and all existing mature/status/ID/audit behavior. Report exact before/after SHA and changed paths. No import, test, CLI, or runner; AST parsing only if needed.
