# C6 candidate snapshot live UI check — run-67 (2026-11-07)

## Result

Passed a read-only render check against the current development app at `http://127.0.0.1:7070/desktop/screener` using Chrome 156.0.8078.80. The candidate query button, archive status, login fields, and C6 snapshot hook rendered. The archive list remained hidden while logged out. An unauthenticated GET to `/api/c6/candidate-snapshots?limit=20` returned `401 authorization_required`.

## Responsive defect found and fixed

Before the fix, a 390 px viewport produced a 542 px document width. The mobile `.toolbar` grid item retained its min-content width due to the long task-status text. Added `min-width: 0` to `.toolbar` in the existing `max-width: 720px` block. Afterward, the live page measured 390 px at a 390 px viewport; desktop measured 1,440 px at 1,440 px. Visual screenshots were inspected.

- Source: `webui/static/lumo_desktop.css`
- SHA-256: `76C83B699270C6A03774955EF3E5CEDF3F93219591FE644E77FB7E03CDFC19AA`
- Change: mobile `.toolbar { min-width: 0; }`

## Development container refresh

Rebuilt and recreated only the Compose `lumo-trade` service with `docker compose up -d --build lumo-trade`. The new container is healthy and the page returns HTTP 200. Its `/app/webui/static/lumo_desktop.css` SHA-256 exactly matches the development source. `E:\lumo-trade\runtime` remains the `/data/user` bind mount; Natapp was not targeted.

- Container ID: `29556b854a069d028093986b28f3663fd12fc677cdf85a8d6eb6a6d1eede733b`
- Image ID: `sha256:7ec5b5762fd55bf601954f4ca6dbb7c6f3ef0cd2da2521d42c493ec84e942068`
- Health: `healthy`

## Safety and test boundaries

The browser check allowed local page/static GETs only. Five automatic app-shell API GETs and the Plotly CDN request were blocked; all non-GET requests and all other origins were blocked. There were zero page errors and zero mutation attempts. No login, candidate query, snapshot creation/view, market-data request, or archive write was performed.

The first diagnostic established the overflow. A subsequent browser-harness attempt initially blocked its own explicit auth probe; the corrected harness then hit a screenshot-argument typo. Both were harness errors, not application failures. The corrected run passed; the final machine-readable result and screenshots are under `lab_tmp/c6_candidate_live_browser_run66_20261107/` (`result-run67.json`, `candidate-desktop-run67.png`, `candidate-mobile-run67.png`).

This is a render/responsive/auth-gate check only. It does not verify the authenticated archive workflow or real-data provenance and does not change F3=`not_accepted` or F4=`not_confirmed`.

## Isolated authenticated route/browser integration

Also passed `tests/browser_c6_candidate_robyn_integration_smoke.py`: Chrome drove the real in-process Robyn login, candidate query, snapshot save, account-scoped list/detail, and logout handlers with a temporary account store and synthetic screener result. It verified the 120-member denominator (42 included, 78 excluded, 10 displayed), that private full members are not returned in the query response, local storage remains empty, and the saved detail retains the query filters and denominator. Mobile 390 px remained overflow-free with the source CSS fix. All browser requests were intercepted and non-loopback Python sockets denied; no provider, market data, production DB, or external endpoint was used. Result SHA-256: `658373d38efbc2ec97a8d1b8cc6f915982081081de76730f6eb853cd52da0f2c`.

The companion JavaScript contract test `node tests/test_c6_candidate_pool_ui.cjs` passed all 9 scenarios, covering authentication, archive confirmation/list/detail, malformed requests, logout/revocation failure, and stale-session response handling.
