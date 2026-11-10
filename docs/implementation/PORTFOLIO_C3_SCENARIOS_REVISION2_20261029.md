# C3 synthetic scenarios revision 2 — 2026-10-29

Status: authorized minimal correction. Reviewer report `PORTFOLIO_C3_IMPLEMENTATION_REVIEW_WC_20261029.md` SHA-256 `DDDCBE3EF88DAA4BE24391980685105116AE788D861B171904CD952157B8159C`. Permitted owner: Worker B only. Permitted path: `analysis/portfolio/scenarios.py`; required before SHA-256 `3408D2BB78059D615D28850AE4DF961DFB24B97796AE69DA109903BE1C3DD209`.

The four revision-1 findings are statically closed. Resolve only:

1. If reference weights do not provide exactly the canonical candidate code set, fail closed without indexing absent weights. Return auditable `data_incomplete`; preserve raw scenario count and create one rejected audit row per requested scenario (including scenario identifier/reasons where readable), with no computed result records. Ensure `scenario_raw = scenario_accepted + scenario_rejected`.
2. If a component appears in `absent_components` and its data field is also present in the scenario object, reject that scenario as an explicit declaration/data conflict. Apply to market, industry, and specific shocks; never silently prefer either value.

Preserve the revision-1 fixes, deterministic formula, complete reasons/denominators, and effect claims. No tests/imports/probes/runner; do not edit other paths. Stop at exact after SHA and report one-file diff. W4 must re-review this exact new hash; no tests may be prepared/run until that closes.