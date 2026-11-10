# C1 pytest dependency download authorization — 2026-10-28

This addendum supplements `PORTFOLIO_C1_OFFLINE_PYTEST_PROVISIONING_ADDENDUM_20261028.md` after the user's explicit instruction: if no local pytest wheelhouse exists, download pytest and its required dependencies.

## Narrow exception

- Network access is authorized only to retrieve the pytest wheel and its required runtime dependency wheels from the official PyPI package index. No other packages, repositories, providers, or application data may be accessed.
- The fixed C1 interpreter is Python 3.11.5. The official PyPI pytest project page currently lists pytest 9.2.0 as the latest release and `Requires-Python >=3.10`; therefore pin `pytest==9.2.0`. Source: https://pypi.org/project/pytest/ (checked 2026-10-28).
- Download wheel artifacts only (`--only-binary=:all:`) to `lab_tmp/portfolio_c1_20261028/offline_wheelhouse/`. Resolve required dependencies into that directory during this single acquisition step. Record exact index URL, package/version, wheel filename, byte size, and SHA-256. Do not install directly from the network.
- After acquisition, disconnect from network for all remaining provisioning. Install from the local wheelhouse only (`--no-index` with explicit `--find-links`) into the existing fixed lab venv. Do not upgrade unrelated packages or use any alternate interpreter.
- If resolution requires a source archive, an unrelated dependency change, or a package absent from the approved PyPI source, stop and report. Do not bypass this scope.
- The installed wheel contents and all resolved wheel hashes must be included in a new frozen manifest. The updated runner must verify installed distribution contents and the interpreter before the authorized one-shot run. A new supervisor review and one-shot token are required; prior approvals remain consumed/invalid.

No test run is authorized by this addendum. The purpose is to provision the missing test dependency and prepare a new reviewable freeze only.
