# C4 guard and output-hash revision 1 — 2026-10-29

## Scope and evidence

This supervisor revision applies only to the lead-owned files under `lab_tmp/portfolio_c4_20261029/**`:

- `c4_guard.py`, before SHA-256 `48697AB8324520EAFA1B25D0D92F3FC8F41381B75FEBBC67162E2C16F08182DC`
- `c4_runner.py`, before SHA-256 `F2A7B06B8AED7048F26BBF0DD545EB815070DDDBA49597D0E4EE840224A71358`

The first C4 one-shot run was `C4-20261029-063949-4a6350cb`, bound to manifest SHA-256 `14BCB8DD1CAED0CFE4A6A03A36945E3F5BE5E056DC50BF5E813CA573EC6CCD1A`, approval ID `SUP-C4-15e8162baab94f73b1108ae994688abb`. Its approval is consumed and must not be reused. Preserve its full output under `lab_tmp/portfolio_c4_20261029/runs/C4-20261029-063949-4a6350cb/` without editing or cleanup.

Observed result: runner `failed`, exit 1; stdout empty; runner counts all zero; pytest failed during initial capture setup with `FileNotFoundError: No usable temporary directory`; no test cases were collected/executed (0/32); `guard.json` is absent, so guard counters are unavailable and must not be reported as zero. There are 300 temporary-file remnants under that run's `tmp/`; retain them as failure evidence.

Static root-cause inference: the guard treats every non-`None` dir-fd audit argument as an actual directory descriptor. On Windows, default no-dir-fd operations may be represented by sentinel `-1`; a denied unlink would leave each tempfile probe behind. The 300 remnants and early pytest capture failure support this inference, but the guard counters are unavailable, so the owner must verify the event-argument semantics from the frozen local runtime/API and correct narrowly.

A second verified evidence issue: `run_manifest.json` recorded stderr SHA-256 `1D7CFFA078D805A063064696154C063ED938C1BB8B32FB1275C471C0564AE66C`, while persisted `stderr.log` bytes hash to `F07FFDF0F5D99E6E2761B4840C748EFAAD241F47ADDC233413311D65C1ED47D3`. LF-normalizing the file yields the manifest digest; text-mode persistence translated 77 line endings to CRLF on Windows. The artifact's recorded digest therefore is not its persisted-byte digest.

## Minimal required correction

1. In `c4_guard.py`, distinguish the no-dir-fd sentinel `-1` from a real descriptor. Permit only `None`/`-1` as “no dir fd”; continue to reject every real descriptor (including 0), symlink creation, and every source/destination outside the canonical strict descendant `C4_RUN_ROOT`. Apply consistently to audited `os.remove`, `os.rmdir`, `os.mkdir`, `os.chmod`, `os.chown`, `os.utime`, `os.rename`, `os.replace`, and the existing same-run-root `os.link` exception. Keep all existing containment and fail-closed behavior.
2. In `c4_runner.py`, persist captured stdout/stderr as explicit UTF-8 bytes and compute recorded SHA-256 from exactly those bytes. Do not hash pre-write text while the platform changes newlines. Keep all output files under `runs/<run_id>`.
3. Update only the lead-owned plan, static review, manifest, and sidecar to bind the new guard/runner hashes and this revision card. Preserve the fixed 32 node IDs and all-denominator rules. Manifest and sidecar must be `prepared_for_supervisor_review`, `frozen=true`, `run_approved=false`, with approval/token hashes null. Preserve the failed run and its consumed claim.

## Stop conditions

- Do not run pytest, imports, CLI, probe, or runner during this revision.
- Do not retry this run or reuse its approval/token; any future run requires a new supervisor review and a fresh one-shot approval bound to the new manifest SHA.
- Do not delete the 300 temporary remnants or change any files outside the lead-owned lab subtree.
- If the actual Windows audit arguments do not match the static inference, stop and report the exact evidence instead of broadening the guard.
- C4 stays unaccepted until a separately approved run demonstrates 32 collected and passed, zero skipped/failed, all guard counters zero, empty blocked paths, and persisted log hashes matching the run manifest. Effect remains `not_confirmed`; external gate remains pending.