# C4 label identity null-alias follow-up — minimal revision 5

Status: AUTHORIZED narrow correction to the W1-owned `analysis/portfolio/forecast.py` only. This closes an edge case in revision 4's explicit alias validation. No tests, imports, CLI, or runner before full source freeze, independent review, a new frozen bundle, and a fresh one-shot approval.

## Finding

Revision 4 gathers only security alias keys whose values are not `None`. A record that explicitly contains `code: null` alongside a valid `security_code` is therefore accepted as if the null alias were absent. The repository's identity resolver treats a present null alias as invalid. This leaves a mismatch between the repository and evaluator and violates fail-closed validation of every present alias.

## W1 — only `analysis/portfolio/forecast.py`

Before SHA-256: `A89B8317573A3B538AAEE16AF19E9A11D172FB129355FB1B2A31A0D0A0F57343`.

Include every alias whose key is present, including explicit `None` or blank values. Any present alias that cannot normalize to a valid security code makes the row invalid; do not treat it as absent. Associate the invalid evidence with any requested member code represented by its other successfully normalized aliases, mark its evidence-audit row invalid with a stable reason, and preserve requested/raw-label denominator reconciliation. Keep conflict, label ID, mature status, full identity, and supersession behavior unchanged. Report exact before/after SHA and changed paths. No import, test, CLI, or runner; AST parsing only if needed.
