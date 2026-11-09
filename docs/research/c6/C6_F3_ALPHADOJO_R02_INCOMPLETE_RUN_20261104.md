# F3 AlphaDojo R02 incomplete Docker attempt — 2026-11-04

## Outcome

Run `c6-alphadojo-20261104-r02` is **incomplete and not accepted**. It must not be reported as a successful Qlib/data smoke or used as forecast-effect evidence.

## Approval and environment

- One-use Ed25519 approval was verified successfully in the running `Ubuntu-24.04` WSL distro.
- Payload SHA-256: `a2ae813a6f0f27e1770c2c55bec74221af647e6484075dbdabd4f717eddec1c4`.
- Signature SHA-256: `157d2b30cc2f3f85ca3dfc683b1c30a9baa8ecddb913410817fcd5339d6d91b2`.
- Docker daemon reported Linux/x86_64 and the approved local image ID matched.
- The default WSL distro is Debian and failed to mount its VHDX. The run was invoked explicitly in `Ubuntu-24.04`; that distro and Docker daemon were responsive.

## Run artifacts

- Consumed one-use claim: `~/.local/state/lumo-c6-claims/c6-alphadojo-20261104-r02.claim`, created 2026-11-04 20:40:46 +08:00.
- Docker cidfile: `lab_tmp/c6_public_data_intake_20261104/f3-alphadojo-runner/runs/container_ids/c6-alphadojo-20261104-r02.cid`.
- Recorded container ID: `49f2fc8c1add91d3edf09aea4875f55a455b5ba6a7b708127f6dead5b79b8f99`.
- Docker event query found the container's `destroy` event at 2026-11-04 20:41:06 +08:00. No matching container remains in `docker ps -a`.
- The run directory contains only empty `launcher.stdout.log` and `launcher.stderr.log` (both SHA-256 `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`). No `launcher_receipt.json` or verified result exists.
- The outer WSL invocation returned exit code 1. The precise runner/container exception was not persisted in the run logs; subsequent Docker Desktop host logs identified an engine shutdown during the run (see forensic update below).
- Local stream probes for the runner's stdout/stderr collector and `docker info` both passed, which narrows but does not identify the failure.

## Required follow-up

The R02 signature and claim are consumed; never reuse them or delete the claim. Before another execution, preserve this failed attempt, fix or instrument the host runner so every post-claim failure produces a durable diagnostic receipt, run the focused runner tests and independent review, then create a fresh run ID and obtain a new one-use signature. Keep F3 `not_accepted` and F4 `not_confirmed`.
## Forensic update (2026-11-04 20:54:37 +08:00)

A focused read-only review of Docker Desktop's com.docker.backend.exe.log found an environment failure coincident with R02:

- At 2026-11-04T12:40:49.788Z, Docker Desktop reported vpnkit-bridge exited because WSL detected a localhost proxy configuration that was not mirrored; it explicitly says NAT mode does not support localhost proxy.
- At 2026-11-04T12:40:49.790Z, Docker Desktop transitioned the Linux/WSL engine from running to stopping.
- At 2026-11-04T12:40:58.797Z, bootstrapping the docker-desktop WSL distribution failed with the same localhost-proxy/NAT diagnostic; recovery retries followed.

This is direct evidence that the Docker Desktop WSL engine shut down during R02. It explains the absent runner receipt; it does not establish a test assertion failure. The R02 approval remains consumed and cannot be reused. A later read-only check shows Docker has recovered (29.8.1, Linux/x86_64). Existing containers, including lumo-trade, NatApp, and compose services, are running and were left untouched. Do not restart Docker or WSL during their operation. No Qlib/model result or forecast-effect evidence was produced; F3 remains not_accepted, F4 remains not_confirmed.
## Recovery and R03 approval request (2026-11-04)

After the user confirmed a maintenance window, the Windows WSL configuration was backed up to C:\Users\Admin123\.wslconfig.backup-20261104-205837 and changed from NAT to mirrored networking with autoProxy=true. WSL was shut down once to apply it. Docker returned successfully with Linux/x86_64, and the five previously running containers restarted automatically under their unless-stopped policy. lumo-trade reported healthy. Docker Desktop still emitted the localhost-proxy/NAT warning during startup, so the warning itself is not considered resolved; the live daemon is currently responsive.

A new, distinct one-use request was generated, without starting a container:

- Run ID: c6-alphadojo-20261104-r03
- Request directory: lab_tmp/c6_public_data_intake_20261104/f3-alphadojo-runner/approval-requests/c6-alphadojo-20261104-r03
- Payload SHA-256: e06387a07b2f89ae63e174080845477518e0d210680acc9c2b4b1ef01d786dec
- Expires: 2026-11-04 21:31:01 +08:00
- Source, input, image, command, limits, and non-root identity are bound in the payload. Scope remains offline Qlib model-API plumbing only; no effect claim and no trading artifacts.
- Docker execution: not started; a fresh user signature is required.