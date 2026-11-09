# C6 F3 R05 audit attempts retained — run 46 (2026-11-07)

These are the failed audit outcomes encountered while adapting local auditors to the actual R05 package. Input package bytes were not changed by these attempts.

| Attempt | Result | Diagnosis and correction |
|---|---|---|
| Prepared-bundle audit 1 | `AUDIT_STOPPED:security master receipt schema/fields invalid` | Auditor accepted only receipt-v1, while R05 security master has a hash-valid receipt-v2 with `output_fields`. Added v2 support for an untransformed source master and continued to reject unreviewed transforms. |
| Prepared-bundle audit 2 | `AUDIT_STOPPED:selected symbol source receipts do not match` | Auditor incorrectly required every raw bar artifact (5,252 symbols) to equal the prepared 100-symbol sample. Changed it to require all selected symbols while allowing unused raw extras; each prepared row still must bind to the selected source receipt. |
| History cross-audit 1 | `AUDIT_FAIL: dividend manifest changed after its audit` | The history auditor was hard-bound to the Nov 4 dividend audit, not the R05 manifest. Added an explicit hash-bound `--dividend-audit` input and exact date/year-scope checks. |

After those corrections, the prepared audit passed as `prepared-r05-independent-audit-20261107-run03.json`; the dividend audit passed as `dividend-r05-independent-audit-20261107-run01.json`; and the history cross-audit passed as `history-r05-independent-audit-20261107-run02.json`. The full closeout and current source/data hashes are in `C6_F3_R05_AUDIT_CLOSEOUT_RUN46_20261107.md`.

