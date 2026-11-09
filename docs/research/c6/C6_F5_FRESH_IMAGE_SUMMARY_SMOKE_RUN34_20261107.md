# F5 fresh development image summary smoke — run-34 (2026-11-07)

## Result

PASS for the isolated, read-only summary route and packaged artifact.

- Image: `lumo-trade:c6-f5-run25-offline-runtime`
- Image ID: `sha256:f144615c2474dd384786db3832b7e8dc4ca71986b8111cf6e8232d5a5f26e4d2`; size: 1205203132 bytes; created: `2026-11-06T12:35:48.935477981Z`.
- User/root/network controls: UID 10001, read-only root filesystem, Docker `network=none`, no published ports.
- Packaged path: `/app/data_store/c6_f4_research_summary.json`.
- Source artifact SHA-256: `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`; equals the expected pinned hash.
- `GET /api/c6/research-summary`: HTTP 200, exact artifact SHA match, `effect_status=not_confirmed`.
- `GET /research/c6`: HTTP 200, shows the not-confirmed label, does not disclose `/app/data_store`.
- The ephemeral container was removed. Host ports 7070 and 18772 had no listeners after the check.

The check runs the prebuilt test image locally with Docker egress disabled. It did not rebuild or deploy the image, start the existing application runtime, access production data, or collect market data. Raw facts are recorded in `lab_tmp/c6_f5_runtime_validation_20261107/run34-result.json`.

## Screenshot discrepancy

The current development source and Docker build context contain the pinned summary file: the Dockerfile uses `COPY . /app` and `.dockerignore` excludes `data_store/*.db` but not the summary JSON. The fresh image served the summary and page successfully. At the time of this check, neither host port 7070 nor 18772 had a listener; therefore the earlier screenshot's serving process could not be tied to a currently running host runtime. The screenshot is consistent with an older image/container lacking the artifact, but that exact old runtime was not running to identify or inspect.

## Acceptance boundary

This closes F5 summary packaging/read-only-route smoke for the pinned image only. It does not deploy or replace a user runtime, prove authenticated workflows beyond prior isolated tests, admit the BaoStock source, validate PIT/company-action semantics, or confirm predictive effectiveness. Overall C6 remains not accepted; F3 gates remain open and F4 effect remains `not_confirmed`.

## Host environment side effect noted after the smoke

Starting Docker Desktop to access the prebuilt image caused Docker's existing `unless-stopped` restart policies to resume three pre-existing containers. Their engine start times were 2026-11-06T16:08:28Z: `dockercompose-app-1`, `dockercompose-nginx-1` (host 8080), and `laravel-mysql` (host 3306). These are unrelated to C6; they were not used, stopped, or modified. The C6 temporary container had already been removed. At observation, free physical memory was about 0.62 GiB. Docker Desktop was left running so as not to interrupt those pre-existing containers.
