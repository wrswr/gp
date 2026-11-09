# C6 F3 runner evidence UI refresh — run 60

Date: 2026-11-07 (Asia/Shanghai)

## Scope

Expose the already executed R05 offline Qlib runner evidence in the read-only F3 aggregate API and C6 research page. This change reports runner execution and exact artifact identity only. It does not grant source admission, forecast-effect confirmation, or trading capability.

## Integrity correction

During the first live API check, the `result.json` digest in the aggregate summary did not match the actual run-59 artifact. The run-59 closeout report had the correct digest; the aggregate JSON contained a transcription error and the first reader implementation checked only the digest format and evidence cross-reference. The summary was corrected to the exact artifact digest, and the reader now pins both the result and launcher-receipt hashes. Regression tests reject changed result or receipt hashes. The earlier failed test attempt is retained below.

## Verification

- Initial targeted test attempt: 10 passed, 1 failed because a static assertion expected an obsolete standalone CSS selector. Log SHA-256: `faee8750671a73e36be2b60ada23bf8b77df89988a47fe7feaf6ddd17740333b`.
- Intermediate selector correction: 11 passed. Log SHA-256: `635dbbd64ee53159e5526df065a74511243ea5cb491a9f41fce8a20045927ed6`.
- Final hash-pinned targeted suite: **13 passed**, exit code 0. Log SHA-256: `3b0d360d76927e7241ba4beebb8111363c35f23862759ce564e03202413976e7`.
- API `GET /api/c6/f3-evidence-summary`: HTTP 200; runner `execution_verified`; Qlib `0.9.7`; 3,866/3,866 forecast rows; result digest matches the on-disk run artifact; summary digest matches the on-disk JSON.
- Page `GET /research/c6`: HTTP 200 and contains the runner evidence section.
- Rebuilt and force-recreated only Compose service `lumo-trade`. Container is healthy at `127.0.0.1:7070`. Natapp was left untouched; Compose keeps `runtime` as the persistent data bind.

## Current hashes

| File | SHA-256 |
|---|---|
| `analysis/c6_f3_evidence_summary.py` | `8046c6945c5cf6027cff55534d6f2ae70187638313b55257a3aa80c241f6a71b` |
| `data_store/c6_f3_evidence_summary.json` | `7fcd03abe6d7a51e8d042ac5d677af96ab72c9f9c8103242417c1305df844aca` |
| `tests/test_c6_f3_evidence_summary.py` | `e9a915642c3a6e75ec623a6176dc02e600b8d65e549fd55542b64a481270f22b` |
| `webui/templates/c6_research.html` | `0e195b49fc08b7b31449fc8c8690679e3b7bc001381da323acafd6c77c168202` |
| run-59 `result.json` | `cf513889711a2b2af4e42827ab58adfd8aa5ceafaad7f2c2a0e547b84437d3bd` |
| run-59 `launcher_receipt.json` | `6550e4a8bfe2014511d8a8b6fd60982e1472fd628b7f084f835ad631c9fd5cef` |

## Acceptance boundary

The runner execution/integrity step remains verified for the selected R05 exploratory scope. F3 remains `not_accepted`; data-use rights remain `not_independently_confirmed`; point-in-time and publication/knowledge-time evidence remain `not_proven`; corporate-action lineage remains incomplete; F4 remains `not_confirmed`. No raw market data was added to the image or API, and no production service, provider, order, or trade was used.
