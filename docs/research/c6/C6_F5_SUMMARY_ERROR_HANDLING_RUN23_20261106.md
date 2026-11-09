# C6 F5 research summary error handling — run-23 (2026-11-06)

## Change

The research-summary endpoint previously returned `str(exc)` for missing or unreadable files. In the deployed container this exposed an absolute `/app/data_store/...` path in the page. The API now returns stable error codes for missing/unreadable files and invalid JSON, preserves the summary reader's allowlisted integrity/schema/contract codes, and collapses unknown exception text to a generic code. The page maps known errors to a safe Chinese message and keeps the results table fail-closed; it never renders metrics when the summary is unavailable.

This change does not manufacture or replace the F4 artifact. If the required frozen summary is absent or has the wrong hash, the endpoint remains unavailable and the UI says so without exposing host paths.

## Verification

- Targeted `tests/test_c6_f5_research_summary.py`: 7 passed.
- Full deterministic C6 regression: 43 Python test files, 461 pytest test cases passed, 15 pytest subtests passed, 0 failures/errors/skips; JUnit testcases 461 (suite-reported count 476 includes the 15 subtests).
- Three Node UI contracts passed: candidate pool 9 scenarios, daily forecast 10, quote snapshot 4 (23 total).
- Run manifest covers 96 source/test paths; before/after SHA-256 comparison reports 0 drift.
- No market collection, production data access, or service startup was part of the regression.

## Run evidence

Directory: `lab_tmp/c6_final_regression_20261106/run-23/full-regression/`

- Manifest SHA-256: `b4a3a05432b2541fc4099285451d573bc1e3a91497574c12ce377e658518d1dd`
- Execution SHA-256: `8c3de2fc70f48d9765ffba5ccdd7ed43e08cf8004f2167f9e2b384231c195218`
- JUnit XML SHA-256: `1037b9011142d5c83f9e4276c0d7631b5968fde7cd64682c464a8c04dd9d4edd`
- Pytest log SHA-256: `73dc3204ad319c6a020dd53b04786c93a8e45f6f04d435c9c0e2a0a831b764cd`
- Candidate UI log SHA-256: `be65665d254e7b77d02354297b0d1277500cda64474dcc071cc5763f8449fec2`
- Daily forecast UI log SHA-256: `d98d1e5de5a07ffe0d0731ffb0abf2d226e0b0c812de63a300fe6fe9535bc37f`
- Quote snapshot UI log SHA-256: `247c787f56a3897c0198707173bd729e20db8a9161493072ed4887936847b636`

Changed source hashes:

- `webui/robyn_app.py`: `485ccf228fb4031806a8ced9457822315e9b4f4c414ec43849bfb31ac599265e`
- `webui/templates/c6_research.html`: `2bc00c1db40ed7287dbfa664e40a02decce1a065c184fb305735f3eda48371a0`
- `tests/test_c6_f5_research_summary.py`: `ea36809e814cb0424f0e895cf7db86b8363cc6862e6c1f589f5db9089ae63e85`

## Runtime observation and remaining gate

The currently running `lumo-trade:local` container on `127.0.0.1:7070` was built on 2026-10-20. Read-only inspection found the summary JSON missing from `/app/data_store/`, the route source predates this change, and `/api/c6/research-summary` returns 404. The current Dockerfile copies the project tree and `.dockerignore` does not exclude the summary artifact, so a fresh image built from the current development tree should contain it. The existing container was not rebuilt or restarted in this run. Its 7070 endpoint is distinct from the previously shown browser URL on port 18772.

F5 code-level regression passes, but the currently running image has not been updated or visually rechecked. F4 forecast effect remains `not_confirmed`; F3 source/PIT/corporate-action admission gates remain open.
