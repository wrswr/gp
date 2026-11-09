# C6 F3 Linux Docker runner preflight design — 2026-10-31

## State

Design only; no runner implementation, container execution, Qlib import, service
startup, provider call, or test was performed for this document. F3 execution
is **not approved**. Implement and independently review the runner only after
the frozen F2 artifacts and a real-data intake bundle are available.

## Execution boundary

- Linux Docker only; use an image pinned by immutable digest, never a floating
  tag. Image must already be available locally or separately supplied by the
  user; this design does not authorize pulling or installing dependencies.
- `--network none`; non-root UID; read-only source and dependency mounts; no
  Docker socket, host home, production data, secrets, service credentials, or
  writable host mounts except a fresh per-run evidence directory.
- Enforce CPU, memory, PID, file-size, and wall-clock limits at the Docker
  boundary and independently reject any requested budget above the manifest.
- Set deterministic locale/timezone/seed; record Python/Qlib/dependency/image
  versions and artifact hashes. Fail closed if the exact image digest, source
  lock, data manifest, contract version, or approval binding differs.
- One unique run ID per approval. Claim/approval state must be outside the
  repository, permission-restricted, atomic, single-use, and non-reusable after
  failure. Do not accept a path, symlink, mount, or environment override that
  escapes the authorized roots.

## Data/confirmation isolation

- Provide train and validation inputs to fitting/tuning stages only.
- Keep confirmation labels in a distinct read-only stage that the model-fit
  process cannot open; reveal them only to the frozen evaluator after model
  parameters, transforms, thresholds, and metrics are sealed.
- Record explicit access-denial evidence for attempted cross-stage reads.
- Purge overlapping labels by their actual label-end session, with minimum
  three-session horizon purge. No row is silently dropped: all counts and
  state-specific exclusions appear in the immutable run receipt.
- Runner output schema forbids portfolio weights, order/side/action fields,
  simulated fills, turnover, transaction-cost P&L, or live-trading artifacts.

## Required preflight, in order

1. Read-only verify F2 freeze record and hashes for the plan, contract, validator,
   tests, and crosswalk; verify independent review memo hash.
2. Verify every real-data artifact SHA against the manifest, license/use scope,
   coverage and completeness declarations, session/calendar mapping, adjustment
   definition, PIT membership, feature availability/receipt timestamps, label
   maturity and label-end chronology.
3. Recompute candidate/member/exclusion and each horizon/state denominator;
   stop on any mismatch, unverified inclusion/exclusion source, or missing
   authoritative coverage proof.
4. Verify local Docker engine, immutable image digest, architecture, no-network
   capability, non-root identity, read-only mounts, fresh empty run output root,
   and resource/time limits. Do not start the container during preflight.
5. Verify a one-use Ed25519 approval over exact run ID, contract/data/source
   hashes, image digest, runner/entrypoint hashes, command, limits, output root,
   and expiry. Private signing key remains with the approver and is never copied
   to the runner or conversation.
6. After independent approval only, execute one serial run; collect complete
   stdout/stderr, exit status, request/sample denominator, output hashes, guard
   events, and claim consumption. A failure is retained and diagnosed before
   any new approval or run.

## Acceptance gates

- **Runner safety:** exact image/source/input binding, limits enforced, no
  network/process escape, no writes outside run root, no prohibited trading
  artifacts, one-use claim consumed exactly once.
- **Dataset integrity:** authoritative data-source reconciliation and all
  denominators conserved; future-data and label-leakage fixtures rejected.
- **Forecast evaluation (F4):** predeclared baseline and metrics on identical
  eligible samples, by horizon/time/regime, with coverage and uncertainty;
  confirmation set opened once after all choices are frozen. Small or immature
  sample sizes are reported as insufficient, never filled with estimates.
- **Effect claim:** remains `not_confirmed` until a separate independent review
  accepts the real-data F4 report. No trading-effect claim is part of C6.

## Next prerequisite

Complete the real-data evidence intake checklist and provide the local immutable
bundle, then implement and review the runner against that concrete manifest.
Without those inputs the runner can be designed but the real Qlib forecast task
cannot be validly executed or evaluated.
