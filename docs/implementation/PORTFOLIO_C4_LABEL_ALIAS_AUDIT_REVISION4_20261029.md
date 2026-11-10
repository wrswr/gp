# C4 label alias audit follow-up — minimal revision 4

Status: AUTHORIZED narrow correction. This follows revision 3 after static inspection. Only the W1-owned `analysis/portfolio/forecast.py` may change. No tests, imports, CLI, or runner until all sources are frozen, independent review is closed, and a fresh one-shot approval is issued.

## Finding

Revision 3 rejects conflicting security aliases when a requested member matches the first canonical alias selected for the row. If aliases conflict and a requested code appears only in a later alias, the row is not indexed under that code and the member is counted as missing. Also, evidence-audit rows for conflicting aliases can remain `eligible_as_of_cutoff` when no requested member happened to match them. Both behaviors hide malformed evidence and misclassify the denominator.

## W1 — only `analysis/portfolio/forecast.py`

Before SHA-256: `9D3A310A26B5D5418D922DD2AE30BAC4424F57B06D87162F786902A87FD3CABC`.

For every label row, normalize every present security alias. A malformed or conflicting alias set must never become a valid label match. Associate its invalid evidence with each requested code represented by any successfully normalized alias, so affected members classify as invalid rather than missing. Mark the label evidence-audit row invalid with a stable alias reason even when no requested member references it. Preserve raw label/request denominators and stable reconciliation; do not accept one alias by precedence when another conflicts. Keep current mature-status, ID, full-identity, and supersession checks unchanged. Report exact before/after SHA and changed paths. AST parsing only if needed; no import, test, CLI, or runner.
