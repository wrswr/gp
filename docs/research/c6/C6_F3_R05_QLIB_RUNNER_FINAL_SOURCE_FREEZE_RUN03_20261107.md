# C6 F3 R05 Final Development-Tree Verification — 2026-11-07

## Current result

- R05 Qlib runner and its tests are in `E:\lumo-trade`.
- Final tests executed against the development tree: **19 passed in 8.60s**, exit code 0.
- Independent read-only review of the current approval-binding fix found no blocker and considers it safe to prepare a fresh one-use approval. The reviewer confirmed the adapter hash is taken from the frozen source hash map, checked at request creation and execution, and the earlier missing-manifest-field bug is resolved.
- The complete signed one-use Docker data run has **not** happened. F3 remains **not accepted** until that approved run completes and its receipt is reviewed.

## Final test log

`lab_tmp/c6_f3_r05_runner_20261107/evidence/r05-dev-tree-approval-fix-20261107.log`

SHA-256: `F733E99A25F433B8295D5B327DD1D51171E7169B8F58B59E202F34549FE18A0C`.

This log was produced by running the tests in the actual `E:\lumo-trade` project tree, not the D: staging copy. The earlier 17-pass result is superseded; its approval-path gap was found by independent review, fixed, and covered by two new tests.

## Independent review disposition

The review's blocking finding was that the R05 manifest does not contain `transform_script_sha256`. The runner now binds `adapter_sha256` to the pinned source entry `research/c6_f3_baostock_r05_qlib_adapter.py`; execution recomputes and compares it before image/signature/container checks. The approval-request test proves the R05 manifest can omit that field and the generated payload still binds the exact adapter source hash. The execution test rejects an altered adapter hash before signature or image execution, then confirms the correct hash reaches the next image-ID gate.

Approval/run parent paths are rechecked for symlinks immediately before use. This is a check-then-use check, not an `openat`/directory-FD pin; the independent reviewer found no blocking issue and recommended a direct symlink regression test as optional additional evidence.

## Frozen source and image identity

- `research/c6_f3_baostock_r05_container_entrypoint.py`: `376D42ADD8C5B9AAF7C1689307575A668837AE7B5CC3507C7324E94F7790CB65`
- `research/c6_f3_baostock_r05_linux_runner.py`: `0CA87AEF5CD2A1F06D8059FCE0549E39CE9C4E4A4FA9B01E93C8E2F42B9B0117`
- `research/Dockerfile.c6-f3-baostock-r05`: `AF734D2E6A84D9007C4CE80F20F67691EC45390D6BFC493D00543EED49555AF6`
- `research/c6_f3_baostock_r05_qlib_adapter.py`: `76ED3D69A11FAEA965C2C192CB7C1884ACC7D5CC9DC0D5F86B204E5470232B48`
- `tests/test_c6_f3_baostock_r05_runner.py`: `323BDFFC9B1EB432ECC8B1A3819FA35089831781403E443B236F89B253A6DA6F`
- `tests/test_c6_f3_baostock_r05_qlib_adapter.py`: `9BB80142179C7919D20C11F3F4A55FE0BB9C558975E96E17BE750D3E0C008220`
- Immutable image ID, `linux/amd64`: `sha256:6fa3bb84509a2f3c32c55db685eb9d029aebabac66a5558557f2446c9963b1a1`
- Offline build log SHA-256: `3B53D698C6E40D506ADEE84E8B36A7C1AB47C87C49B780B1DE5AF2E7A519AC11`

No source/input/image files have changed since the second independent review. Any later edit invalidates the approval hash set and requires a new request and review.

## Remaining gate and evidence limits

A new one-use approval request may now be prepared for this exact source/input/image set. Do not reuse prior run signatures. After the designated signer signs, run only the exact offline, non-root container command encoded in the approval and review its complete 3,866-row forecast result.

Even a successful plumbing run does not establish BaoStock redistribution rights, point-in-time universe completeness, complete corporate actions, or predictive effectiveness. The dataset remains exploratory, selection is not representative, and all those claims remain unconfirmed.