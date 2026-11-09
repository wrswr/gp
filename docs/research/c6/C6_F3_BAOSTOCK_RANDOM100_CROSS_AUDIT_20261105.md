# C6 F3 BaoStock 100-security cross-audit — 2026-11-05

## Result

The existing BaoStock research sample passed internal byte-hash, receipt/schema, row-count, positive-close/factor, duplicate-key and cross-table audit checks. This is a **local data-integrity pass only**. It does not establish source-use rights, point-in-time correctness, full-market representativeness, forecast accuracy, or C6 acceptance.

## Frozen inputs and exact observed denominator

- Sample: 100 securities selected deterministically from the provider-returned 2026-10-30 date snapshot, seed `c6-internal-research-2026-10`; selected-code SHA-256 `53e4c2c20337a1678e9069189c9008b313fccb8607d80d44a460de793600f771`.
- Daily OHLC bundle: 2024-11-04 through 2026-11-03; 100 bar files, **47,439 rows**, 485 distinct observed sessions. Per-code rows ranged **55–485**; **5 codes** had fewer rows than the observed session set.
- Adjustment factors: 100 files, **194 rows**.
- Supplemental dividend events: **262 rows**.
- Duplicate bar keys: 0. Duplicate factor keys: 0. Invalid/nonpositive closes: 0. Invalid factor values: 0.
- Factor/dividend dates overlapped: 183; factor dates without dividend rows: **11**; dividend dates without factor rows: 0. These are disclosed differences, not a verdict that either endpoint is complete.

Input manifest SHA-256 values:

- History manifest: `48cc101f813ad947de21b5a2baeaab78986baceb314eefffb79de59bf925cd5c`
- Dividend manifest: `010f935d0ed0a7efecd3d13da7e6ee22062fa05f8338edc658fc25760c7f998a`

## Audit implementation and receipt

The audit streamed each gzip CSV one file at a time and verified its receipt sidecar, SHA-256, byte count, header, and row count before checking fields and keys. It did not materialize the complete dataset in memory, access an application database, contact a provider, train a model, or calculate forecast accuracy.

- Audit script: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audit_baostock_history_bundle.py`, SHA-256 `b1d4ef87857da81c8f03b6bec5ae6a48a98119ac5167c9e3af128cbf5df511fe`.
- Receipt: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/history-cross-audit-goal-continuation-20261105.json`, SHA-256 `2f50942c326e4dd18547100b4b9e814461e6930393af038084b48f5622400607`.
- Result: `pass_internal_hash_schema_and_cross_table_checks`.

## Acceptance limits

This sample was selected from a 2026-10-30 provider snapshot and is therefore survivorship-conditioned for historical analysis. It is not a historical point-in-time universe. The collector has no provider publication/knowledge-time revision history. Data-use rights are not independently confirmed. The 5 incomplete per-security price histories and 11 factor/dividend date differences remain visible and must not be imputed away. No contemporaneous Lumo forecasts were joined; no prediction metric or accuracy claim was produced. Accordingly, the package is suitable only for isolated parser, schema, hashing, and missing-data handling tests. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.

Provider documentation and request rules consulted: [BaoStock Python API guide](https://www.baostock.com/mainContent?file=pythonAPI.md) and [BaoStock access rules](https://www.baostock.com/blacklist). The access-rule page states the published request/concurrency limits; it does not itself establish data redistribution rights for this project.

