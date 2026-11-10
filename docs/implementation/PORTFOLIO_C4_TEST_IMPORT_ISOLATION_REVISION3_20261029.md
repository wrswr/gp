# C4 test-import isolation revision 3 — 2026-10-29

## Trigger and evidence

This is a supervisor-issued, test-harness-only correction following the third C4 one-shot failure. C4 run `C4-20261029-075441-373eb79e` used manifest SHA-256 `8CED1E0F2F8E4C7E1AB0D33551F9BD41736AA3EF4A9C94F5A45A2976AA753FE1`, approval ID `SUP-C4-b64a52b31fa74d17adb64ca53a776d70`, and approval artifact SHA-256 `D7F81545684B641D1E08CAABF1337C8756EBE3A4D0170E72FD502DE6C199C6C3`. The one-shot token claim was consumed; do not reuse it.

The run failed during pytest module collection, before any acceptance function was collected or executed: expected 32, collected 0, executed 0, passed/failed/skipped all 0, pytest return code 4, runner exit 1. The traceback is `ModuleNotFoundError: No module named 'pandas'` while importing `data_store/__init__.py`; that unrelated package initializer eagerly imports `dragon_tiger_repo` and other broad data-store exports before `data_store.portfolio_snapshot_repo` is reached. Exact retained run directory:

`lab_tmp/portfolio_c4_20261029/runs/C4-20261029-075441-373eb79e/`

- `run_manifest.json` SHA-256 `1588F1E8802B8121A4F782EDB3EF9AC590D493C34EE60FC309371C185973D930`
- `stdout.log` SHA-256 `BF83CEBD8FC972FE8D44C9219A62B5CF94C91FBB3B086DC7DE82DC5E2537B5EF`
- `stderr.log` SHA-256 `73BBC17A802700CFB26D625A5AC2528364E591D85AF2D7B799CFEA6EAD397D08`
- `guard.json` SHA-256 `02FD9C982ECFC2FF07BC735F415DC2DC27841F68323F2372623CB94CBBDB1F93`: clean=true, network=0, child-process=0, protected-write=0, blocked paths empty.
- `timing.json` SHA-256 `A27E1BBBA06BDDAD8D213F6782469BEADE5EBECB9D7A50D507716DB4E38F00DD`.

## Minimal correction assigned

Lead is the sole writer for `lab_tmp/portfolio_c4_20261029/**`. After confirming the exact current test-source before SHA, change only `tests/test_portfolio_c4_acceptance.py`'s import bootstrap so the C4 modules can be loaded without executing the unrelated eager `data_store/__init__.py` re-export initializer. Use an explicit test-local namespace package for `data_store`, with `__path__` pointing only to the frozen project `data_store` directory, before importing `data_store.portfolio_snapshot_repo` or `scripts.research_portfolio`. Keep those two actual project child modules loaded from their frozen source paths. Add a short comment stating that this bypasses unrelated aggregate package initialization only for the hermetic C4 module tests; it does not establish that the broad `data_store` re-export package initializes in the isolated pytest runtime.

Do not modify any project source, project dependency/requirements, production path, guard policy, runtime package set, fixture semantics, assertion body, frozen slot count, node IDs, or 32-slot denominator. Do not install/download pandas or any dependency. Do not execute pytest, import/project code, CLI, AST/compile, runner, probes, or services during this correction. Preserve every prior run and approval artifact.

When stopped, report exact before/after test SHA, diff path, the import-bootstrap-only change, and confirm no execution. Then refresh the static review and freeze artifacts with the updated test and this card/ledger hashes, preserve all three failed run records and consumed approval evidence, and return manifest/sidecar/plan to `prepared_for_supervisor_review`, `frozen=true`, `run_approved=false`, with a fresh exact denominator of 32 and null current approval/token fields. No further run is authorized until the supervisor independently reviews and re-freezes the complete bundle and issues a new single-use approval.

## Acceptance boundary

This correction isolates the two C4 child modules under test from unrelated package-wide imports. It is not a project-code fix, does not add or remove a project dependency, and does not claim broad package initialization success. C4 remains unaccepted; effect remains `not_confirmed`, external gate remains `pending`, and C5/C6 remain gated.