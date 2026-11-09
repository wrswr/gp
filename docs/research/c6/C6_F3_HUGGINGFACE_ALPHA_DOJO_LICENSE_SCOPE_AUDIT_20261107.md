# F3 source and license scope audit: AlphaDojo Hugging Face dataset (2026-11-07)

## Scope and method

Read-only review of the public dataset card and Hugging Face Terms of Service, compared with the already downloaded frozen local release and its existing integrity receipt. No download, collector, container, production service, or test was started by this audit.

## Public source evidence

The current public card for `AlphaDojo/dojo_stock_kline` declares `apache-2.0`. It describes daily OHLCV for US, CN, and HK equities with cumulative adjustment factors and dividend/split flags, and recommends Parquet symbol filtering. The card does not identify the upstream market-data vendor, establish that vendor's redistribution grant, or provide a point-in-time membership and publication-time specification.

Hugging Face's Terms of Service make the uploader responsible for posted content and represent that the uploader owns, controls, or has the right to provide it; downloads are at the user's own risk and subject to terms accompanying the content. This platform-level language does not independently verify the underlying market-data chain for this repository. The declared dataset license is therefore recorded as metadata evidence, not as independently confirmed underlying market-data rights.

Sources checked:

- Dataset card: https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline/blob/main/README.md
- Hugging Face Terms of Service: https://huggingface.co/terms-of-service

## Frozen local artifact and integrity evidence

The existing local audit is `lab_tmp/c6_public_data_intake_20261104/audit/alphadojo-global-key-audit-v3-20261104.json`, SHA-256 `f3ad972904097d9f6c944a86f14d00659b685a126d33d995eb59dd468ee905c3`. It records source release `AlphaDojo/dojo_stock_kline@137241d60b0f55c133a3fbafe51f3af4875fc0b5`, declared card license `Apache-2.0`, and explicitly records:

- `underlying_market_data_rights=not_confirmed`
- `point_in_time_universe=not_proven`
- `product_source_acceptance=not_accepted`
- `use_class=exploratory_data_integrity_only`
- 9,419,442 rows total; 3,071,000 A-share-suffix rows; 7,291 such symbols; 478 dates from 2025-01-02 through 2026-11-04
- 0 duplicate A-share symbol/day keys, but 781,991 zero adjustment-factor rows in that subset, plus OHLC ordering and nonpositive-close anomalies recorded by the audit

The prior Qlib runner receipt `lab_tmp/c6_public_data_intake_20261104/f3-alphadojo-runner/runs/c6-alphadojo-20261104-r03/result.json` is an exploratory API smoke. It is not a source-admission review or a forecast-effect result.

## Decision

F3 remains `not_accepted`. The dataset can support isolated exploratory schema/integrity work only. Do not route it through the trusted evidence resolver or present it as a verified product data source until the upstream rights basis, point-in-time universe/availability lineage, adjustment/action semantics, and outstanding row anomalies are independently reconciled.

F4 remains `not_confirmed`: a historical market-data file and a Qlib replay do not substitute for contemporaneous immutable Lumo forecast/input snapshots and a mature preregistered prospective cohort. No forecast-effect claim is made here.

The intended internal-test-only use does not change these provenance and point-in-time evidence gaps. No data was changed and no test was run.