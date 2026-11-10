# C1 offline pytest provisioning addendum — 2026-10-28

## Authorization and current state

The user authorized a separately scoped, offline-only attempt to provision pytest into the existing pinned C1 lab interpreter after the frozen run was blocked before collection with `No module named pytest`. The original C1 card remains unchanged and remains the source of test scope. This addendum only governs local dependency provisioning; it does not authorize a test run.

The fixed interpreter is `lab_tmp/ui-venv/Scripts/python.exe`. The user has not supplied a wheelhouse yet. A read-only search found no pytest wheel in the authorized working tree, and the pinned interpreter's pip cache reports no locally built wheels. The only wheels found in the tree belong to an unrelated efinance package and are not suitable.

## Permitted provisioning boundary

- Use only a complete, user-provided wheelhouse placed under `lab_tmp/portfolio_c1_20261028/offline_wheelhouse/` (or a user-provided read-only path if the user specifies one). No network access, index lookup, package download, alternate interpreter, or system-wide installation.
- Install only pytest and its explicitly required dependencies into the existing pinned lab virtual environment, using pip's offline mode (`--no-index` and an explicit local `--find-links` path). Do not upgrade unrelated packages.
- Before installation, inventory and SHA-256 every wheel and record package names/versions. If the wheelhouse is incomplete or incompatible, stop and report the exact missing wheel; do not attempt a download or substitute interpreter.
- After installation, record the exact interpreter path/hash, pytest/dependency versions, wheel hashes, and installed distribution file hashes. Add these artifacts to a new frozen manifest/sidecar/plan; the runner must verify the frozen installed-package files as well as the interpreter before execution.
- Any package installation changes the C1 freeze. Tests remain prohibited until the updated assets are stopped, all hashes and the fixed 58-case denominator are independently reviewed, and a new one-shot supervisor approval is issued. The consumed prior token cannot be reused.
- If the user does not provide a complete compatible wheelhouse, C1 remains `blocked_before_collection`; C2 must not start.

## Evidence preserved

The prior one-shot run is recorded in `PORTFOLIO_IMPLEMENTATION_LEDGER_20261028.md`: run ID `C1-20261028-185330-53fde832`, pytest collection did not start, observed count `0/58`, and no test case executed. This is an environment blocker, not a passing or failing test suite.
