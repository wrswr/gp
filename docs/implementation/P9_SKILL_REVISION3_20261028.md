# P9 Skill Revision 3 — reject symlinked output directories and artifacts

- Parent freeze card: `docs/implementation/P7_TASK_CARD_20261028.md`, SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`.
- Prior scope card: `docs/implementation/P9_SKILL_REVISION2_20261028.md`, SHA-256 `4815E569E6B6FAF07477ACB422F3F548DA39026E6CDD3EA3245A14DFA25AABAA`.
- Sole writer: Worker 4 (`01a16dfc-4957-7153-82f8-a16865e8602d`).
- Scope: only `.agents/skills/lumo-factor-research/SKILL.md` and `.agents/skills/lumo-prediction-audit/SKILL.md`.
- Before SHA-256: factor Skill `6AAC351B82AF4FF8601681B53A83F1F8917170147424562B4EFDD2AED537D375`; prediction-audit Skill `34E387A286BA10BB8B1BCAF4C3414B97E070B0493600281EFAB79A330521CCBB`.
- Status: exact documentation revision authorized. Do not execute CLI/tests/runner/server or call network/providers/models; no deployment/production writes.

## P1 review finding

Revision 2 requires a fresh run directory and rejects symlinks resolving outside the run subtree. It does not reject an in-subtree symlink to a pre-existing artifact. The link can appear in the post-run directory listing while resolving to stale bytes, defeating per-invocation artifact attribution.

## Required repair in both Skills

- Reject any symbolic link or filesystem reparse point for the selected output run directory and every claimed artifact, including links whose resolved target remains inside the allowed subtree. Do not follow a link to validate or hash an artifact.
- Require each claimed artifact itself to be a newly created regular file under the fresh run directory, with no symlink/reparse-point component between the fixed root and that file; retain the existing canonical-path containment checks as defense in depth.
- Preserve Rev1/Rev2 requirements: actual invocation receipt, exact argv/cwd/exit evidence, new non-existing or empty run directory, before/after listings, invocation-created artifact attribution, independently computed byte hashes, and fail-closed behavior for launch failure, timeout, nonzero exit, missing outputs, or stale files.
- Preserve all P6/Qlib/effect/lifecycle prohibitions. An artifact/CLI check is execution evidence only; effect remains `not_confirmed` and must never trigger model promotion.

## Frozen acceptance examples for later review (do not execute now)

- A symlink to an old report inside the run subtree is rejected even though its resolved target is in-root.
- A symlink/reparse point to an outside-root report is rejected.
- A new ordinary regular file created by the invocation in a fresh empty directory may pass artifact identity/hash checks if all existing gates pass.
- A symlinked run directory, missing newly created artifact, reused old artifact, or path escape is failed/blocked.
- No CLI invocation or success claim is made when the target directory is non-empty or a claimed path is linked.

## Stop/report contract

Edit only the two scoped Skills. Report both final SHA-256 values and changed sections, then stop. No CLI invocation or tests.
