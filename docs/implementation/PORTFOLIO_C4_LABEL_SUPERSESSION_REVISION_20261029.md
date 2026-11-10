# C4 label supersession minimal revision — 2026-10-29

Status: AUTHORIZED minimal source corrections under the already approved C4 scope. No tests, imports, runner, or CLI execution until all owners stop, independent review closes, the lead freezes a new bundle, and the supervisor issues a fresh one-shot approval. Preserve all prior artifacts.

## Finding

C4 slot 25 requires a late label correction to append a superseding version while preserving the prior label, forecast, and snapshot bytes. The current pure evaluator matches all labels by forecast/security/target identity and treats multiple matches as duplicate_matching_labels. The repository appends the new label but retains the prior version. Therefore a valid correction leaves two matches and maturity becomes invalid instead of selecting the current revision. Separately, repository label supersession validation only checks that the referenced label ID exists; it does not bind the target to the same label identity or require the current chain head. This permits a cross-identity or stale-head supersession to be appended.

## W1 — only analysis/portfolio/forecast.py

Before SHA-256: F6856A0B5E21A4335D77CB40DF57ABB76E28932896FE282F13957AE38369B468.

Implement maturity selection by an append-only supersession chain: for each exact member identity, accept only one valid current leaf; exclude ancestors only when a valid same-identity successor references them. Reject duplicate active leaves, forks, missing targets, cross-identity links, cycles, and malformed chains as invalid/incomplete. Preserve raw label/request denominators and audit reasons. Never mutate or discard stored labels. Keep snapshot/forecast/target/basis/source identity checks and effect_status=not_confirmed. Stop after this file and report before/after hashes and changed paths. AST parsing only if needed; no imports/tests/CLI/runner.

## W2 — only data_store/portfolio_snapshot_repo.py

Before SHA-256: 47ABF5882795E15A0D7E70D9959DBE364F2AFDFA46F8D9CE2C24926F1965A6EC.

When supersedes is present, require the referenced label to exist in the same snapshot, match the full label identity (security, forecast ID/hash, horizon, target date/definition, price basis, return units, and any present calendar identity), and be the current unsuperseded chain head. Reject cross-identity references, forks, stale targets, cycles, or duplicate active revisions before append. Preserve append-only bytes and existing idempotency/hash-chain behavior. Stop after this file and report before/after hashes and changed paths. No imports/tests/CLI/runner.

## Verification boundary

Fixed C4 test denominator remains 32; slot 25 must cover both byte immutability and successful latest-version selection, with a separate malformed/cross-identity rejection assertion in an existing applicable slot or the existing slot 25 without reducing other coverage. Do not add/remove/skip/parameterize slots. After both owners stop, supervisor will independently inspect exact diffs and review the full static behavior. No test approval is included in this revision.
