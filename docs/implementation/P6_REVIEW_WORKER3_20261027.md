# P6 Worker 3 review — time lineage, splits, targets, and denominators

Date: 2026-10-27 (Asia/Shanghai)

## Scope and reviewed hashes

Read-only review of the frozen base task card and Rev 2–6 addenda against the current adapter and runner. Scope: input time lineage, date split and purge guards, target definitions, and request denominator/reporting. No implementation files were changed and no tests/runners were executed.

| Artifact | SHA-256 |
|---|---|
| `docs/implementation/P6_TASK_CARD_20261027.md` | `D992EDFCB89A4D8F33449F206DF14C2C84D8F29B56E8EDFEE5748309387223EC` |
| `docs/implementation/P6_TASK_CARD_REV2_20261027.md` | `A7143CB3ABD39913DCF63E0CDD48CB1B7E0DFD3703DA59722D922F63C8B137BC` |
| `docs/implementation/P6_TASK_CARD_REV3_20261027.md` | `CE0770D5FD11E62AE76C363CF4221C737B81565B54D9A9ED97A27753755FBFA3` |
| `docs/implementation/P6_TASK_CARD_REV4_20261027.md` | `0E58FB2F9BD2E8C1D616A3B9B21A96EF821CDC6906FC2EB8ABA6C81F819747C1` |
| `docs/implementation/P6_TASK_CARD_REV5_20261027.md` | `69B0B2C2036F44EF9575B3F2FE0E12B04B3E20E728CE2F640FC51E77035A20F2` |
| `docs/implementation/P6_TASK_CARD_REV6_20261027.md` | `09B324A3BE2B238CBAEE535B085A52258CCD2544606C4E90004CBF90A823FF28` |
| `research/qlib_adapter.py` | `945A2615600DE93E147C1B916452B36F31D81B57A28D345AEC275B8546C9B521` |
| `research/qlib_runner.py` | `AB854AA868AD62E1BA8B254692ACFB341FD282877A25E68743389285A0F5B31A` |
| `research/requirements-qlib.lock` | `1586670919065721C1E8F5509930B2CC819B5C946B7543CBDDFA7CAEBD00D52E` |

## Prior P1 disposition

1. **Point-in-time availability: resolved under Rev 2.** Each row now requires `available_at <= sample_origin_at`; sample origin must match the sample trading date and cannot be after batch prediction/generation time. The row trading date is also bounded by `data_as_of.date()` (`qlib_adapter.py`, lines 197–207 and 397–402).
2. **Date split, horizon purge, and training cutoff: resolved under Rev 2 and Rev 6.** The adapter validates ordered train/validation/confirmation intervals, requested date and row split membership, and same-day split consistency. Daily label ends are checked against the actual trading calendar at h sessions. Confirmation-window contact from train/validation is rejected; split-boundary and training-cutoff crossings are retained as `purged` with distinct reasons (`qlib_adapter.py`, lines 284–345 and 380–460). Train rows whose sample date or label end exceeds `training_end` are purged as `training_cutoff_exceeded`.
3. **Fixed request denominators: resolved under Rev 4 and Rev 6.** `requested_dates` and frozen members define the complete expected slot set. Missing rows/dates receive explicit dispositions, manifest-invalid inputs report an unknown denominator, and the runner uses the adapter's dispositions as authoritative and recomputes only totals (`qlib_adapter.py`, lines 275–282 and 550–758; `qlib_runner.py`, lines 181–238). Per-state totals are checked against the full request count.
4. **Full rank-date rejection: resolved under Rev 3/4/6.** Missing/duplicate members, non-available status, and invalid key market data prevent ranks for the affected date while retaining one disposition per frozen member. Healthy dates remain eligible. Runner slot accounting preserves the adapter's full disposition census (`qlib_adapter.py`, lines 592–681; `qlib_runner.py`, lines 181–238).
5. **Immutable run IDs: resolved under Rev 5.** Exclusive directory reservation and non-replacing atomic publication prevent overwriting an existing run; duplicate IDs use `RUN_ID_ALREADY_EXISTS` without writing a failure record against that ID (`qlib_runner.py`, lines 328–424).
6. **Persisted model-execution blocker: resolved under Rev 6.** Run records always persist `implementation_blockers: ["MODEL_EXECUTION_NOT_IMPLEMENTED"]` and include it in `error_codes`, including when Qlib is unavailable (`qlib_runner.py`, lines 255–304).

## Target and reporting contract checks

- `daily_return` accepts only h=1/2/3 and the exact target string `close[t+h]/close[t]-1`. The declared calendar is ordered and hash-checked; every requested date must have a known h-session target date, and each row's `label_end_date` must match it (`qlib_adapter.py`, lines 305–345). Targets remain decimal returns.
- `cross_section_rank` uses frozen same-day membership and exposes `rank_score`/`rank_position` in its output contract. No probability field or score-to-probability conversion is present (`qlib_adapter.py`, lines 729–738).
- Rev 4/6 accounting derives requested slots from `len(universe_members) × len(requested_dates)`, creates dispositions for absent rows, preserves rejected/missing/purged/immature/blocked slots, and keeps counts additive. The runner rejects malformed adapter dispositions instead of silently inferring a smaller denominator (`qlib_runner.py`, lines 150–238).
- Current code and run records remain fail-closed: Qlib absence and unenforced resource limits block the run; implementation status is separately recorded. This is scaffold acceptance only and does not confirm model effectiveness.

## Review disposition

P0: none found.

P1: **none unresolved in this review scope.** All previously reported P1 findings are closed by Rev 2–6 and the reviewed implementation hashes above. No tests or runners were executed. Effect status remains `not_confirmed`.
