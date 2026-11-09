# F3 AlphaDojo refresh and reconciliation — 2026-11-05

## Purpose and boundary

This is an append-only refresh check for the exploratory AlphaDojo market-data sample. It does not admit the feed to the trusted resolver, establish rights or point-in-time eligibility, or confirm forecast effect. No production database or service was used.

## Pinned download

- Repository: `AlphaDojo/dojo_stock_kline`
- Repository revision: `f54da7a58ac6964cba6c8ee70a08a16772ddfcca`
- Revision last modified: `2026-11-04T22:33:13Z`
- Dataset-card license label: `apache-2.0`; this is a repository metadata label, not independent proof of upstream market-data rights or this project's use rights.
- Downloaded bytes: `332671792`
- Downloaded SHA-256: `7e0ad30e2aa9084bafe6d491cae6e27145e2f0b2239a5adcdc9b1ec37847e1f5`
- File: `lab_tmp/c6_public_data_intake_20261104/external/huggingface_alphadojo_kline_refresh_20261105/data.parquet`
- Supplemental remote revision receipt: `lab_tmp/c6_public_data_intake_20261104/external/huggingface_alphadojo_kline_refresh_20261105/remote_revision_receipt.json`
- Download receipt: `lab_tmp/c6_public_data_intake_20261104/external/huggingface_alphadojo_kline_refresh_20261105/source_receipt.json`

The prior file was preserved unchanged: 333,092,018 bytes, SHA-256 `56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e`. The refreshed Parquet footer reports 9,425,687 rows in 9 row groups; the preserved copy reports 9,412,442 rows. Both report bar dates from 2025-01-02 through 2026-11-04. This repository's card currently describes cross-market US/CN/HK daily bars and exposes OHLCV, cumulative adjustment factors, and dividend/split flags; its lineage and point-in-time publication/knowledge times are not established here.

## Bounded refresh comparison

`audit_baostock_alphadojo_overlap_r06.py` scanned only `symbol` and `bar_time` from each Parquet file using 32,768-row Arrow batches. It did not load the full tables into memory. The scan found a net increase of 13,245 rows and 3 symbols. Per-date row-count deltas were: 2026-10-23 `+1`, 2026-10-26 `+1`, 2026-10-27 `+1`, 2026-10-29 `+1`, 2026-10-30 `+11`, 2026-11-03 `+4,778`, and 2026-11-04 `+8,452`.

The rerun against the same BaoStock sample compared 43,407 matching security-session keys, with no duplicate AlphaDojo overlap keys. Results are materially unchanged from r05:

- AlphaDojo close versus BaoStock raw close: median absolute relative error `0.4698%`; p95 `29.5654%`; only `36,743 / 43,407` keys were within 5%.
- Adjacent common-date close-return sign agreement: `43,246 / 43,294` (`99.889%`).
- `change_p` and BaoStock `pctChg` are nearly numerically identical on most common keys, but their semantics and source independence are unverified.
- BaoStock has `3,975` active security-session rows without an AlphaDojo match in this comparison.

The high return agreement alongside large close-level price-scale differences and near-identical change fields is a lineage/adjustment warning. It is not proof of an independent second source or an authoritative adjustment mapping. The newly refreshed 2026-11-04 rows cannot be compared to this BaoStock sample because the BaoStock bars stop at 2026-11-03.

## Acceptance status

- Data rights / upstream lineage: `not_confirmed`.
- Complete historical point-in-time universe and source knowledge times: `not_proven`.
- Price-adjustment and corporate-action semantics: `not_confirmed`.
- F3 trusted-source admission: `not_accepted`.
- Contemporaneous Lumo forecast cohort / mature target labels: still absent.
- F4 genuine prospective forecast effect: `not_confirmed`.
- Overall C6: `not_accepted`.

No acceptance threshold or test denominator was changed. This refresh is exploratory evidence only and must remain outside the trusted resolver.

## Reproduction artifacts

- Incremental audit JSON: `lab_tmp/c6_public_data_intake_20261104/external/huggingface_alphadojo_kline_refresh_20261105/incremental_audit.json`
  - SHA-256: `2806970B9C246907DDA5D4AB11AA36DBBE35E86643EF2F5DB4A80954DFE1F219`
- Overlap audit JSON: `lab_tmp/c6_public_data_intake_20261104/audit/baostock-alphadojo-overlap-r06.json`
- Audit script: `lab_tmp/c6_public_data_intake_20261104/audit/audit_baostock_alphadojo_overlap_r06.py`
- Dataset card: <https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline>
- Pinned repository revision: <https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline/tree/f54da7a58ac6964cba6c8ee70a08a16772ddfcca>