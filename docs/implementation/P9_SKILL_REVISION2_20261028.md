# P9 Skill Revision 2 — prove artifacts are fresh outputs of this invocation

- Parent freeze card: `docs/implementation/P7_TASK_CARD_20261028.md`, SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`.
- Scope card: `docs/implementation/P9_SKILL_REVISION_20261028.md`, SHA-256 `CE394ED61BBF135CE0FAF97ECC7946A0B76E1657238911750E4694145DABC650`.
- Sole writer: Worker 4 (`01a16dfc-4957-7153-82f8-a16865e8602d`).
- Scope: only `.agents/skills/lumo-factor-research/SKILL.md` and `.agents/skills/lumo-prediction-audit/SKILL.md`.
- Before SHA-256: factor Skill `61A6A1EA4413EAE6835B84CAEF2F65D4150F95EBD5A874B0BEE998B84406D6A9`; prediction-audit Skill `53E9BF350AA8005E292EB761730B3A1AFD8BC5B5170E430B9F53B73FC593BF19`.
- Status: exact documentation revision authorized. Do not execute CLI/tests/runner/server or call network/providers/models; no deployment/production writes.

## P2 evidence-attribution finding

Revision 1 correctly requires an actual CLI receipt, exit code zero, in-root regular output files, and independently computed byte hashes. It does not explicitly require the output run directory to be fresh before invocation. If an existing non-empty run directory is reused and a CLI returns zero without replacing a report, file-existence and hash checks could misattribute stale artifacts to the current invocation.

## Required repair in both Skills

Before invocation, require the exact run-id output directory to be a new non-existing child beneath the fixed lab root, or create a fresh unique empty child and record its identity. If a caller-selected target already exists and is non-empty, return blocked/failed and choose no fallback automatically. Record a before-invocation empty-directory listing (or explicit nonexistence), the files created by the invocation, and actual hashes after exit. Require each claimed artifact to be newly created by this invocation and regular/in-root; reject symlinks/path escapes and any pre-existing report reused without an invocation-created replacement. Preserve all Revision 1 receipt/hash/safety gates and all P6/Qlib/effect/lifecycle prohibitions.

## Frozen acceptance examples for later review (do not execute now)

- Existing non-empty run directory containing an old report is refused; CLI is not invoked and no success is reported.
- New unique empty run directory, exit code zero, expected artifacts newly created under it and byte hashes verified may be reported as CLI execution success only (not model validation).
- CLI exit code zero but no newly created artifact, or only a pre-existing artifact, is failed/blocked.
- Artifact symlink/outside-root path remains rejected.
- Effects remain `not_confirmed`; no transition/default model update is allowed.

## Stop/report contract

Edit only the two scoped Skills. Report both final SHA-256 values and changed sections, then stop. No CLI invocation or tests.