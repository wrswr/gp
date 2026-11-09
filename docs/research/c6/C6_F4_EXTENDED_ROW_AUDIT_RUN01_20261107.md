# C6 F4 extended retrospective row audit — run 01

Date: 2026-11-07

## Result

An independent streaming audit passed for the frozen extended Qlib/P3 retrospective output's row integrity, per-horizon denominator, and mean daily Spearman Rank IC. The result remains exploratory historical replay; it is not a contemporaneous Lumo forecast evaluation and does not change F4 from `not_confirmed`.

The audit read the 19,247,412-byte gzip JSONL incrementally. Peak retained application data was one cross-section (300 rows) plus counters, rather than the full 560,700-row stream. It verified the report SHA-256, the full row-stream SHA-256, the single schema header, sorted unique `(horizon,date,instrument)` keys, 623 dates × 300 requested rows per horizon, and 560,700 total rows.

| Horizon | Requested | Scored | Missing/unscorable | Recomputed Qlib mean daily Rank IC | Recomputed P3 retrospective replay mean daily Rank IC |
|---:|---:|---:|---:|---:|---:|
| 1 session | 186,900 | 185,972 | 928 | 0.05328452889186452 | -0.02646253065650483 |
| 2 sessions | 186,900 | 185,972 | 928 | 0.04090035365416538 | -0.02172937360630071 |
| 3 sessions | 186,900 | 185,972 | 928 | 0.03341496089758175 | -0.02057963302546177 |

All six independently recomputed means match the frozen report within `1e-12`. This pass did not independently recalculate bootstrap confidence intervals, MAE/RMSE, or directional accuracy.

## Frozen inputs and audit code

- Run: `f8520980-610f-4c65-9582-c899c0d85783`
- Frozen run report SHA-256: `69d74f784ea0ae5e5b18a8e7358bb39e75433479829f906c05f6f8d9bd7af1f9`
- Frozen row stream SHA-256: `48bb3bd81db9997f5223c26a6de0bf06e78ec77bc41eafa454ef1e4b5fc24c34`
- Independent streaming auditor: `lab_tmp/c6_f4_extended_independent_review_run01/audit_extended_rows.py`
- Auditor SHA-256: `B79CD68187C44FBF0A21D07409C1DD63A422AB50FD0F2F58C60AA33CB9653786`
- Successful output log: `lab_tmp/c6_f4_extended_independent_review_run01/audit-r02.log`
- Successful output log SHA-256: `FFA5CD4129F9FEF9EDFEFBAF2BADF50479F06427EAF77C7A53E61827A9537A2B`
- First audit attempt was retained at `lab_tmp/c6_f4_extended_independent_review_run01/audit.log`; it stopped on an overly narrow allowlist for explicit missing-row status codes before completing metric checks. After reading the actual row-status contract, the auditor was corrected and the full stream was rerun. Failed-attempt log SHA-256: `461811A4599B921490B94867295AA44F443DFFA32708CD845BBED2DF8414FC9B`.

## Acceptance boundary and remaining evidence

This audit establishes the frozen output's selected integrity and Rank IC calculations only. It does not authenticate the upstream dataset license, the historical PIT universe, provider publication/knowledge-time, corporate-action/revision lineage, or contemporaneous archived Lumo predictions. It also does not establish live forecast effectiveness. The extended report itself labels the run `exploratory_retrospective_not_formal_acceptance`; retain that status. F3 remains `not_accepted`; F4 remains `not_confirmed`.

No source dataset, report, product summary, or container was modified. No training, provider call, collector, forecast, production access, or test suite was run.
