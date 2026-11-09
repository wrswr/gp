# F3 R05 raw-intake audit read-only UI closeout — run-73 (2026-11-07)

## Change

Added the independent run-72 raw-package audit as a separately pinned aggregate field in the F3 summary. The application validates its exact report/manifest hashes, date range, artifact and row denominators, membership-gap count, and unresolved rights/PIT/knowledge-time gates. The C6 page renders the aggregate with `textContent`, identifies the scope as non-market-wide/non-random, and shows the audit report digest. The raw audit JSON and market data remain under `lab_tmp/` and are not copied into the Docker image.

## Verification

- Targeted F3 API/UI regression: 20 passed, 0 failed/errors/skips; JUnit denominator 20.
- Runtime app was rebuilt from current `E:\lumo-trade` and only the Compose `lumo-trade` service was force-recreated (`--no-deps`).
- New container: `b7ba04bb1a9e043d6f9b5fa87586312e42f5cf35deed80d5c76b587b123ad97e`; image: `sha256:2dda0e37c5bdbd61841c62a563d835ed266cac124b55577fa6572639b3bf4f2d`; healthy.
- Persistent `E:\lumo-trade\runtime` bind remains mounted at `/data/user`; unrelated containers were not touched.
- `/research/c6`, `/api/c6/f3-evidence-summary`, and `/api/c6/research-summary` returned HTTP 200. F3 API returned the exact new summary SHA and run-72 aggregate denominator (5,815 artifacts; 1,355,877 bar rows; 261 snapshots; zero same-date membership gaps).
- Container hashes for the F3 reader, aggregate JSON and C6 template match the development source hashes.
- Playwright visual run was not completed: the selected project environment lacks Playwright. The CUA browser bridge could not establish the current Windows browser URL, so no visual pass is claimed. Both failed setup attempts are preserved in the run directory.

## Acceptance boundary

The raw-audit aggregate is an integrity receipt for the selected exploratory package only. The 5,252 instruments are capped lexicographic SH-format symbols, not a random or representative market sample. Provider data-use rights remain `not_independently_confirmed`; historical PIT completeness remains `not_proven`; provider publication/knowledge time remains `not_provided`; factor and dividend data are sampled, not a complete corporate-action/revision ledger. There is no contemporaneous archived Lumo forecast cohort or matured 252-session prospective confirmation cohort. F3 remains `not_accepted`; forecast effect remains `not_confirmed`.

## Evidence and hashes

- Run manifest: `lab_tmp/c6_f3_raw_audit_ui_run73/run-manifest.json` — SHA-256 `c4ab8681d8847dad5526ef826433dd69c03906a6123285351548df7e445d2129`.
- Run-72 raw audit report SHA-256: `fc681f1419e386f64bf87fd105b2c20a9286d1f266fcf8e9d5fbec7e92df11df`.
- Run-72 audit JSON SHA-256: `62951d684852505f7e2f1a8717c16864830e8c74403fe56a5c5a6f3ab4c7fde4`.
- Run-72 manifest SHA-256: `782d44e4b6502ca06aba0530e81ac55c4f407e36141d81e9cf47848cffd3456f`.
- Targeted test log SHA-256: `1321e8f6dab8ecce16ea823bfeb4fa637d8f7a0f4b374615ff116dea1006a392`; JUnit SHA-256: `eba369d15af41a875ca42b5a58dd7ddd282df44e6bd35ba733fe62a0d7eaea9f`.
- Development source hashes: reader `c15065c5277ca18c9c7954375f084f98f037aab9d83a4d4a836b1665d6a22c9f`; summary `cf4656c779d740147b6295bf9ca12d0b6f982c30db2e64531f1413b8fbda6f74`; template `3c722923e4f05ca59b92b9b617eb63613319bad8e1d99935b71eb34d4b7ff06d`; Python tests `b5d0728fd538b334a05f11a0e471b756855938e32ed57c665f69dd1a1b8a85ac`; browser harness `4a7cdd141834a9879fdb49dd18f4f435236d2ebf9bfee91135ac44be64b9ab1e`.
- The test log and JUnit preserve the final successful denominator. Setup failures are preserved separately: missing `pytest` in `.venv-webui` (log SHA `c79fdeef0f4eaba0f589df027b98bb75ac0c71bf053d0bed0af9c5e8fdd1c60a`) and missing Playwright for browser automation (log SHA `ca2741179e4c8cab4dc8187f7150f98d7061eb54d6e9cc00459480f92aaa943e`).

Run manifest SHA-256: `c4ab8681d8847dad5526ef826433dd69c03906a6123285351548df7e445d2129`.
