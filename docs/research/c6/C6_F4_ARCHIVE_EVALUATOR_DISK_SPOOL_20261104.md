# F4 archive evaluator disk spool — 2026-11-04

## Change

`research/c6_f5_archive_evaluator.py` now writes archive-scale observed-slot keys, distinct-security keys, and scored rows into a disposable SQLite spool instead of retaining those growing collections in Python memory. SQLite page cache is capped at 8 MiB (`cache_size=-8192`); temporary sorting uses disk; only one model/horizon/anchor-date cross-section is materialized for Spearman Rank IC. The temporary database is closed and deleted in `finally`, including on evaluation errors. Existing before/after archive inventory and content digest checks remain in force.

The evaluator still retains bounded archive file metadata (maximum 100,000 snapshots) and the caller-provided requested-slot manifest; this change does not claim constant-memory operation. The result continues to state `effect_status=not_confirmed`, `acceptance_status=not_accepted`, and `claims_real_lumo_effect=false`.

## Verification

Focused suites:

```powershell
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:MKL_NUM_THREADS='1'
$env:NUMEXPR_NUM_THREADS='1'
E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest -vv -s `
  E:\lumo-trade\tests\test_c6_f5_archive_evaluator.py `
  E:\lumo-trade\tests\test_c6_f4_preregistered_slots.py `
  E:\lumo-trade\tests\test_c6_f4_confirmatory_statistics.py
```

Result: **30 passed in 20.84s**, exit 0. `py_compile` for the changed evaluator and test module also exited 0. The first attempts exited before producing a pytest summary; a diagnostic collection attempt printed repeated OpenBLAS thread-memory allocation errors. The successful retry constrained BLAS/OpenMP thread pools as shown above. The empty first log and the complete successful log are preserved at:

- `lab_tmp/c6_f4_archive_spool_20261104/focused-02/pytest.log` (empty failed-attempt capture; SHA-256 `E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855`)
- `lab_tmp/c6_f4_archive_spool_20261104/focused-02/diagnostic-collection-output.txt` (OpenBLAS allocation errors during failed collection; SHA-256 `D6155200496CD937DF334572E06D0F9E7B4FC83E15F57E38CE53A992FA2E6B1C`)
- `lab_tmp/c6_f4_archive_spool_20261104/focused-03/pytest.log` (successful run; SHA-256 `B9CBC37476AAEDB30193D25F53F6DD305C9D3C96E79CFFD0A29B6447103DA604`)

Source hashes at verification:

- `research/c6_f5_archive_evaluator.py`: `6A2C26C76DE60ABC90608385F51CA43CAC184EC11430C8BDDE629C3DBDD25C4D`
- `tests/test_c6_f5_archive_evaluator.py`: `10F8772664EF0E452932A076C4FF1A2A7248E8A0A7EE854A86E63E1FA7FE4A59`

## Acceptance boundary

This is an evaluator resource-use and synthetic-contract improvement. No production database, model, or service was used. It does not establish market-data rights, provider publication timestamps, full PIT universe/corporate-action completeness, or real prospective Lumo effectiveness. F3 remains `not_accepted`; F4 remains `not_confirmed`.