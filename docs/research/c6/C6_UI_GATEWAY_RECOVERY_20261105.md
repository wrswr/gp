# C6 isolated browser gateway recovery record — 2026-11-05

## Scope

A local-only recovery attempt for the current-source Robyn UI acceptance package. It did not access production data, contact market-data providers, or change the application/backend source. The backend stayed on Docker network `lumo-c6-ui-isolated-20261105`, which Docker reported as `internal=true`; the only intended host bind was `127.0.0.1:18772`.

## Attempts and evidence

- Backend container `40955c91100e`: remained running, image `sha256:0a7cb848c29d78404aaf4acf0ce93fae54f2a874dde8533abba805af65a0931d`, read-only root, UID/GID `65532:65532`, internal network.
- Nginx image: `sha256:df221db836e1754089190208cee7eeda94f233197056426eda74a43ab1abeac2`.
- Nginx config SHA-256: `AC687EAC6AC3BAFA701191D0D03F06BC205D98158F2E32009DFEB60F5A0CA8FD`. It routes to the backend and sets temporary paths under `/tmp`.
- r03 container `lumo-c6-ui-gateway-20261105-r03` exited with code 2 because the image entrypoint received `-g` without the `nginx` command: `/docker-entrypoint.sh: exec: line 47: illegal option -g`. The failed container was retained.
- r04 used the `nginx` command and started as non-root with a read-only root and UID/GID-owned tmpfs mounts for `/tmp` and `/var/cache/nginx`. Its entrypoint completed without the prior cache/chown startup errors.
- r04 requested `127.0.0.1:18772:18772`, but Docker reported `HostConfig.PortBindings` for that port while `NetworkSettings.Ports` remained `{ "18772/tcp": [] }`; Windows `Invoke-WebRequest http://127.0.0.1:18772/research/c6` was actively refused. The Docker network was `internal=true`.
- A container-internal upstream probe did not return within the command observation window; its result is unverified and is not counted as a pass.
- r04 was stopped after the failed host reachability check (exit 0). No gateway is left running; the backend remains running on the internal network.

## Result

**Browser/gateway acceptance: not passed.** This attempt repaired the Nginx read-only/tmpfs startup failure, but did not establish a usable Windows loopback port mapping for the internal Docker network. No browser interaction or page acceptance is claimed from this record. The code-level regression and prior isolated headless Chromium result remain separate evidence only.

## Next action

Design and independently review a host-to-internal-network test bridge that preserves the backend's network isolation and exposes only loopback. Do not silently connect the gateway/backend to a general outbound bridge. Once that boundary is proven, reopen the browser acceptance with the exact local test URL and retain its request/result evidence.

## Follow-up r05 — local loopback path restored

A dedicated frontend bridge `lumo-c6-ui-loopback-20261105` was created on unused subnet `172.27.0.0/24` with `enable_ip_masquerade=false`, `enable_icc=false`, and default host binding `127.0.0.1`. Gateway r05 is attached to that bridge and the original `internal=true` backend network; the backend remains only on the internal network. The gateway container is read-only and runs as UID/GID `101:101`; its Nginx configuration is mounted read-only and writable temp paths are tmpfs.

The resulting Docker mapping is effective: `NetworkSettings.Ports` reports `127.0.0.1:18772`. Windows-host GETs returned `/` = HTTP 200 (466,484 bytes) and `/research/c6` = HTTP 200 (9,309 bytes; title `C6 历史研究摘要 · Lumo Trade`). r05 remains running for local manual/browser review. No external request or real market-data access was made. IP masquerading is disabled on the frontend bridge, but no external-connectivity probe was performed; this record does not claim a complete egress proof.

HTTP evidence is `lab_tmp/c6_live_ui_20261105/gateway-r05-http-result.json`; it records the route observations and network boundary. These host HTTP GETs establish reachability only. Actual Chrome visual interaction and authenticated user-flow acceptance remain pending; C6 remains `not_accepted` and forecast effect remains `not_confirmed`.

## 2026-11-05 user screenshot follow-up — summary file missing in container

The user screenshot showed the C6 page loaded but both research summary blocks reported that /app/data_store/c6_f4_research_summary.json was absent. The host aggregate file existed at E:\lumo-trade\data_store\c6_f4_research_summary.json, matched the reader's pinned SHA-256 6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00, and explicitly remains retrospective with effect status not_confirmed.

A derived local image lumo-c6-ui:20261105-r03 was built with --network=none from the previously reviewed C6 acceptance image. Its only added content is that aggregate JSON at the expected path with mode 0444 and owner 65532:65532. The replacement backend remains on the internal=true Docker network, runs as UID/GID 65532, has a read-only root, drops all capabilities, uses no-new-privileges, and keeps its temporary storage under /tmp. The isolated loopback nginx gateway was validated and reloaded to upstream 172.26.0.4 (r03).

Host-loopback verification returned /research/c6 HTTP 200 and the summary API returned the expected hash, all three 2,200/2,200 denominators, and effect_status=not_confirmed. No live provider, production data, or formal forecast was accessed/generated. The first backend verification mistakenly looked for API values in the HTML document itself; the page loads them through /api/c6/research-summary. That HTML-only assertion failed, then the API route was correctly checked and passed. The user's visible Chrome page still needs refresh/visual confirmation.

Machine-readable evidence: lab_tmp/c6_live_ui_20261105/summary-mount-r03-smoke.json; SHA-256 A1EE4E52576A3DAE5FD9E2050BB9957CB2EEDCB52BF6DC897BA38D54BE847D52.

## Focused browser rendering check — 2026-11-05

Headless Chrome/Playwright opened the exact loopback route at desktop (1280 px) and mobile (390 px) widths, with all non-loopback requests blocked. Both returned HTTP 200, rendered all three 2,200/2,200 horizon rows and five limitations, displayed the pinned summary SHA, and showed no missing-file message, JavaScript page errors, or horizontal overflow. The prominent effect status remained `not_confirmed`. This verifies the page consumes the repaired summary API; it is not authenticated-flow acceptance or evidence of genuine Lumo forecast accuracy. Screenshots and machine-readable result are `lab_tmp/c6_live_ui_20261105/summary-mount-browser-r01-{desktop,mobile}.png` and `summary-mount-browser-r01.json`; result SHA-256 `b54bd22b823c1477843fb5e7ce9f148a86645528c77d17dd4d6eb9288106dabe`.
