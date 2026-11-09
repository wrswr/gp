# F3 Qlib public dataset license evidence — 2026-11-03

## Finding

The downloaded `joshuaxql/qlib_data` archive remains useful for isolated format, parser, and data-shape tests. Its archive integrity and Qlib reader smoke are documented separately. This review found a declared license label on the hosting dataset page, but it does **not** establish that the underlying market data may be redistributed, admitted as a product source, or used as authoritative point-in-time evidence.

## Evidence checked

- The Hugging Face dataset page for [`joshuaxql/qlib_data`](https://huggingface.co/datasets/joshuaxql/qlib_data) displays the dataset license metadata as `mit`; its dataset card says the Chinese stock data source is Tushare and describes daily bars, calendar, historical universe, industry, stock basics, and financial data. The local downloaded archive and publisher manifest are recorded in `lab_tmp/c6_public_data_intake_20261103/hf-qlibdata-candidate/integrity-audit-01/audit.json`.
- Tushare's [current data service agreement](https://tushare.pro/document/1?doc_id=405) describes the service license as personal, non-transferable, non-commercial, revocable, time-limited, and for personal viewing (section II, item 5); it also says users must protect their account/Token and use official or authorized acquisition channels (section II, items 1, 4, 6).
- Tushare's [FAQ](https://tushare.pro/document/2?doc_id=122) says that publicly released websites or papers using Tushare data should attribute “数据来源：Tushare数据” (FAQ item 9).

## Acceptance interpretation

The hosting page's `MIT` metadata is a declaration by the dataset publisher; it does not by itself prove that the publisher had authority to relicense underlying Tushare-derived market data. This review did not find a source-specific written grant from Tushare covering this archive, third-party redistribution, or the intended project use. Therefore:

- `redistribution_rights`: `not_confirmed`
- `publisher_authority_to_relicense_underlying_data`: `not_confirmed`
- `product_source_admission`: `not_accepted`
- `F3 data-source acceptance`: `not_accepted`
- `F4 true forecast effect`: `not_confirmed`

Keep the archive quarantined for isolated engineering tests. Do not copy it into production inputs or use its apparent MIT label as sufficient authorization. A stronger acceptance path needs a written, source-specific permission statement covering the data provenance, retention, internal research/evaluation, and any redistribution or product use being considered, plus separate verification of PIT membership and feature availability semantics. This note is an engineering evidence record, not a legal determination.

## Scope limit

The public archive's manifest/hash audit and 5-symbol Qlib reader smoke prove integrity against the publisher's manifest and reader compatibility only. They do not authenticate the publisher's rights, establish that historical universe membership is complete/as-of-correct, validate corporate-action knowledge times, establish feature availability times, supply contemporaneous Lumo forecast snapshots, or start the required 252-session confirmation period.
