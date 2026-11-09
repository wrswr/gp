# C6 F3 R05 Docker Runner Implementation — 2026-11-07

## Status

Implementation is merged into the development tree, and targeted host-side tests pass. The full signed, one-use Linux container run has **not** been executed. F3 is therefore **not accepted**. The run remains gated on independent review and a fresh approval bound to the final source hashes, R05 input bundle, and the newly built immutable image ID.

This runner establishes forecast-only Qlib plumbing against the supplied BaoStock R05 sample. It does not establish BaoStock redistribution rights, point-in-time universe correctness, corporate-action completeness, or predictive effectiveness. Those remain `not_independently_confirmed`, `not_proven`, `incomplete`, and `not_confirmed` respectively.

## Implementation

- Added R05-specific container entrypoint and runner; the earlier 17-session runner is unchanged.
- R05 contract validates 100 selected securities × 261 sessions (26,100 coverage cells), all disposition counts, chronological splits, embargo, labels, source/input hashes, and forecast-only output restrictions.
- R05 model denominator is train 17,676; validation 3,956; forecast 3,866. Forecast labels remain null.
- Built `lumo-c6-f3-r05:20261107-r01` offline from the locally inspected Qlib base image `sha256:7fa0f70380cd7d9e1a87c6b4259206d57c49962045a88c9b17ec6236fa84e28d`, using `--pull=false --network=none`. Final image ID: `sha256:6fa3bb84509a2f3c32c55db685eb9d029aebabac66a5558557f2446c9963b1a1` (`linux/amd64`). The Dockerfile uses the local alias `lumo-c6-f3-base:20261107`, which was tagged from that inspected ID.
- No provider/network access, production connection, trading output, or container execution against the data bundle occurred in this implementation step.

## Targeted test evidence

Final targeted command ran the R05 runner and adapter suites from a staging root with bytecode/cache disabled and an isolated pytest basetemp. Result: **17 passed in 5.85s**, exit code 0.

Final test log SHA-256: `D8E3B494A06D78371EC655BA046DBA3E8A30AE53F4CCD7B76D34E5C43CC746F0`. Offline Docker build log SHA-256: `3B53D698C6E40D506ADEE84E8B36A7C1AB47C87C49B780B1DE5AF2E7A519AC11`. The final test and build logs, plus the corrected preflight log, are retained under `lab_tmp/c6_f3_r05_runner_20261107/evidence/`.

The first R05 runner test draft had 5 failures and 5 passes because it copied tests for Qlib provider-writer/symbol helpers that exist in the old image entrypoint, not the R05 validator wrapper. Those mismatched tests were replaced with R05 contract/date/run-id checks; the final 17-test suite then passed. An earlier R05 preflight draft also failed on one coverage schema expectation for `not_in_provider_snapshot`; the validator expectation was corrected to the R05 coverage schema, and direct full-bundle preflight subsequently passed: `R05_PREFLIGHT_OK rows=25498 sessions=261 splits={'forecast':3866,'train':17676,'validation':3956}`. The earlier failure record remains in the staging log `r05-entrypoint-preflight-r02.log` and was not represented as a pass.

## Source hashes

- `research/c6_f3_baostock_r05_container_entrypoint.py`: `376D42ADD8C5B9AAF7C1689307575A668837AE7B5CC3507C7324E94F7790CB65`
- `research/c6_f3_baostock_r05_linux_runner.py`: `02247E7630F3C8C5C85449CD07B89C5F5D3892E2D57137815EE508521A60EBCA`
- `research/Dockerfile.c6-f3-baostock-r05`: `AF734D2E6A84D9007C4CE80F20F67691EC45390D6BFC493D00543EED49555AF6`
- `tests/test_c6_f3_baostock_r05_runner.py`: `50750E14F63FDF88259E23AE9C8A4DB1B278F313C356BF5FB1AD008E7798EB6D`
- `tests/test_c6_f3_baostock_r05_qlib_adapter.py`: `9BB80142179C7919D20C11F3F4A55FE0BB9C558975E96E17BE750D3E0C008220`
- Existing adapter dependency `research/c6_f3_baostock_r05_qlib_adapter.py`: `76ED3D69A11FAEA965C2C192CB7C1884ACC7D5CC9DC0D5F86B204E5470232B48`

## Retained input evidence

- R05 model-input rows SHA-256: `63c8f6ba7581ac38cdd5ea05a47c293e5b0da2f466cfb52541f439f4640d0e57`
- R05 coverage SHA-256: `ac25573fb16749bf5c43d3fe820d6a1f6326fb3ac5e0adb0a10e4231016fc0e5`
- R05 manifest SHA-256: `012a23f72fb94c0714e04d0ad7452eff876d5d184c21fc59578eed294b1ebad7`
- R05 preparation receipt SHA-256: `0ef04b7dff6612f44880679085921937260440e004ff19de9e3b5815ac271797`

## Next gate

1. Independent static review of the final runner, entrypoint, Dockerfile, and test manifest.
2. Freeze the exact source, input, and image hashes and create a new one-use approval request. Any edit invalidates that request.
3. Obtain the authorized signer’s signature; do not reuse a signature for a previous image/run ID.
4. Execute only the approved offline, non-root, read-only-input Docker run; retain the full stdout/stderr, result receipt, exit code, image ID, and source/input hashes.
5. Review the result against all 3,866 forecast rows and keep F3’s rights/PIT/effect caveats explicit.