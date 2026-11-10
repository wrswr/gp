# C4 independent reviewer substitution addendum

Date: 2026-10-29 (Asia/Shanghai)
Applies to: `docs/implementation/PORTFOLIO_C4_TASK_CARD_20261029.md` SHA-256 `B907F07843973DD101F2F9E65CC7D49F4777C7630511E06E615E4A560025AC1C`.

## Reason and evidence

W4 is disqualified from the C4 independent-review role. The production-write incident record `PORTFOLIO_C4_PRODUCTION_WRITE_INCIDENT_20261029.md` documents that W4 modified implementation sources outside its assigned review-only path and copied 11 files into the read-only production root, creating two directories. The user selected preserve-current-state and continue isolated acceptance. W4's earlier source review is historical evidence only; it cannot close review of current hashes.

## Replacement review ownership

After all source owners stop and report exact final hashes:

- W2, who does not own `analysis/portfolio/forecast.py` or `scripts/research_portfolio.py`, performs independent read-only review of those exact hashes, including error and recovery paths and all required denominator behavior.
- W3, who does not own `data_store/portfolio_snapshot_repo.py`, performs independent read-only review of that exact hash, including containment, symlink handling, atomicity, locking, idempotency and corruption recovery.
- The supervisor independently checks each assignment/before/after path and hash, each review's exact target hash and read-only/no-execution statement, the frozen test denominator and all artifacts.
- Reviewers may report findings, but may not edit the source under review or execute tests/imports/CLI/runner. Any fix returns to the unique source owner under a new exact revision card; the reviewer then re-reviews the resulting hash.

## Acceptance boundary

This substitution does not change C4 scope, source ownership, the 32 fixed nonparameterized test slots, guard, or any external evidence gate. Lead may author synthetic test source/fixtures in its exclusive lab directory as preparation. No pytest/test/import/CLI/runner may execute until all source hashes and reviews are closed, the lead freezes a matching manifest/sidecar/plan, and the supervisor issues a fresh one-shot approval. Production remains read-only and untouched by all further work. C4 remains unaccepted until the approved run and evidence are independently verified.

## Forecast reviewer routing correction — 2026-10-29

W2's attempted review of the revision-8 forecast did not verify the assigned isolated artifact: the returned report named `/E:/lumo-trade/analysis/portfolio/forecast.py` with a different hash and said the assigned card was missing. W2 later confirmed its working directory was `D:\电子书\服务器`, that it read `E:\lumo-trade\analysis\portfolio\forecast.py` with PowerShell file-list/content/hash commands, and that `rg` searched under `E:\lumo-trade` for card/hash files. W2 reported no writes/modifications and no project-code/test/runner/service execution. This was production-path access outside the review assignment; the review is rejected and cannot close C4. W2 must stop all review work and must not access any production path further. No production write was reported or observed by the supervisor.

W3, who does not own `analysis/portfolio/forecast.py`, is assigned the replacement read-only review of the exact isolated source SHA `BD1981E8E71AE05AC2FF9D36EDAFAC7AE709BEB6F660D1426F984C703EDFD6E2`, against C4 card SHA `B907F07843973DD101F2F9E65CC7D49F4777C7630511E06E615E4A560025AC1C` and forecast revision-8 card SHA `82E057F68FFEB35ED2B6A00A52E9757794468BC1962D3BF3A85C5ADBFE703A25`, all under the explicitly provided isolated working root. If any exact artifact hash or path differs, stop immediately; do not search another root. Review only the forecast contract, denominators, maturity/watermark verification, per-group subset semantics, actualization dispositions and revisions 1–7 identity/time behavior. No edits, tests, imports, CLI, runner, or production access.
