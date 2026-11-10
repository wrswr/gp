# C4 label-chain audit follow-up — minimal revision 3

Status: AUTHORIZED narrow correction after the prior W1 label revisions. Only the W1-owned forecast module may change. No tests, imports, CLI, or runner until all source changes and independent reviews close and a new one-shot test approval is issued.

## Findings

The current maturity evaluator accepts a matching label even if its label_id is missing/non-string, although C4 evidence requires immutable IDs and repository records always have them. It also chooses the first security alias by precedence without rejecting conflicting simultaneous aliases, whereas the repository identity helper rejects conflicting aliases. Finally, an invalid supersession chain adds invalid reasons but also adds required_member_label_missing; the later state classifier prioritizes missing, so malformed chain evidence is counted as missing instead of invalid, and per-label evidence audit does not record the chain reason.

## W1 — only analysis/portfolio/forecast.py

Before SHA-256: 82FBDFF75218406148549EA47A45CF621671570324FE8FF83731E032F907DEF2.

Fail closed for missing/malformed label_id on any matching candidate. Normalize all present security aliases and reject the row when they conflict. When a matching supersession chain is invalid, classify the affected requested member as invalid rather than missing, and attach stable invalid-chain reasons to the affected evidence-audit row(s), preserving raw requested/label counts and denominator reconciliation. Keep current mature-status and identity requirements. Do not change supersession behavior beyond these audit/identity checks. Report exact before/after SHA and paths; AST parsing only if needed. No imports/tests/CLI/runner.
