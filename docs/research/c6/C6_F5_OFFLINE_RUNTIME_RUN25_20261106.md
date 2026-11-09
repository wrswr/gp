# C6 F5 offline runtime and full regression — run-25 (2026-11-06)

## Result

Run-25 passed deterministic code regression and a read-only visual/runtime smoke against a fresh development image. It does not accept F3 data, verify authenticated user workflows, or confirm predictive performance. Overall C6 remains **not accepted** and genuine forecast effect remains **not_confirmed**.

- Full deterministic regression: 43 Python test files; 464 testcases and 15 pytest subtests passed; 0 failures, errors, or skips. Python duration: 248.87 seconds.
- Three Node UI scripts passed 23 scenarios: candidate-pool 9, daily-forecast 10, quote-snapshot 4.
- Manifest covers 99 paths; 0 missing paths and 0 post-run source drift.
- Targeted offline startup tests: 2 passed, 36 deselected.
- No market-data collection, production database access, or changes to the existing `lumo-trade:local` runtime.

## Offline startup fix

The first network-isolated runtime attempt is preserved in `lab_tmp/c6_f5_runtime_validation_20261106/runtime01-network-isolated-startup.log`. Existing startup background tasks attempted external market/index requests; Docker DNS was blocked and the container logged 80 resolution failures. That attempt was stopped and was not counted as a runtime pass.

To make the test mode explicit without changing default startup behavior, `webui/robyn_app.py` now recognizes opt-in `KRONOS_OFFLINE_TEST_MODE=1`. After local interrupted-job reconciliation, this mode returns before starting license warm-up, market monitors, pattern refresh, paper EOD, stock push, quant-radar autosave, and sector refresh tasks. With the variable unset, existing startup behavior remains. Targeted tests cover both branches. Current source SHA-256:

- `webui/robyn_app.py`: `f6a1447b317c7613f5711a26b9f654a20c3370b8c64da8ce2015ceca97cafab1`
- `tests/test_robyn_app.py`: `aa15cdcb7069140dd44b52cddd8a092d2bd277e15f62d07d36edbb14b595c18b`

The successful read-only runtime used a fresh test image, non-root UID 10001, read-only root filesystem, ephemeral test data, Tushare disabled, offline startup mode, and a localhost-only published port. The container was stopped and removed after inspection. No application service remains running from this test.

## Image and page smoke

- Image tag: `lumo-trade:c6-f5-run25-offline-runtime`
- Image ID: `sha256:f144615c2474dd384786db3832b7e8dc4ca71986b8111cf6e8232d5a5f26e4d2`
- Image size: 1,205,203,132 bytes; Linux amd64.
- Build log SHA-256: `e53d74c260367d0c1e453852c2aa40bab55c4be15fd2059530763a217eba321a`.
- Image-content inspection verified `/app/data_store/c6_f4_research_summary.json` SHA-256 `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`; local scratch folders and the development virtualenv are absent. Check artifact SHA-256: `24c43f21df64445a9f2dd68d83bf44360ac5070b0ff254bc6b420cc5d2890d60`.
- `GET /research/c6` and `/api/c6/research-summary` returned HTTP 200; the API reported `effect_status=not_confirmed` and the pinned summary hash. Both static JS assets returned HTTP 200. The page did not disclose `/app/data_store` paths.
- Headless Chrome screenshot was visually reviewed. It renders the research page and labels the effect `not_confirmed`. The visible historical table is a public Qlib retrospective diagnostic sample (2024-01-02 through 2024-01-31, 22 sessions), not a contemporaneous Lumo forecast cohort, and is not evidence of predictive accuracy or a trade signal.
- Screenshot SHA-256: `6a2e7cda02140f206df3e6b08059078c7f4fcbb5f232fa0432230af7efd4d47b`.
- Runtime log SHA-256: `87d3885e4a31afaa73176f5c92d615cffda38eef19ac29a919c6c35709ba50c1`; offline marker present, DNS/network error markers: 0.

The screenshot validates layout and visible evidence labels. It is not an interactive authenticated-session test: login, model load, forecast creation, account isolation, and archive read/write were not exercised end-to-end in this browser smoke.

## Full regression evidence

Directory: `lab_tmp/c6_final_regression_20261106/run-25/full-regression/`.

- Manifest SHA-256: `7b5837eac8c138e47f65b998a763fd1d9ec1e2164f736a6c87c47085e2b2ac4b`.
- Execution JSON SHA-256: `47fd9f0b9d6a33d4bb21080fc84bc38b633e94db8622e569609032b4b19199ba`.
- Pytest log / JUnit XML SHA-256: `3ad08bd931e852228147055de0060a6adf13da9341df346da691a3c8b66a8476` / `9e601e30c0801e9d161a465a11602624ef96f09d4b217341f154c3df16f2bff5`.
- Node log SHA-256: candidate-pool `be65665d254e7b77d02354297b0d1277500cda64474dcc071cc5763f8449fec2`; daily-forecast `d98d1e5de5a07ffe0d0731ffb0abf2d226e0b0c812de63a300fe6fe9535bc37f`; quote-snapshot `247c787f56a3897c0198707173bd729e20db8a9161493072ed4887936847b636`.

The run-25 image was built from the current development source; it was not deployed to the user's current runtime. F3 source/PIT/action admission gates and the F4 prospective 252-session confirmation gate remain open.
