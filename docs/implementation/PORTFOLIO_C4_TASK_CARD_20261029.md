# Portfolio C4 implementation task card — 2026-10-29

Status: FROZEN / implementation may begin. C1, C2, and C3 are accepted local engineering packages. C4 is the only active package. Do not start C5 or C6. No test/import/runner is authorized until all sources stop, independent review closes, the lead freezes the C4 lab bundle, and the supervisor issues a new exact one-shot approval.

## Authority and frozen basis

This card freezes `lab_tmp/portfolio_c4_20261029/c4_interface_test_proposal.md` SHA-256 `DB03F1E9F0374D9B3C3E5CE8AA52F017A0AB52FD1E83CA00179F310EB260E1BB`, subject to the explicit decisions below. Strategy plan SHA `51A94F859D909E13F0E37D8ED6D458E6E4DEC8DBA6608C6B35CC9EF940647ACE`; C1 card `114873F41EF0B66D18E3C453F4F22374D531DB223F428DB4375A27886752887F`; C2 card `147CE043331FEC57614546124306B19C0FBD21CBB5AB6023133AD6C9FEA699DB`; C3 card `9AD2DF97AAF355D5D39576F8691700D408E1B8D8C09CC5B1EC1DE2730E55B14B`; C3 accepted run `C3-c7be111cbbcb5529c2790da1`, 25/25 pass, no skips, guard clean. The implementation ledger must be read at dispatch time and its then-current SHA recorded.

C4 only implements local research contracts. All prediction/effect values remain `effect_status=not_confirmed`; `external_gate=pending`. Nothing produced may be used for trades, recommendations, allocation changes, or claims of validated coverage/success.

## Explicit decisions resolving proposal questions

1. Keep two distinct actualization paths: (a) evidence-backed actual/recorded fills and net realized P&L, only when such events exist; (b) clearly labeled synthetic/research simulation using a separately declared next-tradable-time and fill/cost assumption. Never substitute one for the other. C4 tests use synthetic fixtures only; no real fills or returns are fetched.
2. The existing `data_store/daily_forecast_repo.py` is a read-only injected evidence source. C4 may read snapshots/events through an injected reader and must validate identity, hash, schema, code, as-of, availability/receipt/observation times, horizon, target date/definition, units and price basis. It must not modify, wrap by copying, or claim compatibility when required provenance is absent; return incompatible/incomplete with full denominators.
3. Calendar, corporate-action/adjustment basis, cash return, and cost schedule must be explicit versioned inputs with source and effective time. Unknown/missing values fail closed as incomplete; no implicit zero cash yield, zero costs, default calendar, or guessed adjustment. A source-incompatible member cannot enter a complete portfolio forecast.
4. Portfolio storage is an explicitly rooted local append-only file repository with atomic commit/verification and contained temp/lock/output paths. No DB, migration, Qlib, service, provider, account, or network integration in C4. CLI is offline and uses explicit input paths/root only.

## Exclusive ownership and baseline

The three targets were absent at freeze. Recheck absence immediately before each owner starts. A non-absent baseline or another owner touching the path is a hard stop; do not overwrite, move, or merge.

| Owner | Thread | Sole writable source path | Contract |
|---|---|---|---|
| W1 | `01a10c77-aaf7-7c12-8268-a79de9cb741d` | `analysis/portfolio/forecast.py` | Pure validation/alignment/aggregation and actualization calculations; no file, database, clock, network, model, or weight generation |
| W2 | `01a14088-916f-7363-b052-c5c783d4555e` | `data_store/portfolio_snapshot_repo.py` | Root-contained immutable snapshots and append-only events/labels; identity, hashes, idempotency, atomicity, corruption fail-closed |
| W3 | `01a16dfb-5192-7891-9d2c-6bc9b5d43e2a` | `scripts/research_portfolio.py` | Explicit-input offline CLI orchestration; calls frozen C1-C4 contracts; no duplicated business algorithms or hidden data discovery |
| W4 | `01a16dfc-4957-7153-82f8-a16865e8602d` | `docs/implementation/PORTFOLIO_C4_IMPLEMENTATION_REVIEW_W4_20261029.md` only | Independent read-only review of exact frozen hashes and errors/recovery; no code/tests |
| Lead | `01a1407b-182e-7032-8618-c11173e3962f` | `lab_tmp/portfolio_c4_20261029/**` only | Fixtures, fixed tests, guard, own runtime lock, runner, manifest, plan and run artifacts; exclusive single-process runner |
| Supervisor | current coordinator | This task card and implementation ledger | Freeze/dispatch/review/closeout only |

No changes to C1-C3 sources/cards, `daily_forecast_repo.py`, APIs/UI, policies, account/market services, dependencies or other owners' paths. Worker ACKs must confirm exact exclusive path, baseline absence, accepted C1-C3 hashes, scope, test prohibition and stop/report protocol before edits. Freeze each file and report before/after SHA + diff path list; then stop. Review only after all three sources stop.

## Frozen interface and data semantics

### Forecast and actualization

- Inputs are explicit immutable C2 allocation snapshots and per-member single-stock forecast evidence. Only C2's frozen allocation result can supply target weights. C3 HRP/reference weights are forbidden as portfolio configuration. Cash must be explicit and cash+positive security weights reconcile to 1 within the C2 contract tolerance; do not clip or renormalize.
- Complete aggregation groups by identical UTC forecast cutoff, `horizon_sessions`, target date/session-calendar, target-definition version, price-adjustment basis, and return units. Different horizons/cutoffs never merge. Input/source availability, received, and observed times after the cutoff are forbidden for point-in-time inputs.
- With fixed starting weights and no rebalance during horizon: gross scenario return is the deterministic sum of each starting security weight times its cumulative return scenario plus cash weight times explicit cash-return scenario. Estimated cost is separate and versioned; estimated net scenario is gross minus that estimate. Keep per-member contributions, total requested and compatible members, cash, cost, assumptions, and provenance. Scenario bands are not probability intervals.
- Missing, stale, invalid, mismatched, or absent forecast for a positive-weight member is never filled with zero and never marked complete. Preserve all requested portfolio/member/horizon denominators, count states/reasons and covered weight. Any subset reference calculation is separately marked incomplete and excluded from full-portfolio evaluation.
- Keep forecast return, research simulation, fill-backed realized P&L and mature target labels as distinct records. A same-close forecast cannot be filled at that already-observed close. Simulated fill paths need explicit next-tradable time, fill, cost, and cash assumptions. No fills means no realized strategy return; partial fills leave the residual unfilled/cash as explicitly declared. Holdings drift uses quantities and dated valuation inputs; never reset target weights without an explicit rebalance event and corresponding fills/costs.
- Maturity needs target date passed, a source completeness watermark through the target session, correct security/target/price basis evidence, and all required positive-weight member labels. Any missing member keeps the portfolio pending/incomplete. Late corrections append a new label version with `supersedes`; never mutate forecast/snapshot or previous label.
- Identity/hash covers all decision inputs and versions: C1 candidate/account/price snapshot IDs+hashes, C2 allocation ID/hash/schema, each forecast ID/hash, member weights/cash, horizon/target/calendar/adjustment, cost/cash assumptions, source cutoffs/availability, aggregation/research code schema/version. Any changed input or dependency version creates a new ID. Unknown request fields, duplicate IDs/events, conflicting identities, or hash mismatch fail closed.

### Repository and CLI

- Repository is an explicitly constructed local research root. `create_snapshot` is atomic and immutable; exact identical retry is idempotent; same ID with different bytes/content conflicts. `get_snapshot` verifies body hash/commit marker/identity and returns defensive deep copies. Corrupt/missing/incomplete committed data is an error; reads never repair it.
- Append-only events include fill, valuation/drift, cost, review and maturity evidence with deterministic IDs, `recorded_at` and `observed_at`, source refs/hashes and sequence/predecessor evidence. Same idempotency key + same content is idempotent; conflicting content/ID, gap, broken supersedes or hash chain rejects. New label versions supersede but retain old versions. Pagination cannot affect any total denominator or canonical hash.
- Atomicity/concurrency is bounded to the explicitly rooted local store. Canonical path checks must reject traversal/symlink escape before reads/writes. Temporary, lock, log and report paths remain under the supplied root; interrupted commits never appear successful.
- CLI exposes explicit documented commands/arguments for build, read/show, append-review and maturity evaluation as appropriate. It accepts explicit JSON and explicit repository/output roots only; it never scans files, uses environment defaults, creates an account, imports web/API/provider/database services, downloads/install dependencies, or produces trades/orders. Bad input/schema/hash/unknown flags returns structured nonzero failure and no partial writes. `show` is read-only. The report states “研究参考，不构成买卖建议/指令”.

## Fixed acceptance denominator: 32 independent slots

Exactly these 32 named nonparameterized test functions; zero skip/xfail; no reducing/combining slots. The frozen test file must name each `test_01_...` through `test_32_...` and have exactly 32 test functions.

| # | Required assertion |
|---:|---|
| 01 | Valid C2 allocation/reference accepted; HRP-only/unvalidated weights refused as configuration |
| 02 | As-of requires valid timezone-aware timestamp and canonical UTC identity |
| 03 | Equivalent timezone/order yields same identity; every decision input/hash/version change changes it |
| 04 | Post-cutoff availability/received/observed evidence is rejected |
| 05 | Different member forecast cutoffs cannot aggregate; incompatible denominator retained |
| 06 | Different horizons remain separate and cannot be merged |
| 07 | Target date/calendar/definition/unit/adjustment mismatch is incompatible |
| 08 | All positive-weight C2 members remain in requested denominator; unknown/extra/duplicate members reject |
| 09 | Missing member is not zero-filled; coverage count/weight and incomplete status correct |
| 10 | Requested/compatible/missing/invalid/rejected/truncated counts reconcile per origin and horizon |
| 11 | Two securities plus explicit cash hand-calculated gross scenario matches formula |
| 12 | Negative, cross-industry, cash and concentrated inputs aggregate exactly without clipping/renormalizing |
| 13 | Single-stock probability/bounds are not averaged or labeled portfolio probability/coverage |
| 14 | Cash yield/no-interest must be explicit and sourced/versioned/effective; missing never defaults zero |
| 15 | Estimated costs are separate/source/unit/versioned and never actual or double-counted |
| 16 | No execution at an already-known forecast close; next-tradable simulation must be explicit |
| 17 | Zero/partial fills leave residual unfilled/cash correctly; no fill evidence means no realized return |
| 18 | Fill quantity/price/fees/cash-flow realized net P&L hand calculation matches; missing fields fail closed |
| 19 | Drift calculated from quantities and dated prices; absent rebalance does not reset targets |
| 20 | Rebalance must reconcile target change, fills, cost and cash; weight-only mutation is not a rebalance |
| 21 | Future target or absent/inadequate completeness watermark stays pending/source_incomplete |
| 22 | Mature label verifies security/origin/horizon/target/source/calendar/adjustment and completeness cutoff |
| 23 | Any missing positive-weight actual/fill/cost evidence keeps portfolio maturity incomplete and full denominator visible |
| 24 | Requested/matured/pending/missing/incomplete/invalid/filled/unfilled counts reconcile exactly to original populations |
| 25 | Late/revised label appends a superseding version; previous label, forecast and snapshot bytes remain unchanged |
| 26 | Identical snapshot create is idempotent; same identity with different content conflicts, never overwrites |
| 27 | Event idempotency same key/content returns same event; conflicting key or event ID rejects |
| 28 | Concurrent/duplicate sequence append serializes safely or rejects; no loss/reordering |
| 29 | Crash/partial marker/body corruption/hash mismatch read fails closed without auto-repair |
| 30 | All source/dependency/schema/version/cutoff changes alter identity; exact dependency references are recorded |
| 31 | CLI unknown flag/bad JSON/wrong hash/corrupt root returns structured nonzero error and leaves prior records unchanged |
| 32 | Offline CLI report equals direct domain/repository identity/content; writes stay in run root; no network/child/DB/provider/order |

## Test/runner, review and acceptance gate

- Tests use deterministic synthetic records, explicit fixed timestamps, mock injected read-only forecast evidence and isolated temporary repository/output roots. No real accounts, holdings, providers, network, DB, services, production path writes, migrations, deployments or third-party optimizer calls.
- Lead alone creates `lab_tmp/portfolio_c4_20261029/**` runner/guard/manifest and an independently hash-locked runtime using the already available interpreter/dependencies; no network or install. Separate C4 approval/manifest/runtime is mandatory; never borrow a C3 token/manifest. Disable plugin autoload, constrain cache/temp/log/pytest output and all test/repository artifacts to current unique `runs/<run_id>` folder. Guard network, child processes, protected writes, symlink/traversal, outside-root mutation and pytest side effects fail closed and record counters.
- Before implementation: exact ACK and absent-file baseline. Before review: all three source hashes frozen and owners stopped; reviewer reports findings against exact hashes and closes only after reinspection. Before testing: lead's manifest/sidecar/plan and all 32 slots frozen; supervisor independently verifies hashes, scope, denominator and runner, then issues one exact single-use approval. Failure consumes approval; retain raw evidence, diagnose specific failure, fix only owned minimal path, independently review/refreeze, then request a new approval. Never retry/reuse token/change entrypoint/relax guard.
- Acceptance is 32 collected / 32 passed / 0 failed / 0 skipped / pytest exit 0, all frozen hashes match, guard counters all zero and blocked paths empty, all run artifacts in current run directory. This proves only synthetic local contract correctness. `effect_status=not_confirmed`, `external_gate=pending` stay fixed. C5 cannot begin until supervisor formally accepts C4.

## Explicit non-goals and open external gates

No C5 API/UI/web integration, actual account/market-data integration, production persistence or schema migration. No actual trade execution, order management, auto-rebalance, recommendation, external model/optimizer integration, calibrated probability/interval, mature multi-stock performance claim or success-rate improvement. Real source completeness, fills, costs, corporate actions and mature labels require separate authorized evidence gates.