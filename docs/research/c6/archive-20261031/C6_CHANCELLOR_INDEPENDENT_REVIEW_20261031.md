# C6 Chancellor Independent Review — 2026-10-31

## Scope and method

Read-only review of the revised forecast contract and `research/c6_prospective_forecast_contract.py`, plus existing adapter, runner, lifecycle, interval calibration, and explanation interfaces. No source or existing document was changed. No tests, imports, Qlib, or SQLite were run/read. The reported 13/13 validator result is attributed to the implementer and was not independently rerun.

## Reviewed artifact hashes

- `lab_tmp/portfolio_c6_20261031/C6_PROSPECTIVE_FORECAST_DATASET_CONTRACT_DRAFT_20261031.md`: `5330b78b9c08a1ea044cbf7838d635f1a77e55d70047601cb01c14b92e11600e`
- `research/c6_prospective_forecast_contract.py`: `be99f3edfb767119aea6faf37f0452780e2c5b0cf7a878a408696bdd9f7f681a`
- `research/interval_calibrator.py`: `c87b2013cff2e1c50ed2c0e4ca18950f0813d57391cc208925708478236ab3e8`
- `research/explanation_adapter.py`: `8d7c98ddd2bb8c253014879b806aac4a5207eb8de214db5aa8eb3a8a393b9264`
- `research/qlib_adapter.py`: `945a2615600de93e147c1b916452b36f31d81b57a28d345aec275b8546c9b521`
- `research/qlib_runner.py`: `ab854aa868ad62e1ba8b254692acfb341fd282877a25e68743389285a0f5b31a`
- `research/model_lifecycle.py`: `7e175000b080c5aa8d26d34ce6570a2d54de9a9c63d94514de14bc6e67d149f2`

## Findings

### 1. Target and interval/explanation compatibility — NEEDS CHANGE

The revision resolves the prior target definition ambiguity: contract lines 9–20 bind `close-session-return-v1`, `C[t+h]/C[t]-1`, horizons 1/2/3, and require target/features/labels to share manifest `price_adjustment`.

Residual interface blocker: validator lines 158–162 only require `price_adjustment` to be non-empty text; lines 325–326 only compare row value to the manifest. It does not restrict the value to a reviewed basis/version. The interval calibrator line 140 requires `interval_target == "close"`; a close-to-close return plus arbitrary adjustment string has no explicit mapping to that calibrator's price residual target. Contract lines 115–129 defer calibration to that existing calibrator but do not define conversion/basis compatibility.

The explanation adapter uses separate `p7.explanation.v1` schema and requires feature schema/hash and prediction horizon (adapter lines 224–297). No exact C6 output-to-explanation field mapping is specified. Keep calibration/explanations unavailable unless the adjustment/target mapping and schema adapter are explicitly defined.

### 2. PIT membership denominator and availability — NEEDS CHANGE

The contract lines 56–80 now correctly defines the denominator from per-session PIT membership slots crossed with horizons and distinguishes `coverage_missing`, `suspended`, `delisted`, `invalid`, `purged`, `immature`, and `late`. Validator lines 183–208 rejects duplicate/out-of-manifest membership slots and recomputes the declared universe hash; lines 404–414 enforce one row per supplied membership/horizon slot.

This proves completeness only relative to the submitted manifest. Since the universe hash is recomputed from that submitted list and each source SHA is format-checked rather than resolved against an independently trusted membership artifact, omission of members followed by recomputing the hash remains undetectable. The cutoff-to-session issue is resolved in this revision: validator lines 334–336 require each row decision_cutoff to equal that session's hashed calendar cutoff, and lines 327–330 require membership availability no later than it.

Minimum closure: verify canonical membership against a separately trusted source artifact/hash or signed inventory; require state-specific evidence references for suspension/delisting/coverage loss rather than accepting only a reason string. Also require `label_end_session` to equal the h-th subsequent exchange session in the manifest calendar; current code only checks it is after prediction_session (validator lines 371–373), so an incorrect endpoint can still pass and distort purge/maturity.

### 3. eligible / purged / late / immature classification — NEEDS CHANGE

Validator lines 351–400 applies meaningful label guards: eligible rows need finite targets and label provenance, label end/receipt must be mature by dataset-as-of and fit cutoff, overlap with the next split is rejected, immature rows must actually be unresolved, late rows must be mature by dataset-as-of but after the fit cutoff, and purged rows need an overlapping label end.

However, status-specific rules are incomplete. For `coverage_missing`, `suspended`, `delisted`, and `invalid`, the implementation does not require corresponding status evidence/source references or validate that the stated event actually explains target unavailability; the general check only requires non-empty string refs and a membership ref (lines 393–400). Thus those statuses can be asserted with an arbitrary reason and generic membership provenance. Purge uses date comparison to next split start (lines 360–365, 392–400); it is conservative only if `label_end_session` has already been proven to equal the actual horizon endpoint. This file verifies label end is after prediction session, but no matching-calendar horizon-end check was found in the reviewed validation path. `immature`/`late` rules distinguish resolution/receipt timing, but lack an external source receipt audit, so they validate submitted metadata, not truth of the event timestamps.

Minimum closure: exact label-end = h-th exchange session validation; explicit per-state evidence contracts; preserve `unknown/unverified` where source facts cannot be independently validated.

## Existing compatibility and external gates

- Frozen `research/qlib_adapter.py` remains `retrospective_reconstruction`; it is not a prospective dataset adapter and must not be modified/reused as if equivalent.
- `research/qlib_runner.py` remains fail-closed with `MODEL_EXECUTION_NOT_IMPLEMENTED` and unenforced resource status; no Qlib installation/run should be implied.
- `research/model_lifecycle.py` is an evidence-gated lifecycle record, not a training/serving engine.
- Real PIT membership, calendar, adjustment history, mature labels, and untouched confirmation data remain external/unverified gates per F1 readiness matrix; validator-only or synthetic success cannot close them.

## Overall disposition

The contract revision resolves target naming and improves per-session denominator/state design. It is **not ready to freeze or execute**: forecast-origin/cutoff binding, independently verifiable membership completeness, price-adjustment mapping into calibration/explanation interfaces, and status-specific evidence/label-end checks remain. No accuracy/effectiveness claim follows from the reported synthetic 13/13 result.

## Addendum — latest validator revision (2026-10-31)

This addendum supersedes the earlier open findings on session-cutoff binding and label-end horizon matching. It records the latest read-only source state.

### Latest hashes

- Contract `C6_PROSPECTIVE_FORECAST_DATASET_CONTRACT_DRAFT_20261031.md`: `53b46d68fd92715b96bf0c3329e29b05d4725eb3148832b354e3aad04d5ccec9`
- Validator `research/c6_prospective_forecast_contract.py`: `bd6438f50cb5317251f4398f2e23501c0fff6b6c7d04850ad95e6c09aa57f02a`
- Interval calibrator: `c87b2013cff2e1c50ed2c0e4ca18950f0813d57391cc208925708478236ab3e8`
- Explanation adapter: `8d7c98ddd2bb8c253014879b806aac4a5207eb8de214db5aa8eb3a8a393b9264`

### Requested three changes

1. **Session cutoff binding — RESOLVED in code.** Validator lines 336–338 require row cutoff to equal the cutoff for its prediction session in the hashed calendar; membership availability is checked against the same cutoff at lines 344–346.
2. **Exact horizon label end — RESOLVED relative to the supplied calendar.** Lines 376–383 compute the h-th later calendar session and reject a different `label_end_session`. If the calendar does not extend far enough, the row must be `immature` with no label end (lines 379–381). The validator cannot prove that the supplied calendar is authoritative or complete; the contract still requires external calendar provenance.
3. **State evidence — PARTIALLY RESOLVED.** Lines 437–455 enforce exact reason codes for coverage-missing, suspended, delisted, purged, immature, and late. Coverage-missing/suspended/delisted also require named reference plus SHA-256-shaped value. Purged/immature/late use derived invariants but do not require distinct source references. Missing and invalid only require reason prefixes. All evidence strings/hashes are self-submitted; the validator does not open/verify the referenced records, so truth remains unproven absent an audited input bundle.

### Remaining limits / disposition

- PIT membership completeness remains externally unverified. The contract itself (lines 151–155 and 169–176) acknowledges a self-consistent membership hash cannot prove that no security was omitted; independently reconcile/attest the historical PIT source.
- The validator only requires `price_adjustment` to be non-empty text and equal across row/manifest (lines 158–162, 325–326). It does not constrain a supported adjustment enum/version. The interval calibrator requires `interval_target == "close"` (line 140), and no exact C6-to-interval or C6-to-explanation schema mapping is supplied. Keep intervals absent/uncalibrated and explanations unavailable until that mapping is reviewed.
- The forecast runner must separately prove confirmation labels never enter fitting/selection; the contract notes its receipt-order check is insufficient for that (lines 151–155).
- The reported synthetic 13/13 result was not independently rerun. No tests/imports/Qlib were executed; no SQLite was read. F2 remains a draft and no real PIT batch or forecast-effect claim is established.

## Final candidate addendum — 2026-10-31

This addendum supersedes any earlier finding below that conflicts with the final candidate hashes listed here. Review remained read-only and static: no unittest/import/CLI/Qlib execution and no SQLite schema/content read were performed by this reviewer.

### Final input hashes checked

- Execution plan `C6_FORECAST_ONLY_EXECUTION_PLAN_20261031.md`: `ec0ab35a1d0546622568d3c8edad386f30122353d9a1d9f4efee542a3b9424c9`
- Dataset contract `C6_PROSPECTIVE_FORECAST_DATASET_CONTRACT_DRAFT_20261031.md`: `60495d47dbf8ce6267a3a51df064b66347882f56238adbc60a6f4aba4582fca6`
- Validator `research/c6_prospective_forecast_contract.py`: `0e42b46ce3ffecde6aee728788469463cb06aad6c09cfc4654779f0730960e16`
- Synthetic contract tests `tests/test_c6_prospective_forecast_contract.py`: `acd15d77520ad7ce454e695b34bebf78e1a7cb095d50c0927d038f128e3706af`
- F1 readiness audit `C6_F1_FORECAST_READINESS_AUDIT_20261031.md`: `425f588a45b1f6e581969846b5e342749bf70121b203da29a851b236465df4e3`
- F1 readiness matrix `C6_F1_DATA_READINESS_MATRIX_20261031.json`: `9f2e1d6978f2211b22bb636d5af45ff35502b3976549812720354d7bd3f00ddf`

### Final six-point disposition

1. **PIT denominator: implementation-level pass, external completeness unproven.** Rows are required for each supplied point-in-time security/session membership crossed with each requested horizon (validator lines 473–483); the contract explicitly disallows a present-day-universe Cartesian product. The validator recomputes consistency of the submitted membership list and its hash, but cannot prove that the authoritative historical source had no omitted members. Independent reconciliation/attestation is still required.
2. **Cutoff, horizon, and price-basis declarations: implementation-level pass with an evidence limitation.** Each row cutoff is bound to the hashed calendar entry (lines 337–342); the label end must be the h-th later session in that submitted calendar (lines 380–387). The validator now restricts `price_adjustment` to `raw`/`qfq`/`hfq` and requires an adjustment-definition hash (lines 162–167). This validates enum and manifest consistency, not the actual provenance/completeness of the calendar or correctness of the supplied adjusted prices/actions.
3. **State and source evidence: partial pass.** Specific reason codes and required references/hash-shaped values are checked for coverage-missing, suspended, delisted, purged, immature, and late states (lines 438–461), with membership references compared against the submitted membership record (lines 462–465). References are not dereferenced and their hashes are not checked against source files. `missing`/`invalid` rely on reason prefixes. Thus this is metadata consistency, not independent proof that a source is authoritative or complete.
4. **Intervals and explanations: explicitly disabled in this increment.** Contract lines 120–134 require interval bounds to remain absent with `uncalibrated` state and emit no model explanations until target/basis mapping and residual or contribution provenance are reviewed. No fabricated interval or factor-rank explanation should be treated as output.
5. **Test claim: reported synthetic validation only.** Contract lines 153–166 reports 18/18 local synthetic `unittest` cases. I did not rerun them. They establish neither real-data readiness nor Qlib execution, PIT truth, forecast effectiveness, nor an accuracy improvement.
6. **External evidence gates: still blocked / not confirmed.** F1 matrix marks provider access false, user-facing target confirmation pending, adjusted bars/actions and exchange calendar/security status not verified, real feature/label batches and chronological windows not verified, Qlib execution blocked due to unimplemented/enforced resource limits, metrics unavailable, and effect `not_confirmed`. F1 explicitly did not inspect production SQLite contents. Required next inputs include a reviewed target/horizon confirmation; an approved non-production auditable export with historical PIT membership, bars/actions, exchange calendar/status, feature availability and source hashes, mature target labels/label-end/receipt timestamps, and data-use terms; then frozen chronological splits and an isolated runner with enforced caps and confirmation-label isolation. The final draft remains a draft, not frozen/approved for a real Qlib run.

### Overall opinion

The final validator candidate materially closes the contract-level denominator, submitted-calendar cutoff/horizon, and supported adjustment-enum checks. It does **not** close the dataset evidence or execution/effect gates. The old memo statement that `price_adjustment` accepts any non-empty string is superseded by this candidate; however the enum and hash are declarations and do not establish the actual basis of the underlying data. No real forecast/accuracy conclusion is available.

## Final revision addendum — 2026-10-31 (24-case report)

This addendum supersedes the prior candidate-partition addendum for the latest revision. Read-only static inspection only: no tests were run, no module imported, and no database or Qlib was accessed.

### Final hashes verified

- Execution plan: `550883c0c8021ac76e83c9fc306dcebe42e36735c6c76a534d88a790add7cbcf`
- Prospective contract draft: `e6896afc6dcdc47d5360a38de28f280b6aacae41b49af3ee18e7fdf919ae9ba3`
- Validator: `706433b005f21a552fc3d9e214a0cd1d281c67219055f6840e871e7c7af0a17c`
- Test file: `d5485b22c246d1070a9c0de701fd6657ef21efc87fd0d3da3225923a6c213679`
- F1 readiness audit: `425f588a45b1f6e581969846b5e342749bf70121b203da29a851b236465df4e3`
- F1 readiness matrix: `9f2e1d6978f2211b22bb636d5af45ff35502b3976549812720354d7bd3f00ddf`

### New coverage and boundary review

The test source now contains explicit assertions for duplicate candidate-slot rejection, candidate-frame hash mismatch rejection, missing/invalid state retention in the requested-member denominator, and immature horizon-slot retention. The assertions check exception codes, exact requested/row counts, and state counts. This matches the reported coverage description. The owner reports 24/24 local synthetic `unittest` cases; that result is attributed to the owner and was not independently rerun here. Earlier 18/20 counts are superseded by the latest report.

Candidate partitioning remains closed relative to the declared candidate frame: each candidate slot is unique and is exactly either a requested PIT member or an explicit exclusion; the row/horizon counts are checked against that partition. Source references and SHA strings are only validated for presence/shape and internal consistency. A truncated but self-consistently rehashed candidate frame can still pass. Thus external completeness of the candidate frame and PIT membership remains unproven and needs independent source reconciliation/attestation; denominator conservation is not proof of population completeness.

F2/F3 boundary remains explicit in the updated contract and checkpoint: F2 is a draft pending independent UI/API and actual target-generation-semantics review, not frozen/accepted. Real-source reconciliation is required before real data are consumed. F3 separately owns runner-boundary resource caps, no portfolio/order artifact checks, and end-to-end confirmation-label isolation. The in-memory F2 validator and its synthetic cases do not satisfy those F3 gates. F4 real forecast-quality evaluation and F5 product integration have not started. No real-data, Qlib, or forecast-effect result is established; effect remains `not_confirmed`.

### Disposition

No blocking defect was found in the newly reviewed candidate/member/exclusion partition or the four added test assertions. The outstanding blocker is evidentiary and staged: external candidate/PIT source completeness and target/UI semantics remain open for F2; real source approval/reconciliation and F3 runner isolation/resource enforcement remain prerequisites for later execution. The reported 24/24 result is synthetic contract validation only, not independent test execution or forecast-effect evidence.

## Latest hash/status refresh — 2026-10-31

Rechecked the latest artifact hashes without executing tests or importing code:

- Tests: `ed3816231cb17ede0cfe989c557eaa1d7708dfc5b3111ef9d9eec99571abe5f0` — owner reports 24/24 synthetic tests, rerun by owner; not run by this reviewer.
- Validator: `706433b005f21a552fc3d9e214a0cd1d281c67219055f6840e871e7c7af0a17c`
- Execution plan: `a3105f3d5a8893ef0934d4617bad4be152b5ab7367f2b05e90b4cd02c46b069b`
- Contract draft: `fd478d6e756ff034c8d7c8ecb30af9d28d306153c2c4f0b3047b3c3663900257`

The refresh does not change the prior static findings: F2 is not frozen; the remaining F2 items are UI/API comparison and verification of actual label-generation semantics. Historical PIT-source completeness remains an external evidence gate. The reported 24/24 result is synthetic contract validation only.

## C6 F2 product-contract crosswalk review — 2026-10-31

Static review only. Crosswalk SHA-256: `007f63ce4531f65e2cc9c70fc4ef1b60a38f12cddbf3c7a40cdfc3df655f3e8f`. All six source hashes listed by the crosswalk were recomputed and match its values: daily forecast service, label repository, Robyn API, stock analysis template, forecast service tests, and API contract tests. No tests or imports were run; no service/Qlib/database was accessed.

### Semantic mapping findings

- **Confirmed at code-contract level:** UI calls `POST /api/daily-forecast`; API also exposes `GET /api/daily-forecast/:forecast_id` for the committed snapshot and event/label record. The service declares `close-session-return-v1`, `C[t+h]/C[t]-1`, horizons 1/2/3. The repository validates a mature label against the snapshot horizon target date and recomputes actual return from actual close divided by anchor close minus one. This supports closing the static API/UI and formula mapping item, subject to product-owner acceptance of the target semantics.
- **Calendar mapping is accurate but conditional:** `_calendar_targets` uses the supplied calendar's `open_dates`, source/version, coverage, as-of and `complete` declaration; it marks target resolution unconfirmed if the reference is missing/incomplete or does not provide three later sessions. The code does not authenticate that calendar source or prove its open dates are authoritative. The crosswalk correctly retains calendar provenance/reconciliation as an external evidence gate.
- **Adjustment mapping is only a declaration match:** label evidence adjustment must equal the forecast snapshot's declared adjustment. This does not establish that the actual close was computed from correctly adjusted vendor bars or corporate-action history. The crosswalk accurately keeps that provenance external.
- **Maturity checks:** target date must match the snapshot horizon date; source must declare name/version, observed time, explicit completeness, and coverage through the target date; actual close is used to recompute return. These checks validate supplied claims, not their external truth. One wording overstatement in the crosswalk: exchange evidence is optional in `data_store/daily_forecast_repo.py` lines 685–691. If absent, the stored exchange is inherited from forecast snapshot context (`exchange_match_basis=forecast_snapshot_context_inherited`, lines 724–727); therefore it is not always independently source-matched. Recommend wording this as “security code and adjustment must match; exchange is checked when supplied, otherwise inherited from the forecast snapshot.”
- **F2/F3 gate distinction needs correction:** the crosswalk's opening disposition says F2 cannot freeze until calendar/price/PIT provenance gates close. This conflates contract freeze with real-data execution readiness. Its own later evidence section and F2 checkpoint distinguish them: code-semantic/UI/API crosswalk and target-generation semantics can close for F2 after independent review; independently reconciled PIT/calendar/price/feature/label source evidence is required before F3/F4 consume real data. F3 separately requires runner resource caps, no trading artifacts, and end-to-end confirmation-label isolation. Keep F2 status “pending independent approval/acceptance” if the reviewer/owner sign-off is still outstanding, but do not make actual external data acquisition a prerequisite to freezing the schema itself.

### Disposition

No mismatch was found in the six listed source hashes or the core target/API/calendar mapping. Static code-semantic mapping can close, with product-owner acceptance still distinct. The two crosswalk wording corrections above should be applied: optional exchange evidence; and separate F2 contract-freeze vs pre-F3/F4 real-source gates. External PIT universe completeness, authoritative calendar, adjusted-price/corporate-action provenance, feature availability and mature-label evidence remain unproven. No real effectiveness or Qlib conclusion follows.

## C6 F2 crosswalk correction verification — 2026-10-31

Latest crosswalk SHA-256: `d14bf3aa3336d1d2c60ee5fbbedb95479051e032276695daa0da10d523f8dde7`. Recomputed all six listed source hashes; all still match. The two prior wording corrections are now accurate: exchange evidence is optional and otherwise inherited from the forecast snapshot; F2 schema/validator freeze is separated from real-source evidence required before F3/F4 consume data.

The crosswalk's disposition is supportable as a static independent review: API/UI route mapping, code-defined target formula, 1/2/3 session horizons, target-date binding to the supplied calendar reference, and mature-label repository checks align with the inspected source. Therefore the **F2 schema/validator contract may proceed to freeze/acceptance on the static semantic mapping**, subject to the responsible owner's formal freeze decision. This is not approval of a real dataset, provider, or forecast result. Authoritative PIT membership/source completeness, exchange calendar/session truth, adjusted-price/corporate-action provenance, feature availability, and mature-label source/receipt evidence remain gates before real data use in F3/F4; F3 runner caps, trading-artifact prohibition, and confirmation-label isolation remain separate execution acceptance items.

No tests, imports, services, Qlib, or database were run/read for this verification. No runtime source was modified.

## C6 F3 matrix / F5 product decision review — 2026-10-31

Read-only review. The 46-scenario C6-F3-00 matrix is present in the Army thread final response, not as a separately hashed artifact. The local `C6_F3_OFFLINE_SAFETY_ACCEPTANCE_MATRIX_DRAFT_20261031.md` is a different 18-fixture-family draft (SHA-256 `99746d0fcc0a4f741401147bac8fe25c6593f0c94907c915db4b3dffc1f42b4b`); it explicitly leaves the instantiated case denominator unset. Do not conflate 46 matrix scenarios with the 18 fixture families or an executed-test count.

### Current reference hashes checked

- F3 offline matrix local 18-family draft: `99746d0fcc0a4f741401147bac8fe25c6593f0c94907c915db4b3dffc1f42b4b`
- F3 Linux preflight design: `958af5678262183b52838fda7de4d15cd60205ee4c14b452f915a3b268583fb3`
- F3/F4 input intake checklist: `3fa42e60da134125aca82bdc5ebfad0a96c8374cf27541016ff4701f6ce6e7d2`
- Current C6 execution plan: `52fa34364cb3a9ac789e1c60d76941b3f040a42d45a37ed055c049da258ba451`
- Frozen F2 contract schema v1: `e4cbdb849173038bf10007fa88ea5f0dd0be0dcf4437442a7bce1bc12b427600`
- F2 freeze record: `b92a03454cbb480da5c3376afc9b4ac1e4ff4b17042c76a515d718e8d6a51ba2`
- F2 product crosswalk: `d14bf3aa3336d1d2c60ee5fbbedb95479051e032276695daa0da10d523f8dde7`
- F5 product-semantics decision draft: `ee5b605fee1a8370325a553df30d57772cf67c56b20e3ac36b644847b7d86557`

The F5 draft's four current production-source hashes were independently recomputed and match the target hashes in that draft (the production root was read-only). They differ from the isolated-copy hashes recorded by the F2 crosswalk, as the draft correctly warns. Static search of the current production tree found no `/api/daily-forecast` route or page call. The production service declares `daily-close-target-v1`, `C[t+h]/C[t]-1`, horizons 1/2/3, takes caller-supplied target dates and marks them confirmed only with `calendar_confirmed` and a calendar reference; otherwise dates are unconfirmed or provided-unverified. The existing page calculates its three-day historical/volatility scenario locally. These facts support the F5 draft's warning not to claim C6 is integrated into current production UI/API.

### 46-scenario matrix review

- **Count:** The Army answer lists S01–S46 contiguously; 46 is the correct count of listed scenario IDs. It is a planned acceptance denominator, not a test-case count or pass result. The distinction from data-row denominators and the need to expand/update the denominator for variants are correctly stated.
- **Coverage present:** The list covers artifact hash mismatch, attempted source/input writes, path traversal/symlink escape, output-root escape/overwrite, network-none, non-root identity, CPU/memory/PID/file-size/time limits, fit/tune confirmation-label denial and evaluator-stage access, forbidden portfolio/order/fill/P&L artifacts, approval binding mismatches, expiry/replay, and failed-run non-reuse. The answer explicitly says no scenarios were executed and synthetic container execution needs a distinct exact approval; it does not grant a run.
- **Required matrix fixes before freezing:** (1) S01 does not explicitly name the frozen F2 contract hash, despite it being an artifact in the freeze record; assert the actual contract hash against the trusted freeze record. Also anchor the freeze-record/checkpoint values in a signed/otherwise trusted approval or manifest, rather than letting a mutable record validate itself. (2) Add an atomic concurrent-claim race case: two simultaneous claim attempts for the same approval must yield exactly one winner and one rejection; sequential replay S44 does not test the preflight's atomicity requirement. (3) Add a missing-local-image / pull-policy test: execution must fail before container start and must not pull/install an image; network-none inside an already-started container does not prevent a host-side pull. (4) Add a request-budget-over-manifest case independent of approval-field mismatch: reject before execution even if a syntactically valid approval or caller requests a higher CPU/memory/PID/file/time budget.
- **Authorization sequencing:** The matrix correctly records that the preflight design requires a real-data bundle before runner implementation while the execution plan describes a synthetic F3 exit; it leaves the sequencing decision open and limits current work to static review/fixture design. Keep this conflict unresolved until the owner explicitly chooses a scoped synthetic-only runner card or the data-first route. Passing static preflight or possessing a valid signature from an earlier C5 process is not F3 run authorization; any actual synthetic container invocation needs its own exact, fresh, one-use approval.

### F5 draft review

The draft's decision items are appropriately framed as unresolved user choices: product goal/run type; prediction anchor; horizon semantics; raw/qfq/hfq adjustment and provider/corporate-action provenance; missing-state display; output boundary; and page placement/access. Options A (stay offline), B (read-only research-run summary), and C (map to P3 only after an explicit versioned adapter) are concrete and non-presumptive. The recommendation to evaluate B before C is consistent with the observed lack of production C6 API/UI integration and the semantic-version gap. It correctly states that F2 validation alone cannot produce predictions or authorize integration, and keeps user confirmation and implementation approval separate.

### Disposition

F2 schema/validator is now explicitly frozen as a local research-contract baseline; this does not freeze/approve real data, Qlib execution, F4 effect, or F5 rollout. The 46-ID plan is directionally comprehensive and authorization-safe but is not freeze-ready until the four coverage/anchor items above are resolved and saved as a hashed matrix artifact. All real PIT/source, calendar, adjustment/corporate-action, feature/label lineage and data-use terms remain external gates before real data use. No tests, imports, services, Docker/Qlib, network, or DB were run/read.
