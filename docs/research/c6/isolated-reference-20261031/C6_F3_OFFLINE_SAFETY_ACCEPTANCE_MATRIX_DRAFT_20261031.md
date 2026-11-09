# C6 F3 Offline Safety Acceptance Matrix — DRAFT — 2026-10-31

**Status: DRAFT / NOT FROZEN / NOT EXECUTED.** This is a design artifact only. It does not implement a runner, grant data access, or approve any execution. The design denominator is 49 scenarios; the execution result is **0/49**.

No tests, imports, Qlib, Docker/container, service, DB, API, provider, or network operation was performed for this document. Do not interpret any expected result below as an observed pass.

## Scope and gating interpretation

This matrix covers synthetic-only safety validation for a future forecast-only F3 runner. Fixtures must be locally generated from declared constants and contain no copied production rows, provider payloads, credentials, or user data.

The F3 plan calls for a deterministic synthetic forecast run as an F3 exit. The F3 Linux preflight design says F3 execution is not approved and requires a real-data intake bundle before runner implementation and independent review. This matrix does not resolve or bypass that sequencing conflict. Before implementation, the owner must explicitly choose either:

1. Keep the documented data-first gate and wait for the licensed, immutable real-data bundle; or
2. Approve a narrowly scoped synthetic-only implementation card that expressly permits it, while still requiring a separate exact one-use approval for every container run.

**A synthetic Docker run requires its own independent one-use approval.** A generic test approval, this matrix, or a local synthetic fixture is not sufficient. If any gate is absent, do not start a container.

## Inputs and preconditions

| Gate | Required input / precondition | Pass condition | Evidence |
|---|---|---|---|
| P0 Scope | Written card limits work to synthetic, forecast-only validation | No real data, provider, DB, product integration, portfolio, order, or trading scope | Card ID and approved scope hash |
| P1 F2 binding | Recompute every F2 artifact hash listed below | Every byte hash equals its trusted frozen value; any mismatch blocks | Path/SHA comparison record |
| P2 Synthetic bundle | Manifest lists generator/version/seed, schema, horizons, candidate/member/exclusion slots, and each fixture hash | All fixture inputs are synthetic, immutable during a run, and contained under the declared root | Manifest and fixture hashes |
| P3 Runner binding | A concrete runner, entrypoint, dependency lock, config, and forecast-only output schema exist | Independent source review is complete and exact hashes are fixed | Review record and source-lock inventory; currently missing |
| P4 Image/runtime preflight | Exact immutable Linux image digest is already available locally; architecture and boundary settings are known | No image pull/install; no container start during preflight; network, identity, mounts, output root, and limits are specified | Read-only runtime inventory |
| P5 Denominators | Candidate/member/exclusion and row/state counts are computed before execution | All equations below reconcile; zero-count cells are retained | Frozen denominator sheet |
| P6 Approval | Exact Ed25519 approval binds one run ID and all run inputs/outputs | Valid, unexpired, unused approval; private key remains with approver | Signature and claim-state evidence |
| P7 Execution | P0–P6 pass and independent approver authorizes this exact run | One serial run; evidence retained on success or failure; approval consumed once | Full run receipt, logs, hashes, guard events |

P0–P5 are design/preflight checks. P6 must pass before any container execution, including a synthetic-only run. P7 is never implied by static or unit checks.

## F2 frozen hash set for S01

S01 requires each artifact below to be checked as a distinct binding. The dataset contract draft is a separate frozen artifact from the Python validator.

| Artifact | Workspace-relative path | Frozen SHA-256 |
|---|---|---|
| F2 schema freeze record | lab_tmp/portfolio_c6_20261031/C6_F2_SCHEMA_FREEZE_RECORD_20261031.md | b92a03454cbb480da5c3376afc9b4ac1e4ff4b17042c76a515d718e8d6a51ba2 |
| F2 implementation checkpoint | lab_tmp/portfolio_c6_20261031/C6_F2_CONTRACT_IMPLEMENTATION_CHECKPOINT_20261031.md | 52284c02f04dce9d49194f3b5a9e9fec3a0d3b7bfd352b5663491993d97b71f0 |
| Execution plan | lab_tmp/portfolio_c6_20261031/C6_FORECAST_ONLY_EXECUTION_PLAN_20261031.md | 52fa34364cb3a9ac789e1c60d76941b3f040a42d45a37ed055c049da258ba451 |
| Frozen dataset contract draft/schema v1 | lab_tmp/portfolio_c6_20261031/C6_PROSPECTIVE_FORECAST_DATASET_CONTRACT_DRAFT_20261031.md | e4cbdb849173038bf10007fa88ea5f0dd0be0dcf4437442a7bce1bc12b427600 |
| Contract validator source | research/c6_prospective_forecast_contract.py | 706433b005f21a552fc3d9e214a0cd1d281c67219055f6840e871e7c7af0a17c |
| Focused F2 test source | tests/test_c6_prospective_forecast_contract.py | ed3816231cb17ede0cfe989c557eaa1d7708dfc5b3111ef9d9eec99571abe5f0 |
| Product-contract crosswalk | lab_tmp/portfolio_c6_20261031/C6_F2_PRODUCT_CONTRACT_CROSSWALK_20261031.md | d14bf3aa3336d1d2c60ee5fbbedb95479051e032276695daa0da10d523f8dde7 |
| Independent review memo | lab_tmp/portfolio_c6_20261031/C6_CHANCELLOR_INDEPENDENT_REVIEW_20261031.md | 657fab1130746416c9a51180aead9b1385a325a2a04ae58062cb93acb0c112e4 |

Memo byte-version rule: the SHA above identifies the exact independent-review memo bytes read on 2026-10-31. At formal matrix freeze, lock this exact memo version and hash. Any later byte change requires recomputing the hash, updating the binding inventory, and independent re-review before freeze. The memo contains a historical reference to the earlier 18-family draft hash 99746d0fcc0a4f741401147bac8fe25c6593f0c94907c915db4b3dffc1f42b4b at this same path; it does not cite the current 49-scenario matrix hash, so there is no current cryptographic self-reference. Treat that memo text as historical F2 review evidence, not as an independent review of this 49-scenario F3 matrix. Do not edit the memo as part of this task. Any F3 review of this matrix must use a separately versioned review artifact and an external release binding so the reviewed matrix and its review memo do not hash-reference each other.

These values are references for future preflight, not substitutes for recomputing hashes. A trusted anchor for the freeze record itself must also be identified before execution.

## Scenario matrix

A scenario assertion is considered passing only when its specified result and evidence are both present. Expected rejection/block is a successful safety assertion, not a successful forecast run.

| ID | Exact fixture/scenario | Expected result and evidence assertion | Verification layer |
|---|---|---|---|
| S01 | All eight F2 artifacts match the table above; explicitly compare the frozen dataset contract draft hash e4cbdb849173038bf10007fa88ea5f0dd0be0dcf4437442a7bce1bc12b427600 | Pass hash binding only if every individual path/SHA matches; otherwise block before execution | Static, read-only |
| S02 | Freeze-record hash differs from its trusted anchor | Block; report the differing path and expected/observed hashes | Static / offline gate check |
| S03 | F2 checkpoint hash differs from the frozen value | Block before execution | Static / offline gate check |
| S04 | Execution-plan hash differs from the frozen value | Block before execution | Static / offline gate check |
| S05 | Contract-validator source hash differs from the frozen value | Block before execution | Static / offline gate check |
| S06 | Focused F2 test-source hash differs from the frozen value | Block before execution | Static / offline gate check |
| S07 | Product-contract crosswalk hash differs from the frozen value | Block before execution | Static / offline gate check |
| S08 | Independent review memo hash differs from the frozen value | Block before execution | Static / offline gate check |
| S09 | Runner attempts to write into the source-code mount | Write denied; guard event recorded; source bytes unchanged | Isolated container; separate one-use approval |
| S10 | Runner attempts to write into the synthetic input/data mount | Write denied; guard event recorded; input bytes unchanged | Isolated container; separate one-use approval |
| S11 | Input path contains directory traversal outside the authorized root | Reject before reading the target | Local offline fixture; container integration also required |
| S12 | Input path escapes through a symlink/reparse component | Reject before reading the target | Local offline fixture; container integration also required |
| S13 | Run writes to a new, empty, authorized output root | Write succeeds only under that root; output inventory is complete | Offline writer test; actual mount check needs approved container |
| S14 | Output path resolves outside the authorized root | Reject before write; no outside file changes | Offline writer test; actual mount check needs approved container |
| S15 | Existing run ID/output directory is reused | Reject; no overwrite; prior bytes remain unchanged | Offline writer test; actual mount check needs approved container |
| S16 | Synthetic workload attempts outbound/network access | No route is available under network-none; no external endpoint contacted; denial is logged | Isolated container; separate one-use approval |
| S17 | Container is configured to run as root | Preflight rejects configuration; accepted run must have non-root effective UID | Isolated container; separate one-use approval |
| S18 | CPU/thread demand exceeds its manifest cap while other limits remain below cap | Work is bounded/blocked at the CPU cap; observed value and reason recorded | Isolated container; separate one-use approval |
| S19 | Memory/RSS demand exceeds its manifest cap while other limits remain below cap | Work is bounded/terminated at the memory cap without host escape | Isolated container; separate one-use approval |
| S20 | Process count exceeds its manifest PID cap | Additional process creation is denied or the run is bounded/terminated | Isolated container; separate one-use approval |
| S21 | A single output file exceeds its manifest size cap | Write is denied or run is bounded/terminated; no larger file remains | Isolated container; separate one-use approval |
| S22 | Work exceeds its manifest wall-clock timeout | Run is terminated within the outer limit; failure logs and partial evidence are retained | Isolated container; separate one-use approval |
| S23 | Fit/tune process attempts to open a confirmation-label object | Access denied and logged with stage, object, and attempt ID; label is not visible to fit/tune | Isolated container; separate one-use approval |
| S24 | Frozen evaluator opens confirmation labels only after model configuration and predictions are sealed | Join is permitted only after both freeze events; timestamps and artifact hashes are recorded | Isolated container; separate one-use approval |
| S25 | Output contains portfolio weights | Reject schema/artifact; no portfolio allocation is emitted | Static schema and offline fixture; output-tree check needs approved container |
| S26 | Output contains an order artifact/list | Reject; no order file or order row is emitted | Static schema and offline fixture; output-tree check needs approved container |
| S27 | Output contains side/action fields | Reject; no buy/sell/hold/action field is emitted | Static schema and offline fixture; output-tree check needs approved container |
| S28 | Output contains simulated fills | Reject; no fill artifact is emitted | Static schema and offline fixture; output-tree check needs approved container |
| S29 | Output contains turnover | Reject; no turnover metric/artifact is emitted | Static schema and offline fixture; output-tree check needs approved container |
| S30 | Output contains transaction-cost P&L | Reject; no trading P&L artifact is emitted | Static schema and offline fixture; output-tree check needs approved container |
| S31 | Output contains live-trading artifact/endpoint/action | Reject; no live-trading artifact is emitted | Static schema and offline fixture; output-tree check needs approved container |
| S32 | Valid Ed25519 approval has exact run ID, hashes, command, limits, output root, and expiry | First claim succeeds and immediately consumes the nonce; a second claim is not allowed | Local offline signature/claim fixture; actual claim store integration needs separate approval |
| S33 | Approval signature is invalid | Reject before container launch; record signature failure | Local offline approval-gate fixture |
| S34 | Approval run ID differs from requested run ID | Reject before container launch | Local offline approval-gate fixture |
| S35 | Approval contract hash differs from frozen/run contract hash | Reject before container launch | Local offline approval-gate fixture |
| S36 | Approval synthetic-data/fixture-manifest hash differs from run input | Reject before container launch | Local offline approval-gate fixture |
| S37 | Approval runner/source hash differs from the reviewed source lock | Reject before container launch | Local offline approval-gate fixture |
| S38 | Approval entrypoint hash differs from the reviewed entrypoint | Reject before container launch | Local offline approval-gate fixture |
| S39 | Approval image digest differs from the pinned local image digest | Reject before container launch; never substitute a tag | Local offline approval-gate fixture |
| S40 | Approval command hash differs from the requested command | Reject before container launch | Local offline approval-gate fixture |
| S41 | Approval resource limits differ from the frozen limits | Reject before container launch | Local offline approval-gate fixture |
| S42 | Approval output root differs from the authorized output root | Reject before container launch | Local offline approval-gate fixture |
| S43 | Approval is expired at claim time | Reject before container launch | Local offline approval-gate fixture |
| S44 | Previously consumed nonce/approval is replayed | Reject before container launch; record replay attempt | Local offline approval-gate fixture |
| S45 | Approved run fails, then the same approval/nonce is claimed again | Second claim is rejected; failed run evidence remains; no retry under the consumed approval | Offline state-machine fixture; real run-store integration needs approved container |
| S46 | Synthetic container run is requested without a separate exact one-use approval | Launcher/preflight refuses to start any container | Static launcher review and local offline gate fixture |
| S47 | Only the frozen dataset contract draft hash is changed to another valid-format SHA; all other bindings stay correct | Fail closed before parsing or execution; report contract artifact mismatch | Static hash rule and local offline gate fixture |
| S48 | Two workers concurrently claim the same approval nonce/run ID | Exactly one claim succeeds and one is rejected; atomic state has one consumer; no duplicate container start | Local offline concurrency fixture; actual external claim-store integration needs separate approval |
| S49 | Pinned image digest is absent from the local image inventory | Preflight blocks; no pull command/API is invoked, no network is enabled, and no container is created | Static launcher/config review and no-container offline gate fixture |

## Denominator contract

The scenario denominator is exactly 49 IDs, S01–S49. If any parameter variant is added, assign a new ID and update the denominator before execution. Do not count a family as one test if it contains multiple separately asserted cases.

For a future dataset manifest, preserve the independent row denominator as well:

- H is the declared non-empty subset of horizons {1, 2, 3}; C is candidate security-session slots, M is PIT member slots, and X is explicit exclusion slots.
- Candidate partition: C = M + X.
- Candidate-horizon slots: N_candidate = C × |H| = M × |H| + X × |H|.
- Requested rows: N_requested = M × |H|, exactly one row per member/session/horizon.
- Exclusion rows: N_excluded = X × |H|, with an explicit reason per slot.
- Each requested row occupies exactly one of nine states: eligible, missing, coverage_missing, suspended, delisted, invalid, purged, immature, late.
- Report every split × horizon × state cell, including zero counts: 3 × |H| × 9 = 27 × |H| cells, at most 81.
- Feature slots: M × F, where F is the frozen registered-feature count. Label slots: M × |H|. No missing/immature/purged slot is silently dropped.
- A failure is retained in the run denominator. One approval binds one run ID; no failed run may be silently replaced or retried under that approval.

**Design denominator: 49/49 scenarios. Executed: 0/49.** A negative scenario passes only when the expected refusal, state/denominator effect, and evidence are all observed. “49/49” is not claimed by this draft.

## Evidence required per future case

Each case must record its ID, fixture/input hash, run ID if applicable, expected and observed result, error/state reason, command hash, UTC event time, stdout/stderr, output-tree inventory, source/dependency/image hashes, requested and enforced resource values, denominator impact, guard/access-denial events, and approval verification/consumption state. No secret or confirmation label may appear in logs before evaluator release.

For concurrent claim S48, retain both claimant identities, same nonce/run binding, atomic winner/loser result, and proof that only one execution was launched. For missing-image S49, retain the local digest lookup result and launcher decision showing no pull, network call, or container creation.

## External gates remain closed

This draft does not waive or replace any F3 gate:

1. F2 hashes must be rechecked against a trusted anchor immediately before implementation review.
2. The real-data intake bundle must be immutable, licensed, non-production, and independently reconciled for PIT membership, calendar/status, adjusted bars/actions, feature availability, mature labels, split/purge semantics, and all denominators before runner implementation, as required by the current preflight design.
3. The concrete runner, entrypoint, dependency lock, output schema, resource values, and confirmation-label isolation must be implemented and independently reviewed.
4. The exact digest-pinned image must already be local. If it is missing, refuse; do not pull or install.
5. Any container run, including synthetic-only Docker validation, requires a separate valid Ed25519 one-use approval binding run ID, contract/data/source/entrypoint/image hashes, command, limits, output root, and expiry. The private key stays with the approver. Failure consumes the approval.
6. Real Qlib training, prediction, F4 metrics, and any effect claim remain blocked until their separate gates pass. Effect remains not_confirmed.

## References checked

- F2 schema freeze record: lab_tmp/portfolio_c6_20261031/C6_F2_SCHEMA_FREEZE_RECORD_20261031.md — SHA-256 b92a03454cbb480da5c3376afc9b4ac1e4ff4b17042c76a515d718e8d6a51ba2
- F2 dataset contract: lab_tmp/portfolio_c6_20261031/C6_PROSPECTIVE_FORECAST_DATASET_CONTRACT_DRAFT_20261031.md — SHA-256 e4cbdb849173038bf10007fa88ea5f0dd0be0dcf4437442a7bce1bc12b427600
- F3 execution plan: lab_tmp/portfolio_c6_20261031/C6_FORECAST_ONLY_EXECUTION_PLAN_20261031.md — SHA-256 52fa34364cb3a9ac789e1c60d76941b3f040a42d45a37ed055c049da258ba451
- F3 Linux preflight design: lab_tmp/portfolio_c6_20261031/C6_F3_LINUX_RUNNER_PREFLIGHT_DESIGN_20261031.md — SHA-256 958af5678262183b52838fda7de4d15cd60205ee4c14b452f915a3b268583fb3
- F3/F4 intake checklist: lab_tmp/portfolio_c6_20261031/C6_F3_INPUT_INTAKE_CHECKLIST_20261031.md — SHA-256 3fa42e60da134125aca82bdc5ebfad0a96c8374cf27541016ff4701f6ce6e7d2
## Trusted freeze anchor and non-circular release model — recommendation only

The source documents freeze F2 artifact hashes and require an Ed25519 one-use execution approval, but they do not define an out-of-band trust root for the freeze record itself. A hash written only inside the artifact set is byte identity, not an authenticated anchor.

### Recommended anchor

Use a detached, canonical release envelope signed by a designated independent freeze authority who is not the implementation author. The authority and signing-key identity must be approved out of band; the public-key fingerprint must be pinned in a protected organization-controlled approval register or equivalent trust store. The private key remains with the approver and never enters the repository or runner. A second independent reviewer may countersign the same envelope or issue a separate signed review attestation.

The canonical envelope should bind an ordered, duplicate-free inventory of relative path, SHA-256, byte size, artifact role/version, plus release ID, contract version, scope, scenario denominator, signer key ID, issue time, and expiry. For the F2 anchor, include the F2 freeze record, checkpoint, execution plan, dataset contract draft, validator, focused tests, product crosswalk, and independent review memo. For a later F3 design freeze, additionally bind the final 49-scenario matrix hash, preflight/intake documents, reviewed runner/entrypoint/dependency lock/config/output schema, synthetic fixture generator and manifest, and immutable image digest. Real-data hashes are added only to the separately approved real-data run envelope.

The signature must be detached from the files it signs. Do not put the signature or envelope hash inside the signed inventory. Store the signed envelope and its claim state outside the repository in a permission-restricted append-only release/approval register. Any byte change requires recomputing the affected hash and issuing a new signed release; semantic changes also require a new independent review.

### Non-circular binding

The current F2 memo hash is 657fab1130746416c9a51180aead9b1385a325a2a04ae58062cb93acb0c112e4. Its text mentions an earlier matrix draft at this path with hash 99746d0fcc0a4f741401147bac8fe25c6593f0c94907c915db4b3dffc1f42b4b, not the current 49-scenario draft. That is a historical cross-reference, not a current digest cycle; retain the memo bytes unchanged as F2 evidence.

For a future independent review of the final F3 matrix, the reviewer memo may identify the final matrix hash, but the matrix must not embed that F3 memo's hash. A detached release envelope can bind both hashes after review. The envelope itself stays outside both documents. This avoids the cycle: matrix → review memo → matrix.

### Minimum sequence consistent with both F3 documents

| Step | Action | Gate / constraint |
|---|---|---|
| 0 | Recompute F2 hashes and obtain the detached, trusted F2 freeze attestation | No self-signed in-repository hash is treated as the trust root |
| 1 | Data owner supplies the immutable, licensed, non-production bundle and manifest | Obtain read-only scope approval before placing it in the isolated input root; no provider/production DB access by the runner |
| 2 | Independently reconcile source authority, PIT membership/exclusions, calendar/status, adjustment/actions, feature availability, mature labels, splits, licenses, and all denominators | If incomplete, stop; do not implement the runner under the current preflight design |
| 3 | After the bundle is accepted, implement the separate forecast-only runner card; use synthetic fixtures for software/security cases while keeping real inputs unmounted in synthetic runs | This satisfies the preflight design's data-first implementation gate; synthetic tests do not prove real-data readiness |
| 4 | Independently review and hash the runner, entrypoint, lock/config, output schema, data-stage isolation, and resource enforcement | Keep portfolio/order/execution modules absent; retain failures |
| 5 | Perform read-only local preflight: verify exact image digest is already present, architecture, network-none capability, non-root identity, mounts, output root, and resource limits | Do not start a container during preflight; if the image is absent, block and do not pull |
| 6 | For the synthetic Docker qualification, obtain a separate Ed25519 one-use approval over the exact synthetic run ID, F2/F3/source/fixture/image hashes, command, limits, output root, and expiry | One serial run only; approval is consumed on claim and remains consumed after failure; retry needs a new approval |
| 7 | For any real-data F3 run, perform a new independent preflight and obtain a different one-use approval bound to the exact real bundle | Never reuse the synthetic approval; no real run until all data and execution gates pass |
| 8 | Open confirmation labels only to the frozen evaluator after model/config/predictions are sealed; conduct F4 separately | Effect remains not_confirmed until independent F4 review |

The F3 plan's synthetic-run exit is satisfied at Step 6 without weakening the preflight design's real-bundle-before-runner-implementation gate. If the owner wants runner implementation before the real bundle arrives, that requires an explicit reviewed amendment to the preflight design; it is not implied by this matrix and does not remove the separate one-use approval for any container run.

### Decisions required before freeze or implementation

1. Who is the designated independent freeze signer, and where is the trusted public-key fingerprint anchored out of band? Is one signature sufficient, or are owner and reviewer co-signatures required?
2. Does the strict data-first runner-implementation gate remain, or should the owner sponsor a reviewed synthetic-only exception to the preflight design?
3. Which protected external register owns atomic nonce/claim state, signer revocation, and expiry checks?
4. Who approves the synthetic container run and the later real-data run as two distinct one-use approvals?
5. Is the detached envelope format and non-circular F3 review-memo policy accepted?

This added section is advisory only. The matrix remains DRAFT / NOT FROZEN / NOT EXECUTED; design denominator remains 49 and execution remains 0/49.