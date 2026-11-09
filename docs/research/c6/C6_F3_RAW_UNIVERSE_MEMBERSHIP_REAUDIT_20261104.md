# C6 F3: raw universe membership re-audit — 2026-11-04

## Result

The prepared 100-security exploratory bundle was independently cross-checked against the original BaoStock universe snapshot files, one gzip CSV snapshot at a time. All **17 daily snapshots** were hash/size/row-count checked against their source receipts. The audit streamed **126,432 provider rows**, then compared all **1,700 security-session membership claims** in `coverage.jsonl` against the raw snapshot rows: **0 mismatches**. The bundle contains 1,700/1,700 observed bars, 0 missing selected-member bars, and 0 selected rows declared outside the provider snapshot.

This verifies that this prepared sample's membership flags match the retained provider-returned snapshot files. It does **not** establish that those files are point-in-time complete historical universes: the provider snapshots were requested later, source knowledge/publication time is absent, and the snapshot receipt schema v1 omits transform lineage for all 17 derived universe files. Data-use/redistribution rights also remain unconfirmed. Adjustment-factor responses total only 8 rows across 100 files, so corporate-action coverage is not established. F3 remains `not_accepted`; F4 forecast effect remains `not_confirmed`; no forecast accuracy was calculated.

BaoStock collection uses `bs.login()` without an API token; see the [BaoStock Python API login example](https://github.com/baostock/baostock/blob/master/docs/pythonAPI.md). This is only an authentication detail and does not establish data-use or redistribution rights. The audit is local and read-only; it makes no network requests and admits no data into the product resolver.

The [official BaoStock access-rule page](https://www.baostock.com/blacklist) states a 50,000-request daily ceiling and prohibits concurrent API connections. The collector's configured hard cap is 45,000 requests/day and it serializes requests, which addresses the documented access guard only. The official API/access pages reviewed here do not provide an explicit reuse/redistribution grant. The locally pinned CNEquity source-policy mirror likewise records BaoStock personal use, caching, redistribution, and legal status as `unknown`; its Apache-2.0 license covers software, not the downloaded provider data. Therefore the existing `source_rights_status=not_independently_confirmed` is retained.

## Reproducible evidence

- Source manifest: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/2026-10-01_2026-10-31-random10-seed-c6r1/manifest.jsonl`
- Source manifest SHA-256: `284c7473f40f753701bc316992e47ed949130c104736df13fa7e1ee9943eae2b`
- Prepared bundle: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/bundle-random100-2026-10-30-seed-c6-internal-research-2026-10-lineage2/`
- Prepared manifest SHA-256: `ef345dcd3c543549bd81c1b42ad8b6d810090a6e31e4844ed2b3d008b2a56f59`
- Independent audit JSON: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/bundle-random100-lineage2-raw-universe-audit-20261104.json`
- Audit JSON SHA-256: `917bd9ecfbd70350b3a6a0c367e77278136c6f12e47484ac165614a94ffc83b1`
- Audit script SHA-256: `3ef5f72fb6b8dc5db6dc2cca73f8dea680787e5134d4cc91a0f2c85091dfbfc7`
- Focused regression: 4/4 passed. Log SHA-256: `3903d20bc1395c79bdc2e7dbfdb8f8c378da0f1256d7d8ac2e1b7b7abfcbed16`.
- Regression test SHA-256: `38e8266afcd5dd20509488a52be55c60700c091f2b4f4fdbc110d543ff32e48c`

The audit retains the full 1,700-row denominator and fails closed for receipt/session mismatch, source hash/size mismatch, header mismatch, duplicate provider codes, invalid provider symbols, row-count mismatch, or a difference between raw snapshot membership and prepared coverage.

## Follow-up: independent transform replay — 2026-11-04

The re-audit now also verifies the 9,030-row `security_basic.csv.gz` dependency by receipt hash, byte count, and row count, then recomputes `security_type_lookup` and `is_sh_sz_stock_code` for every row of all 17 snapshots. All **126,432/126,432 derived rows matched** the pinned security-master mapping and code rule. This confirms the stored derived values against the archived dependency; the old v1 receipts still lack embedded transform metadata, and the audit does not rewrite or upgrade those historical receipts. The security master has no historical knowledge timestamp, so this replay does not establish point-in-time correctness.

- Follow-up audit JSON: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/bundle-random100-lineage2-raw-transform-audit-20261104.json`
- Follow-up audit JSON SHA-256: `dc27f63751acad384d7d1b9939f1cf78d3137e32e9848af1174b13db7277e99f`
- Updated audit script SHA-256: `a32ea250675815aa28829d83a06fd44b0fc122c7b6370769a7e241881fca995b`
- Focused regression: 6/6 passed. Log SHA-256: `08ead02b52bf9ca4bb6442db70702f4672b9419205657de8c2f36cb085748438`.
- Regression test SHA-256: `30f51be72f99df43bf5e26c02ab3b4bd24c8a7d454a266c458438ad705f58e9f`.

## Acceptance boundary

This is an exploratory data-lineage structural check, not formal source approval, historical PIT proof, corporate-action validation, or forecast-effect evidence. Preserve `acceptance_status=not_accepted`, `pit_eligibility=not_proven`, `source_rights_status=not_independently_confirmed`, and `effect_status=not_confirmed`.
