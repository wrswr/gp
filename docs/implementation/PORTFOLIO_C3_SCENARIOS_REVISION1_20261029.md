# C3 synthetic scenarios revision 1 — 2026-10-29

Status: authorized narrow repair. Reviewer finding source: `PORTFOLIO_C3_IMPLEMENTATION_REVIEW_WC_20261029.md`, SHA-256 `36B844F2A0787E8A1B0BF0B74A6175E4034FC237EEC3152A0FB2C72D38E15CE5`. Permitted owner: Worker B only. Permitted path: `analysis/portfolio/scenarios.py`; required before SHA-256 `04FF9B6AF966E2AF08C2CF191F38697A595D0B7FEE238BED2BA12D405D639D8F`.

Resolve only these four findings:

1. Missing required code-to-industry mapping must return an auditable `data_incomplete` result before any indexing/evaluation can raise `KeyError`; retain raw request and scenario denominator.
2. If `industry_shock` is present, require a finite shock for every mapped portfolio industry regardless of caller-supplied `required_industries`; only an explicitly declared absent whole component may contribute zero. Do not let empty/partial required lists waive coverage.
3. On nonfinite computed shock/contribution/portfolio result, mark that scenario rejected with a reason, update its audit row, and reconcile `scenario_raw = scenario_accepted + scenario_rejected` and result-record counts without hiding it.
4. Reject duplicate normalized industry-map codes with an explicit reason instead of iteration-order overwrite.

Preserve deterministic additive formula/order, canonical hashes, assumption/source/date/unit audit, not-a-probability label, not-modeled list, and `effect_status=not_confirmed`. Do not edit tests, other files, C2, or dependencies. No test/import/probe/runner. Stop writing and report exact final SHA, diff/file list, and AST-only result if already available. W4 must independently review the new exact SHA before tests can be prepared.