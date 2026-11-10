# C3 synthetic scenarios revision 3 — 2026-10-29

Status: authorized minimal correction. W4 review report SHA-256 `02609A029B147C1C5923C6C89D11CF003A5A2E8A06C50F11DE9895260D735E30`; exact current source `analysis/portfolio/scenarios.py` SHA-256 `01A2B7B1FFE1461F03AE7B24511DFCDC58DC569ABEE739C72B1058CBD147A437`. Permitted owner: Worker B only; permitted path is that single source file.

Finding: `_SCENARIO_KEYS` allows `required_codes`, but when `specific_shock` is supplied and not explicitly absent, required codes are checked only for candidate membership, then missing entries are silently treated as zero by `.get(code, 0.0)`. This violates fail-closed required-data semantics.

Required correction: if the specific component is present and not declared absent, require every `required_codes` entry to have an explicit finite `specific_shock` value; reject each scenario with an explicit missing-required-specific-shock reason and preserve all request/audit denominators. Only the explicitly absent whole component may default to zero. Keep the prior four R1 and two R2 scenario fixes unchanged.

No tests/imports/probes/runner; do not modify another path, card, test, or dependency. Stop at a new exact SHA and report the single-file diff. W4 must independently re-review the exact new hash before any test preparation.