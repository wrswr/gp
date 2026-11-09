# C6 F3 BaoStock / AlphaDojo close overlap audit — 2026-11-05

## Verdict

The two downloaded datasets cover all 100 sampled symbols, but their daily close values do **not** agree consistently enough to select either feed or infer an adjustment rule. This is a diagnostic only. It does not establish source-use rights, point-in-time (PIT) eligibility, full-universe completeness, or forecast effectiveness. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.

## Inputs and bounded method

- BaoStock: the existing receipt-verified random-100 research bundle; 47,439 source rows and 47,382 active, unique security-session keys. Manifest SHA-256: `48cc101f813ad947de21b5a2baeaab78986baceb314eefffb79de59bf925cd5c`.
- AlphaDojo: `lab_tmp/c6_public_data_intake_20261104/external/huggingface_alphadojo_kline/data.parquet`; 333,092,018 bytes; SHA-256 `56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e`.
- The script verified the full Parquet hash, then scanned in 32,768-row Arrow batches and converted only rows for the 100 selected symbols to Python objects. It did not load the full Parquet into memory, connect to a provider, access an application database, or run a forecast/model.
- Exact-identity join used normalized symbol plus calendar date. All 100 BaoStock symbols have AlphaDojo daily rows; 43,507 AlphaDojo selected-symbol sessions were observed, 43,407 exact daily keys overlapped, and 3,975 BaoStock active keys had no exact AlphaDojo match. There were no duplicate matched AlphaDojo keys. The sources cover 443 distinct matched dates.

## Close comparison (43,407 exact symbol/date keys)

Absolute relative error versus BaoStock's raw close:

| AlphaDojo interpretation | Median | 95th percentile | Maximum | Within 0.1% | Within 1% | Within 5% |
|---|---:|---:|---:|---:|---:|---:|
| `close` as stored | 0.4698% | 29.5654% | 56.7269% | 18,094 | 25,990 | 36,743 |
| `close / adj_factor_cum` | 60.7192% | 93.0320% | 99.4570% | 498 | 1,474 | 4,465 |
| `close * adj_factor_cum` | 126.6740% | 1,211.6454% | 18,317.4153% | 716 | 1,915 | 5,354 |

The raw-close median looks close, but its large tail and only 84.65% of observations within 5% show material divergence. The two simple factor transformations are much worse. We therefore do not infer what AlphaDojo's cumulative adjustment factor means, normalize one feed to the other, or designate a canonical price series. BaoStock is not asserted to be ground truth.

## Reproducibility and iteration history

- Audit script at the r02 iteration: `lab_tmp/c6_public_data_intake_20261104/audit/audit_baostock_alphadojo_overlap.py`, SHA-256 `EB2D5685AFB4C7D7546BEB2CE988D53BCD63D1D3F02E560D4D7AFEBC5D061D6C`. The final r05 script hash is recorded in the supplemental section below.
- Final aggregate receipt r02: `lab_tmp/c6_public_data_intake_20261104/audit/baostock-alphadojo-overlap-r02.json`, SHA-256 `C8A1F1040497B00BD8BC4426A9CB26315E458C871BEE5810EFE5ACBB528423B2`.
- Run log r02 SHA-256: `125850EE6631F70DC6F293F593F494F40B211CA2E121838FA06809A6155489C5`; script exit code 0; elapsed 4 seconds.
- r01 output/log were retained, not overwritten. Review found its `overlap_sessions` label counted AlphaDojo selected-symbol sessions before joining to BaoStock. r02 corrects this by reporting selected-symbol sessions and exact matched-session count separately. The price-error aggregates were unchanged.
- The first PowerShell preflight expression had an argument-binding error; the Python script's exclusive-create output still prevented overwriting. The corrected r02 preflight succeeded before execution.

## Acceptance boundary and next gate

This result is useful for parser, reconciliation, and missing-coverage diagnostics. It is **not** a clean F3 source acceptance, a test of Lumo's prediction accuracy, or evidence for the 252-session confirmation. Before either public feed can enter a trusted forecast resolver, the project still needs a documented data-use basis, provider-grounded price/adjustment semantics, PIT membership and knowledge-time lineage, and declared coverage for inactive/delisted securities and corporate actions. Keep both inputs isolated from product/effect scoring until those gates pass.

## r05 supplemental daily-return and per-security scale checks

To distinguish price-level scaling from daily movement disagreement, the same frozen inputs were re-scanned in bounded Arrow batches. This remains exploratory and neither feed is ground truth.

- From the two `close` series, **43,294** observations on adjacent dates common to the sample produced a median absolute daily-return difference of **0 percentage points** and a 95th percentile of `2.22e-14` percentage points; return signs agreed for **43,246/43,294 (99.889%)**. This means most overlapping daily movements are nearly identical, even though close levels diverge on a substantial tail.
- The publisher fields `AlphaDojo.change_p` and `BaoStock.pctChg`, compared as stored over 43,407 exact keys, differ by a median of **0.00002394 percentage points** and p95 **0.00004756 percentage points**, but have a maximum discrepancy of **419.4628 percentage points**. The field semantics and provider independence are unknown; this near-identity is not independent corroboration and may reflect shared upstream data or a derived field.
- Per-security median `AlphaDojo close / BaoStock close` ratios range **0.6714–1.0000**, with median **0.9920** across 100 securities. The per-security p95 ratio deviation is within 1% for 49 securities and within 5% for 83. This is consistent with a mostly stable scale difference for many series, but not all; it does not prove a particular adjustment basis or event history.
- These checks supersede no source facts and do not pick a feed or transform. The 3,975 unmatched BaoStock sessions, rights, PIT membership, knowledge time, and corporate-action completeness remain open.

r05 script SHA-256 `3B07FB2508B2A19AE4FCF2268E890A05CA9F7FD06E2094E10B6D49252871D6E0`; r05 aggregate receipt SHA-256 `90A3AF2F6FA46DA23EADC773F801CB6524BE0A1D59DC21C2BB6A26E092D128D9`; log SHA-256 `7B1F2FDD5DE176BE6A996D4EF823BBB378E6B55A7EE96CB8AFCBD02838916868`. Exit code 0; elapsed 4.7 s. r03/r04 and all earlier iterations remain retained. The current [Hugging Face dataset card](https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline) labels the repository `apache-2.0`, but still does not identify the underlying provider or prove rights to redistribute its feed.
