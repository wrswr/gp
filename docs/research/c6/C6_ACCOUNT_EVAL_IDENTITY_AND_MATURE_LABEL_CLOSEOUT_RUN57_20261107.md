# C6 account evaluation identity and mature-label closeout — run-57

Date: 2026-11-07

## What changed

- Account archive evaluation now reuses the F5 evaluator's fail-closed `_score_state` checks for every `mature` label. It requires a confirmed target calendar, forecast-before-close timing, point-in-time input evidence and hashes, source provenance, traded endpoint, matching adjustment basis, complete-through date, post-close observation, and recording after observation. Returned percentage-point values are used directly; no extra `×100` is applied.
- Pending, unavailable, ambiguous, and missing-label rows remain in the requested denominator and are not scored.
- Model groups now use a canonical SHA-256 identity over model/version/formula, applicable implementation or model/tokenizer hashes, tokenizer identity/version, context length, device, artifact source, prediction method and stable parameters. Per-call `prediction_output_sha256` is excluded. Legacy string/mapping IDs use the same version fallback independent of record order.
- The F5 evaluator, preregistered sample schema, and stored archive format were not changed.

## Independent review and tests

Independent read-only review passed for strict scoring semantics, percentage-point scale, actual baseline/Kronos identities, runtime-configuration grouping, output-hash exclusion, and legacy ordering.

- Python targeted suite: 140 passed + 10 subtests passed; JUnit denominator 150; zero failures/errors/skips; 30.48 seconds.
- Authenticated/account-scoped Robyn route: 1 passed.
- Node UI contract: 12 scenarios passed.
- Initial test import-path failures were retained in the run evidence and corrected retries passed; no code weakening was used.

## Development container

Only the local `lumo-trade` Compose app was rebuilt and force-recreated with `--no-deps`. It is healthy; the in-container service SHA matches the merged source; `/research/c6` returns HTTP 200. Natapp and the unrelated stopped intraday-monitor container were left untouched.

## Acceptance boundary

This is a code/test/deployment closeout for the account diagnostic path. It does **not** establish real forecast accuracy or close C6. F3 remains `not_accepted`; F4 remains `not_confirmed`; overall C6 remains `not_accepted`. No provider/model call, market-data collection, production access, account archive write, or trade occurred.

## Hashes

- Evaluation service: 837d8b6a82ce2949d8e8f15876b41e389a5d12a7eab25a34b07426501e5a50b0
- Evaluation service tests: e870716a6edc878b9a5d1b36419b4f21bdcd8921596ecde1a26074ffb3775ead
- Run manifest: 47125830911613e148fd85bd52bddc2fde44d3053fa140fc5f7ea8beef68dfd6
- Evidence directory: `lab_tmp/c6_account_eval_run57_20261107/`