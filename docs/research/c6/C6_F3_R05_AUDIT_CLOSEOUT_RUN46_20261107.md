# C6 F3 R05 audit closeout — run 46 (2026-11-07)

## Outcome

The R05 BaoStock bundle passes the local, hash-bound integrity and cross-table audits for its selected exploratory scope. This is **not** formal F3 source admission: data-use rights are not independently confirmed, historical point-in-time universe completeness is not proven, and provider knowledge-time/revision evidence is absent. The bundle remains outside the trusted product resolver. F4 effectiveness remains `not_confirmed`.

No provider calls, network collection, service start, production database access, or trading operation occurred in this run.

## R05 input identity

- Raw source package: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/universe-252ish-2025-10-01_2026-11-04-roundrobin-r05`
- Prepared exploratory bundle: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/bao-r05-mixed-denominator-20261107-r01`
- Raw manifest SHA-256: `782d44e4b6502ca06aba0530e81ac55c4f407e36141d81e9cf47848cffd3456f`
- Raw summary SHA-256: `8b5459f86886062d5a6307443e2ca4615cab18cb93750713bae76bf432ae1f24`
- Prepared manifest SHA-256: `21356728c187667fe6346bed23b518cef6c265193ba226686bb46fdadaa341ab`
- Preparation receipt SHA-256: `9614fb2d12530400a019f244469c61c31fd0532794af6baec6fe7a404cc45ce9`
- Prepared bars stream SHA-256: `33d353f639d24e18dfe4b0396f60ea51862cd5b25f32ae87223b20bb3a22898c`
- Prepared coverage stream SHA-256: `c43bed8d6c683674eea282336265852d95bfd69b9d98863c68db3b540be62c99`

## Audits

1. Prepared-bundle audit `prepared-r05-independent-audit-20261107-run03.json` passed for selected exploratory scope. Its audit receipt SHA-256 is `45bb76d668acdb4c1cc48d82b8881e049fa555ebb021711f6b4303ef261d2782`.
   - 100 sampled securities × 261 sessions = 26,100 coverage rows.
   - 25,734 observed bar rows; 0 missing bars for provider members; 366 rows explicitly classified outside the corresponding provider snapshot.
   - 261 raw universe snapshots and 1,880,509 raw snapshot rows streamed and checked; 0 membership mismatches.
   - F3 remains `not_accepted`; effect remains `not_confirmed`.
2. Dividend integrity audit `dividend-r05-independent-audit-20261107-run01.json` passed with 200/200 expected code-year artifacts for 2025–2026, 173 event rows, 68 empty code-year files, and 0 rows missing an operation date. Its SHA-256 is `8e048fd5fe6e9aecf5ca49c0e75b36762840426a4e85e5a60ae7ade3bdc1bc8b`. The source package preserves 927 historical failure records.
3. History/factor/dividend cross-audit `history-r05-independent-audit-20261107-run02.json` passed internal hash, schema, and cross-table checks. SHA-256: `7001e9468d67c60ef00742664f40b10f11961a6016aa68c67701d9f8e32f7701`.
   - 100 bar artifacts: 25,734 rows across 261 sessions; per-symbol range 17–261 rows, with 2 symbols below 261.
   - 100 factor artifacts: 106 rows; 0 duplicate factor keys and 0 invalid factor values.
   - Factor/dividend operation-date overlap: 99; factor dates without a dividend row: 7; dividend dates without a factor row: 0. These differences require source/event reconciliation and do not establish which feed is complete.
   - 0 duplicate bar keys and 0 invalid/nonpositive close rows.

The prepared audit is independent of the preparation transform at the function level but is still a local project auditor, not an external third-party certification.

## Code changes and verification

- `baostock_pit_crawler.py`: added a metadata-only resume-scope preflight before `bs.login()`. It rejects missing source receipts, date/summary/manifest range drift, out-of-range dividend years, changed sample identity/order, and manifests larger than 64 MiB. Existing source receipts are now written only on first creation, so a resumed run cannot silently replace the initial package receipt.
- `audits/audit_prepared_baostock_bundle.py`: accepts current receipt-v2 security-master files while rejecting unreviewed transforms; selected output securities must have source bars, while unused extra source bar artifacts are allowed and ignored by the prepared denominator.
- `audit_baostock_dividend_bundle.py`: derives required dividend artifact years from the package's requested date range rather than hard-coding 2024–2026, and no longer emits a hard-coded orphan-quarantine count.
- `audit_baostock_history_bundle.py`: accepts a specific hash-bound dividend audit and checks its date scope against the history scope; the legacy default remains available.
- Direct R06 preflight check rejected the actual mixed-scope package at manifest line 1 before any provider login.
- Python compilation passed for all changed source and test files.
- Targeted `unittest discover` denominator: 25 tests run, 25 passed, 0 failures/errors.

Changed-file SHA-256:

| File | SHA-256 |
|---|---|
| `baostock_pit_crawler.py` | `bb2ca5697d8da1c593f1194e38f0deafb4e4809fdf8255754e05394fcaca1577` |
| `test_crawler_scope_preflight.py` | `a1f4cc6d8051a5f4e6fb71656706971698ab2dabc0f95d7feacc3bbf5e132540` |
| `audit_baostock_dividend_bundle.py` | `3672f48beffbd0a2cbc1bf497f060e579201e103c1a6ee843a5dad0dfed088b` |
| `audit_baostock_history_bundle.py` | `04d0314886eb0e171f9fda355bac514c98b2a70be4447be333479bbda64de958` |
| `audits/audit_prepared_baostock_bundle.py` | `4f8ee34de25afc63146d3032f95b0a4b7eab8fecbbfe9eacee51393497e128fd` |
| `test_audit_prepared_baostock_bundle.py` | `ffa56e6877b8d3b60da36853a0720497124acedfa4ec607667f70c6b4b3bdca8` |

## Preserved failed attempts

- Prepared audit attempt 1 stopped on an obsolete receipt-v1-only security-master check. Attempt 2 exposed an over-strict check that required all 5,252 raw bar artifacts to equal the 100-symbol prepared sample. Both findings were fixed without weakening row-level hash, lineage, or denominator checks; run-03 is the successful audit.
- History cross-audit run-01 stopped because it was bound to the stale 2026-11-04 dividend manifest. The audit now accepts the matching R05 dividend audit explicitly; run-02 passed.
- The existing R06 mismatched-scope collection attempt and its log remain preserved. R06 was not modified or resumed in this closeout.

## Remaining F3/F4 gates

- BaoStock data-use/redistribution permission is not independently confirmed.
- The 100-symbol sample comes from a 2026-11-03 provider snapshot and is survivorship-conditioned for the earlier history; the snapshot method and historical PIT completeness are not independently proven.
- Provider publication/knowledge-time revisions are not included. The collected universe, bars, factors, and dividend data therefore cannot establish what was knowable at each historical date.
- Seven factor dates have no matching sampled dividend operation-date row and require documented classification against authoritative corporate-action evidence.
- There is no joined contemporaneous Lumo prediction/input archive in this bundle. It cannot measure prediction accuracy.
- Genuine F4 effectiveness still requires the preregistered, fully matured 252-session cohort and corresponding immutable forecast/input snapshots. Keep F4 `not_confirmed` until that evidence exists.

