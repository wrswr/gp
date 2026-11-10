# P9 Skill Revision — verify the real CLI execution receipt

- Parent freeze card: `docs/implementation/P7_TASK_CARD_20261028.md` SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`.
- Sole writer: Worker 4 (`01a16dfc-4957-7153-82f8-a16865e8602d`).
- Scope: only `.agents/skills/lumo-factor-research/SKILL.md` and `.agents/skills/lumo-prediction-audit/SKILL.md`.
- Before SHA-256: factor Skill `476287F5F2B06FD123AD231E558A3DFD633A60FF7B702C03C372A86F200F745B`; prediction-audit Skill `A5AF0E07CC62C4FD5B94DEE986C1187FBE262DCFEAC1C886573C89DD9AE0108B`.
- Status: authorization for this exact documentation revision only. No tests, CLI execution, runner, server, network, provider/model calls, deployment, or production writes.

## Required repair (both Skills)

The Skill success report must be conditioned on evidence from an actual invocation of the named existing CLI, not merely a command suggestion or report-shaped input. Add a fail-closed execution receipt contract:

1. Record the exact argv/working directory, process exit code, and bounded stdout/stderr (or stable log references) from the invocation. Nonzero exit, launch failure, timeout, or missing receipt means `failed` or `blocked`; never infer success from a JSON/Markdown file or from the command text.
2. Resolve the requested output directory and every claimed artifact path. Require them to exist as regular files under the explicitly allowed `lab_tmp/p5_research_20261027/<run-id>` subtree; reject traversal, outside-root paths, symlinks escaping the lab directory, missing files, and ambiguous paths.
3. Independently SHA-256 the actual manifest, records, CLI source and generated JSON/Markdown artifact bytes. Compare the input/code hashes reported by the CLI with the actual bytes and report both expected/observed values on mismatch. Do not invent hashes or accept a detached manifest claim.
4. Only after exit code 0, in-root artifact existence, and actual hash checks pass may the Skill say the CLI produced a report; still preserve P5 denominator counts and `effect_status=not_confirmed`. Execution success is not model validation or predictive improvement.
5. If the environment has no supported way to invoke and capture the real CLI or verify artifacts, return `blocked` with the missing capability/evidence; do not substitute shell examples, hard-coded output, Python API calls, a mock, or a fabricated receipt.

Preserve existing restrictions: no formula/metric computation in Skill text, no lifecycle transition/registry writes, no default model change, no claim of Qlib execution, maturity, confirmation, or validated status from synthetic/P5 descriptive output.

## Stop/report contract

After editing only the two scoped Skill files, report both final SHA-256 values and the precise wording/sections changed, then stop. Do not run the CLI/tests/runner. Any needed source or lifecycle code change requires a separate card.