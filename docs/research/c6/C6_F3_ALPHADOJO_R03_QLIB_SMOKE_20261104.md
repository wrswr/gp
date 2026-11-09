# F3 AlphaDojo R03 Qlib model-API smoke — 2026-11-04

## Outcome

The approved offline smoke run completed successfully. This accepts only the bounded Qlib model-API plumbing execution for this run; it does not accept AlphaDojo as an approved market-data source, prove the point-in-time universe or corporate-action completeness, or establish forecast effectiveness.

- Run: c6-alphadojo-20261104-r03
- Exit code: 0; timeout: false; output cap exceeded: false; cleanup: not_needed
- Qlib: 0.9.7; model API: LGBModel fit/predict with a custom DataFrame adapter; native Qlib provider was not used.
- Input: 13,234 rows total; 32 selected symbols; 2,839 forecast keys.
- Output: 2,839 unique predictions; an independent Windows-side check compared every (code, session) pair with the forecast split in bars.jsonl, found exact denominator/key equality, verified all predictions are finite, and recomputed every input-file SHA-256.
- Machine result status is intentionally acceptance_status=not_accepted, effect_status=not_confirmed, license_status=not_confirmed, pit_eligibility=not_proven, trading_artifacts_allowed=false.

## One-use approval and bound inputs

- Payload SHA-256: e06387a07b2f89ae63e174080845477518e0d210680acc9c2b4b1ef01d786dec
- Signature SHA-256: ac0c622380adfa92a06dc06a3cce62632cb407ebc0159290e26f8dc2fb9da6c1
- Image: sha256:6d92ddeabd3c46d1d6fa4e7c549a70bfdd1aedb866d8c165e8304fb8c374cab1
- Manifest SHA-256: f49942389ad2991c68a0c5b4d0db3d7ea1a61207ab696e56c82be93f3c76c876
- Bars SHA-256: da71702ea6f60c160f80b80d5af1e554d9052586cc0c302c84df8a01081b81d5
- Selection SHA-256: 7c607fbdf98518ee7b287544eb12daa794e572fe69ef8833645440ce32db4670
- Preparation receipt SHA-256: 8ffb675a70acfd61ec3ae7928b306ce2b0cf4732db7440e68f5d9e56aacfeb34
- Market-data source artifact SHA-256: 56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e
- Runner, entrypoint, dataset-transformer and Dockerfile hashes are bound in launcher_receipt.json.
- The approval claim was consumed. Never reuse or delete it.

## Raw artifacts

All paths are relative to E:\lumo-trade\:

- Launcher receipt: lab_tmp/c6_public_data_intake_20261104/f3-alphadojo-runner/runs/c6-alphadojo-20261104-r03/launcher_receipt.json — SHA-256 7dc6b868a5bf847508a61248f712c97a5b096a705d99e90926fc87f1494d46e9
- Verified model output: lab_tmp/c6_public_data_intake_20261104/f3-alphadojo-runner/runs/c6-alphadojo-20261104-r03/result.json — SHA-256 3b24efb08b96cf58651abc4494a65dcec5ccd2a06da3a310be7e7750bbe10685
- Container stdout: same run directory/launcher.stdout.log — SHA-256 d474ef35cb53a0c2893b73b9a3e08d202ce4debde475606a1126cb61225037d4
- Container stderr: same run directory/launcher.stderr.log — SHA-256 a4f631fe76f86b055b91bc695109474a24aa6239edf9b538ebcd3bfc30c59c1e
- Windows-side supervisor log: lab_tmp/c6_public_data_intake_20261104/f3-alphadojo-runner/host-supervisor/c6-alphadojo-20261104-r03-windows.log — SHA-256 73757d4e858393ea5136032fd1b0c4be0917d8ec37185f8c679aea8b99fb8b11

The previous R02 attempt remains preserved separately as incomplete; it is not overwritten or counted as a successful run. R03 ran after the WSL mirrored-networking configuration change. Docker Desktop still emitted a localhost-proxy/NAT warning during startup, but the daemon remained responsive throughout R03, all unrelated services were left running, and the R03 container was removed by its --rm policy.

## Remaining acceptance gates

F3 data-source acceptance remains not_accepted until data-use rights, authoritative point-in-time membership/instrument identity, complete corporate actions/adjustment semantics, calendar coverage, and source/feature-availability lineage are independently evidenced. The public exploratory bundle does not establish these.

F4 real Lumo forecast effectiveness remains not_confirmed. This run generated model outputs from retrospective public data; it did not evaluate contemporaneous archived Lumo forecasts against mature labels and does not count toward the preregistered 252-exchange-session confirmation period.