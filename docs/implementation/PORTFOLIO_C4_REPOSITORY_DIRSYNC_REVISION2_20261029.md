# C4 repository directory-sync revision 2

Date: 2026-10-29 (Asia/Shanghai)
Applies to frozen C4 card SHA-256 `B907F07843973DD101F2F9E65CC7D49F4777C7630511E06E615E4A560025AC1C`.

## Authorization and exact scope

- Sole writer: W2, thread `01a14088-916f-7363-b052-c5c783d4555e`.
- Sole writable source: `data_store/portfolio_snapshot_repo.py`.
- Required before SHA-256: `4E445CCCEA42C0E4847AE7EEE3AD4D564ADA6CB3D53D4DB02098EF074C4A2B82`.
- This is a narrow follow-up to W3's read-only review under reviewer-substitution addendum SHA-256 `4294BA6D860E080CF4F5D69DB2832D04EB6877205B3EB5A45A85FB9119BC429A`.

## Required correction

W3 found that `_atomic_write` suppresses every `OSError` from parent-directory `fsync`. Do not report successful directory synchronization when it failed. Replace the blanket suppression with an explicit platform/capability policy: unsupported directory synchronization may be treated as unavailable only through a narrowly identified condition, and that limitation must be explicit; unexpected I/O/permission errors must propagate as a repository failure. Preserve atomic same-directory creation, body/commit verification, idempotent recovery, and the frozen card's fail-closed behavior. Do not claim power-loss durability when the platform cannot establish it.

W3 also identified a path-component replacement TOCTOU window after the current lexical symlink/containment checks. C4 is a local repository rooted in an explicitly supplied, dedicated lab directory; this card does not authorize new dependencies, platform-specific native APIs, or changes to the frozen threat model. Keep the existing checks and do not describe them as race-proof. The remaining assumption that no hostile concurrent process mutates the root's namespace must be recorded as a residual limitation in the final review/ledger; it is not permission to access paths outside the isolated root.

## Stop conditions

- First verify the task-card SHA, this revision-card SHA, and exact before source SHA. Stop without editing if any mismatch.
- Edit no other file. Do not change tests, fixtures, guard, runner, manifest, sidecar, plan, or any other source.
- Do not run pytest/tests, import the module, invoke CLI/runner, probe the filesystem, or access the production directory.
- After the minimal edit, stop writing and report exact after SHA, changed path, behavior, and explicit statement that no execution occurred. W3 must then re-review that exact source hash read-only.

