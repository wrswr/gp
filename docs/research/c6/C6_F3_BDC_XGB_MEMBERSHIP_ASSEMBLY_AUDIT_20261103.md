# C6 F3 GitHub membership candidate: BDC-XGB CSI300 assembly audit — 2026-11-03

## Outcome

A GitHub-hosted CSI 300 membership interval file was pinned and joined to the existing local daily-market DuckDB. This produced a 636,000-row exploratory membership/session/bar package using bounded DuckDB resources (384 MB memory, one thread, read-only source database). It is a better-structured candidate than the contaminated monthly yfiua CSI 500 series, but it remains **not accepted** for F3 because its underlying-data rights and announcement/knowledge timestamps are unconfirmed, and one delisting boundary conflicts with the local security master.

## Pinned source

- Repository: [9zqzh/BDC-XGB](https://github.com/9zqzh/BDC-XGB), commit `f59c6bb67e385fcbce8aaac01d8434edb9ecee14`.
- File: [`app/model/data/hs300_membership_2018_2026.csv`](https://raw.githubusercontent.com/9zqzh/BDC-XGB/f59c6bb67e385fcbce8aaac01d8434edb9ecee14/app/model/data/hs300_membership_2018_2026.csv), 1,589,278 bytes, 38,100 records, SHA-256 `61aa846a62177955e93ee0e95a30b7911ed1a08f49fd839b237222ebf509d5d5`.
- Fields are `股票代码, 股票名称, 生效日期, 失效日期`. The date interval availability/announcement timestamp is not included.
- The pinned GitHub tree has no root LICENSE. Its README describes CSI 300 membership windows, but this does not establish permission to reuse underlying index data.

## Assembly and checks

Package: `lab_tmp/c6_public_data_intake_20261103/9zqzh-bdc-xgb-20261103/`.

The reproducible assembler `audit_and_assemble.py` loads the local market database with `read_only=true`, DuckDB `memory_limit=384MB`, and `threads=1`; expands the dated intervals across the local trading calendar through 2026-09-24 and left-joins daily bars without forward filling. It preserves source interval fields and missing-bar states.

- 38,100 intervals; 564 securities; no duplicate or overlapping interval rows.
- 0 unmatched source symbols and 0 membership starts before the local listing date.
- One interval ends after the local delist date: symbol `600837`, candidate end 2025-03-07 vs local master delist date 2025-03-04.
- 636,000 membership-session rows, 564 symbols, 2,120 sessions (2018-01-02 through 2026-09-24); 4 membership-session rows have no daily bar; 3,328 joined rows are marked `tradestatus=0`.
- Using inclusive `失效日期` for the exploratory join, the source has 300 active members on 2026-04-30, 2026-06-15, and 2026-10-19. It matches the separate CSI-labelled GitHub snapshot 300/300 on the first two dates and 299/300 on 2026-10-19. The one difference is candidate-only `601059` vs snapshot-only `002294`.
- The interval file contains dates through 2026-12-31 and 300 future-start rows relative to 2026-11-03. The local bar/calendar source ends 2026-09-24; no future sessions or rows were synthesized.

This is a useful structural cross-check, but the separate GitHub archives are not independent authenticated sources. The match cannot authenticate the origin, intended date semantics, publication time, or data rights.

## F3/F4 status

F3 market-data/Qlib execution already completed on a separate 100-security engineering sample; its Qlib output denominator was 396 and all predictions were verified. That run was a plumbing smoke on an unaccepted source, not a point-in-time universe acceptance or accuracy result. This new 2018–2026 package has not been sent through the signed Docker runner; no prior approval is reusable because the input hashes and source changed.

F3 remains `not_accepted` for source admission. F4 remains `not_confirmed` because GitHub cannot supply immutable Lumo forecasts made at the time or the corresponding mature outcome ledger. This package may be used only in isolated exploratory tests/reconciliation, not as a trusted resolver input or an all-A-share universe.
