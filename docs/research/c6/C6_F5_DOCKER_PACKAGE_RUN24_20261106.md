# C6 F5 Docker package and full regression — run-24 (2026-11-06)

## Result

F5 code and package regression passed. This is code/package validation only; it is not a live browser acceptance, service deployment, F3 source admission, or forecast-effect confirmation.

- Targeted `tests/test_c6_f5_research_summary.py`: 8 passed.
- Full deterministic regression: 43 Python test files; 462 test cases passed and 15 pytest subtests passed; 0 failures, errors, or skips. JUnit reports 462 testcases and 477 suite tests including subtests.
- Three Node UI scripts passed: candidate-pool 9 scenarios, daily-forecast 10, quote-snapshot 4 (23 total).
- Manifest covers 99 source/test/config/data paths; all required paths present; zero post-run source drift.
- No market-data collection, production-data access, or service startup.

## Docker package check

- Validation image: `lumo-trade:c6-f5-run24-validation-b`
- Image ID: `sha256:d7cee6ef2da4a82f4dcf05005663cb4a81f96e85e14b8d6931098eb2cd734522`
- Image size: 1,205,171,025 bytes; build context: 52,790,000 bytes.
- One-shot container inspection confirmed the pinned `/app/data_store/c6_f4_research_summary.json` (SHA-256 `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`) and safe summary route are present; `lab_tmp`, `.venv-webui`, and `_t` are absent from the image.
- The image was inspected with `--network=none`; no application service was started. The existing `lumo-trade:local` container was not rebuilt or restarted and remains a separate stale runtime. Browser acceptance against the new image is still pending.

## F5 behavior covered

The summary API converts missing/unreadable files and invalid JSON into stable safe error codes instead of returning absolute filesystem paths. The page displays a safe message and remains fail-closed: it does not render unverified metrics when the summary is unavailable. `.dockerignore` excludes local scratch/regression directories and the development virtual environment from image context while retaining the pinned summary artifact.

The earlier failed offline Docker build (`apt-get` DNS failure) is preserved at `lab_tmp/c6_final_regression_20261106/run-24/docker-build.log`; it was not counted as a pass. The later isolated validation build succeeded.

## Evidence

Directory: `lab_tmp/c6_final_regression_20261106/run-24/full-regression/`.

- Manifest SHA-256: `f65ee4c9f20683e7a188a1f29021cfa5758cb5039ea8fd1c40e03e994279c14b`
- Execution JSON SHA-256: `7c6f3297358cdc5868bb7eb25edcdaed3baebe997fcb5c92bad4e9f16ef4d8bd`
- JUnit XML SHA-256: `483a75665650ce0472e4d14f93a326fccde0fa53e306518e1fee7b22d6ae0037`
- Pytest log SHA-256: `b73f7021dd33e7e4b6e92454262ae9f62b21dbe3eaf09ee277cc49e0c7834672`
- Node log SHA-256: candidate `be65665d254e7b77d02354297b0d1277500cda64474dcc071cc5763f8449fec2`; daily forecast `d98d1e5de5a07ffe0d0731ffb0abf2d226e0b0c812de63a300fe6fe9535bc37f`; quote snapshot `247c787f56a3897c0198707173bd729e20db8a9161493072ed4887936847b636`.

F3 source/PIT/action admission gates remain open, and F4 genuine forecast effect remains `not_confirmed`. Run-24 does not change those statuses or authorize a claim of predictive accuracy.
