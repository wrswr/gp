# C6 F3 R05 Runner Approval-Binding Fix — 2026-11-07

## Status

The R05 runner, test, and this report are merged into `E:\lumo-trade`. Targeted development-tree tests pass **19/19**. The full signed one-use Linux Docker run has not been executed; F3 remains **not accepted**. The second independent review of the fix is still pending.

## Review finding and correction

The first independent review found a blocking defect that the initial 17 passing tests missed: R05's manifest does not contain `transform_script_sha256`, but approval preparation/execution indexed that absent field. This would have prevented approval creation. The runner now derives `adapter_sha256` from the actual `research/c6_f3_baostock_r05_qlib_adapter.py` digest in the frozen `SOURCE_PATHS` map, validates that digest format, includes the source map in the signed payload, and rechecks the adapter digest during execution. Tests now exercise approval payload creation with a manifest lacking that field, reject an altered adapter binding before signature/container execution, and confirm the valid binding proceeds to the next image-ID gate.

The runner also rechecks symlink-free approval/run/CID parent paths immediately before output/CID use. This narrows the path substitution risk noted during independent review.

## Final test evidence

Command: run the R05 runner and adapter tests against the actual merged `E:\lumo-trade` tree, with Python bytecode and pytest cache disabled and pytest basetemp on `D:`.

Result: **19 passed in 6.75s**, exit code 0.

Log SHA-256: `E0CFE27AE1496F8E78F142A42381EA462996E7BC7377B9B553D344FF8DD125F1`.

The previous 17/17 run remains recorded in RUN01. It passed its then-current tests but did not cover approval creation/execution; do not treat it as approval-gate validation. The independent review identified the missing case, which is covered in this 19-test run.

## Frozen dependencies

- Image ID: `sha256:6fa3bb84509a2f3c32c55db685eb9d029aebabac66a5558557f2446c9963b1a1` (`linux/amd64`), built offline with `--pull=false --network=none`.
- R05 rows, coverage, manifest, and receipt hashes remain exactly as recorded in RUN01; no input files changed.
- F3 remains plumbing-only: data rights are not independently confirmed, point-in-time completeness is not proven, corporate action history is incomplete, and predictive effect is not confirmed.

## Current merged source hashes

- `research/c6_f3_baostock_r05_container_entrypoint.py`: `376D42ADD8C5B9AAF7C1689307575A668837AE7B5CC3507C7324E94F7790CB65`
- `research/c6_f3_baostock_r05_linux_runner.py`: `0CA87AEF5CD2A1F06D8059FCE0549E39CE9C4E4A4FA9B01E93C8E2F42B9B0117`
- `research/Dockerfile.c6-f3-baostock-r05`: `AF734D2E6A84D9007C4CE80F20F67691EC45390D6BFC493D00543EED49555AF6`
- `research/c6_f3_baostock_r05_qlib_adapter.py`: `76ED3D69A11FAEA965C2C192CB7C1884ACC7D5CC9DC0D5F86B204E5470232B48`
- `tests/test_c6_f3_baostock_r05_runner.py`: `323BDFFC9B1EB432ECC8B1A3819FA35089831781403E443B236F89B253A6DA6F`
- `tests/test_c6_f3_baostock_r05_qlib_adapter.py`: `9BB80142179C7919D20C11F3F4A55FE0BB9C558975E96E17BE750D3E0C008220`

## Next gate

1. Complete the second independent review on the current hashes.
2. Freeze the source/input/image hashes and create a new one-use approval request. Any edit invalidates the request; do not reuse older signatures.
3. Obtain the authorized signer signature, then execute only the approved offline, non-root Docker run. Preserve all logs and the 3,866 forecast-row denominator.
4. Review the container receipt. Keep F3 rights/PIT/effect claims unconfirmed even if the plumbing run passes.