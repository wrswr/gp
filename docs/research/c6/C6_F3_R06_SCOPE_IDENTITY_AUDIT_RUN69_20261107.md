# F3 R06 source-scope and request-identity audit — run-69 (2026-11-07)

## Scope

Read-only inspection of the local BaoStock R06 package and an attempt to run the existing independent dividend-bundle audit. No provider access, collection, upload, source/data rewrite, or product-resolver admission occurred. The attempted auditor did not complete; its failure is preserved below and is not counted as a pass.

## R06 package identity

- Directory: lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/universe-252ish-2025-10-01_2026-11-04-roundrobin-r06
- Summary creation time: 2026-11-06T20:26:48Z
- Summary requested range: 2024-01-01 through 2026-11-04
- Manifest phase counts: 261 universe snapshots; 5,252 bar artifacts; 100 adjustment-factor artifacts; 201 dividend artifacts; 1 calendar; 1 security master.
- Streamed manifest request-range check: all 5,252 bar artifacts and all 100 factor artifacts declare 2025-10-01 through 2026-11-04, not the summary start date of 2024-01-01.
- Summary itself records bar_collection_order_status=invalid_request_identity, 5,252 bar request-identity mismatches, 100 factor request-identity mismatches, and collection_status=partial_or_resumable.
- Thus R06 does not establish a 2024–2026 daily-bar/factor history. Its summary range cannot be used to extend the actual bar/factor coverage.
- The existing dividend auditor failed closed with exit code 1: AUDIT_FAIL: missing manifest receipt: dividends/year=2024/code=sh.600106.csv.gz. R06 has only 201 dividend artifacts. No cross-table history audit was run after this prerequisite failure.

## Comparison and handling

R05 remains the internally consistent, narrower exploratory package: its summary range is 2025-10-01 through 2026-11-04, with 5,252 bars, 100 factor artifacts, and zero recorded bar/factor request-identity mismatches. The separate dividends-2024-01-01_2026-11-04-random100 package has a different sample date, seed, and eligible-frame hash than R05/R06; it must not be spliced into the R05/R06 cohort as if it were the same sample.

R05/R06 still do not meet formal F3 admission: provider data-use rights are not independently confirmed; PIT membership methodology/history and provider publication/knowledge times are not established; the 100-name sample is survivorship-conditioned; corporate-action event/announcement/revision evidence is incomplete. Neither package establishes Lumo forecast accuracy.

## Hashes

- R06 crawl_summary.json: B761F8B5007BFE350232031D9DBDBF893872F4EA7FEF8288D62512BBF7ECC5AD
- R06 source_receipt.json: B1616075B40D076EB01897CB2C524F4EE17775B95C4DA15BF0CC1D8708E54756
- R06 manifest.jsonl: 4649B3AA06A7EAE876D2CA04F910CBCE9B054533AEC0471A0C7E3943CBE609F8
- Existing dividend auditor script: 3672F48BEFFBD0A2CBC1BF497F060E579201E103C1A6EE843A5DAD0DFEED088B
- Existing history cross-auditor script: 04D0314886EB0E171F9FDA355BAC514C98B2A70BE4447BE333479BBDA64DE958

## Decision

R06 is rejected for expanded-range completeness and its attempted dividend audit failed. Preserve it as an incomplete historical attempt; do not silently repair its receipts or combine it with a differently sampled dividend package. F3 remains not_accepted; F4 remains not_confirmed. A complete, correctly scoped and independently auditable dataset, written source-use terms, PIT/knowledge-time evidence, and contemporaneous Lumo forecasts remain required for those acceptance claims.