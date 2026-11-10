# C4 repository path and concurrent commit fixes — revision 1

Date: 2026-10-29 (Asia/Shanghai)
Owner: W2 `01a14088-916f-7363-b052-c5c783d4555e`
Scope: only `data_store/portfolio_snapshot_repo.py` in the authorized isolated working root.

## Frozen baseline and review source

- Required before SHA-256: `0533FF868213FE72EECCFFCC0AC58F265B377787902317836C879164124642F9`.
- Proceed only if the current file matches that hash; otherwise stop.
- W3 independently reviewed this exact hash and reported (a) `_contained` resolves the path before checking symlink components, which can erase an in-root symlink from the later check, and (b) `_atomic_write` uses a content-derived shared temp name and unconditionally unlinks it in `finally`, so concurrent identical writes can remove another writer's temp file.
- User chose preserve-current-state for the production incident. Do not access or modify `E:\lumo-trade`.

## Required minimal changes

1. **Symlink-safe root containment.** Validate the lexical path components under the resolved explicit root before resolving the candidate path. Reject `..` traversal and any symlink component before a read or write can follow it. Then resolve and enforce that the final path remains within the explicit root. Do not rely on inspecting only the already-resolved path. Keep the check shared by record, lock and temporary paths.
2. **Concurrent atomic-write temp ownership.** Give every `_atomic_write` invocation a unique, root-contained same-directory temp name and create it exclusively. Track successful creation/ownership; cleanup may unlink only the temp created by that invocation. If exclusive creation fails, never remove a pre-existing path. Preserve fsync and atomic no-overwrite commit behavior and fail-closed recovery.

## Restrictions and evidence

- Only the isolated `data_store/portfolio_snapshot_repo.py` may change.
- No tests, pytest, imports, CLI, runner, network, dependency installation, production access/write, service, deployment or migration.
- Report exact before/after SHA-256 and changed-path list, then stop for W3 read-only review.
