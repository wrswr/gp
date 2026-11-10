# C4 pytest rootdir and working-directory revision 2 — 2026-10-29

## Frozen state and evidence

This supervisor correction is limited to the C4 lead-owned `lab_tmp/portfolio_c4_20261029/**` runner/freeze artifacts. The prior revision-1 one-shot run `C4-20261029-071653-22937d1a` is a failed historical run. Its one-shot approval `SUP-C4-9c9a8c7e97df4c08a3e1b83002c25495` is consumed and must not be reused.

Exact revision-1 inputs observed before this card:

- `c4_runner.py` SHA-256 `C5606EC1FAEA0A985034258FEF69594A2529343CA76F1D1F46FA4B278F072182`
- `c4_guard.py` SHA-256 `A61F59F9063BFBCE39DDC354547EA80110FCD48ED228645B3C7E46402964A59C`
- `freeze_manifest.json` SHA-256 `6C4D51758B4AB916BD78CC42D1715B8470C007A30CB8732019231B3806848B08`
- `C4_RUNNER_PLAN_20261029.md` SHA-256 `A09438EDE0F35F1CE220DD91380C402A348304B855C04161A90BF8DC814276DA`
- `C4_STATIC_REVIEW_20261029.md` SHA-256 `C846F9E242478BE7134EAA7A2AA071418072B28C81B74E3B35D328075157185D`
- prior revision-1 card `PORTFOLIO_C4_GUARD_DIRFD_OUTPUT_HASH_REVISION1_20261029.md` SHA-256 `E3E76D8B670567B91FFD130F2C456453EA3ED10F60C81276E78B53F5C7AF3B33`
- ledger before this failure entry SHA-256 `5FCF95FDB4A66E25BC4F84D4501C2744EB90AEFE8ED442D8E3BCF140974B6B2B`

The run failed during pytest collection: expected denominator 32, collected 0, executed 0, passed/failed/skipped all 0, return code 1. `stderr.log` SHA-256 `736177E44DEC37696A4D11F4440095D31F4D64D92FF717A1358D0A5A81023699`; its exact file digest matches the runner result. `stdout.log` is empty with SHA-256 `E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855`; `timing.json` SHA-256 `009BF495B417FA17B41937A6B814A868B54433732512A621C721388822F752BD`. `run_manifest.json` SHA-256 `E7B9BA063E495F50C558EDF754CE6F0822E35DAABF4AF342C776965605D75FB7` reports status `failed`, 0 counts, and `guard_report_missing`; `guard.json` is absent, so guard counters are unknown, not zero. Approval artifact SHA-256 is `05243A3983CF8B418F04F886CD20298802C2EE60E5293B8452667CC489C7BB4F`; its token claim remains consumed. Preserve this run and all artifacts unchanged.

The captured pytest error reports `found no collectors` for all 32 fixed node IDs. During pytest teardown, `pytest.Session.startpath` resolves to `config.invocation_params.dir`, and `pytest` attempted `os.chdir(session.startpath)`. The runner currently launches pytest with `cwd=package_root`, outside `C4_RUN_ROOT`, so the unchanged fail-closed guard correctly blocked that restore and prevented the guard session-finish report. This `cwd` mismatch is confirmed from the runner and local locked pytest source. The collection-path mismatch is not fully isolated because the blocked teardown masked the collection diagnostic; the test file is under the C4 lab while the current `--rootdir` points at the project root.

## Minimal required correction

1. In `c4_runner.py`, set the pytest subprocess working directory to the newly created `run_root` (or another strict descendant of `run_root`), never to `package_root` or the project root. Keep the guard's `os.chdir` containment strict; do not permit a chdir outside `C4_RUN_ROOT`.
2. Set pytest `--rootdir` to the C4 lab root containing the fixed test file, while retaining the same locked absolute test file and all 32 exact fixed node IDs. Do not change, reduce, reorder, skip, or parametrize the test set. Project imports remain provided only by the locked `PYTHONPATH` and explicit project root.
3. Keep `--basetemp`, `TEMP`, `TMP`, and `TMPDIR` beneath `runs/<run_id>`. Preserve explicit `-B -S`, no conftest, disabled cache/plugin autoload, and the frozen guard.
4. Update only the lead-owned C4 plan, static review, manifest, and sidecar. Bind this revision card, the failed revision-1 run and approval evidence, and exact new runner hash. Keep denominator 32 and state `prepared_for_supervisor_review`, `frozen=true`, `run_approved=false`, with all approval/token hashes null.

## Stop conditions

- Do not run pytest, imports, CLI, probe, or runner while making this revision.
- Do not reuse the consumed revision-1 approval, token, or run ID; preserve both failed runs and token claims.
- Do not broaden the guard or change any project source/test/fixture in this correction.
- If collection remains unexplained after the path correction, preserve the next run evidence and diagnose its exact raw error before another change.
- C4 remains unaccepted until a fresh one-shot approval bound to a newly frozen manifest produces 32 collected and passed, zero failed/skipped, all guard counters zero, empty `blocked_paths`, and log SHA values matching the persisted bytes. Effect remains `not_confirmed`; external gate remains pending.