# Portfolio C2 supervisor closeout — 2026-10-29

Status: **ACCEPTED (synthetic engineering contract only)**.

## Frozen acceptance run

- Run: `C2-20261029-061133-1a06a18b`
- Frozen manifest SHA-256: `7175DE5486DD61414A67C387BD010C00C99E46D40B99D764EAC1FC8F0304FD0E`
- Supervisor approval JSON SHA-256: `71F568A812E8240A9DBF7277B82B334699BDD43E1BC4EF9CA7BD04A2E2E8BFEE`; its one-shot token is consumed and must not be reused.
- Result: **24 collected, 24 passed, 0 failed, 0 skipped**. Pytest exit 0; runner exit 0. Pytest elapsed 1.74 s; runner elapsed 3.486757 s.
- Guard: network attempts 0, child-process attempts 0, protected-write attempts 0, blocked paths empty.
- Provenance: `ok=true`; `risk_model.py` loaded from the frozen working project at SHA-256 `32C4BC1D9158AFC88723F176090AE941D2F9F3D0009E4FB01E76EB7BB1B724C1`; 24/24 collection denominator confirmed; Python cache prefix stayed under this run directory.

## Raw run artifacts

| Artifact | SHA-256 |
|---|---|
| `pytest_output.txt` | `5E4A023DDCCC1D65DC90F4D7537884F1F48DE2F3D9C2FC86F2273637A5E722C1` |
| `guard_summary.json` | `5A2170903CB799C45EDEAEAB0F2B38013D4E246BA658B99BEED8FF58F15A3C41` |
| `provenance.json` | `BB909E77C0766949D14ABB6E815063F73A9FFE83B87F434FB51260010FF541E8` |
| `invocation_record.json` | `AADFC2D4C940A54E504B08FC33D87C8FC705BAEF49AB70404D51B64B7A6F5CEB` |

The consumed approval was archived by the exclusive lab owner after the run; approval artifacts and all prior failed runs remain preserved. No retry was performed.

## Scope and limits

C2's fixed 24 synthetic acceptance cases passed against the frozen sources and guard. This establishes the specified engineering contracts only. It does **not** establish investment performance, production readiness, real-provider integration, or global optimality. Effect status remains `not_confirmed`. C1 and C2 are accepted; C3 may now be planned in dependency order. C4-C6 remain not started. External optimizer/integration and mature-effect evidence gates remain open where applicable.