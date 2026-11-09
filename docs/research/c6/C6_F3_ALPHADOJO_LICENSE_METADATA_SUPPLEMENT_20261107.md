# C6 F3 AlphaDojo license metadata and provenance supplement — 2026-11-07

## Finding

The public Hugging Face card for `AlphaDojo/dojo_stock_kline` currently labels the dataset repository `apache-2.0`, describes a market-wide daily OHLCV Parquet file with cumulative adjustment-factor and dividend/split fields, and shows 9,472,780 rows / 335 MB. This is a repository/card declaration, not independent proof that AlphaDojo has authority to grant rights in every underlying exchange/provider record, nor evidence of each row's original provider, publication time, correction history, or point-in-time universe membership.

The local downloaded artifact was rechecked read-only: 333,092,018 bytes; SHA-256 `56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e`. The existing bounded cross-source audit remains applicable: 43,407 exact security/date joins against the selected BaoStock sample, material close divergence on the tail, unknown factor semantics, no independent feed corroboration, and no authoritative publication/knowledge-time lineage. The two feeds are not promoted or spliced.

## Decision

The dataset remains useful for parser, schema, memory-bounded scan, and exploratory Qlib plumbing tests. The card's Apache-2.0 tag does not close the project's upstream source-use/redistribution, PIT-completeness, publication-time, instrument-identity, or complete corporate-action/revision gates. Do not admit it to the trusted forecast resolver or use it for a real-effect claim. Keep F3 `not_accepted` and F4 `not_confirmed`.

## Source record

- Dataset card: https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline (reviewed 2026-11-07).
- Local data artifact: `lab_tmp/c6_public_data_intake_20261104/external/huggingface_alphadojo_kline/data.parquet`.
- Existing cross-source evidence: `C6_F3_BAOSTOCK_ALPHADOJO_OVERLAP_AUDIT_20261105.md`.
- No download, provider request, application DB read, source code change, or production action occurred during this review.