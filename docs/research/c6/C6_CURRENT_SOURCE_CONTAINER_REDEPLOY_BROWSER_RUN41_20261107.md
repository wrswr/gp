# Current-source container replacement and browser smoke — run-41 (2026-11-07)

## Deployment result

The stale local development container was replaced with the current-source candidate image at the user's request.

- Compose service: lumo-trade only; command used the existing E:\lumo-trade\compose.yaml with --no-deps --force-recreate --no-build.
- New image tag: lumo-trade:local.
- New image ID: sha256:2ef4e841214121f970078704d16f74bf2792cb58a5354833ad76aec0f1beb3e6.
- New container ID: 2d41d0f96f24bf50eb545c640eb0db0c9fa73e40844e9bfab987cb6b1c8b053c.
- After replacement, all 18 selected current-source hashes were re-read inside the running container and matched the development files; evidence manifest: lab_tmp/c6_source_current_image_20261107_run01/image-source-hashes.txt.
- State: running and healthy; loopback published as 127.0.0.1:7070.
- Persistent bind mount remains E:\lumo-trade\runtime -> /data/user. No data volume was removed and no explicit migration command was run.
- Old image retained as rollback tag lumo-trade:rollback-20261107-r01, image ID sha256:04aef25ec3130ff1d4a772fdf94bdf97bcda099191358db79d521ed787e0e3fc.
- Compose used --no-deps. Existing Natapp container was not recreated or modified.

## Runtime checks

After replacement, the container was healthy. Windows-host requests returned:

- GET /: HTTP 200
- GET /research/c6: HTTP 200
- GET /api/c6/research-summary: HTTP 200, effect_status=not_confirmed, summary SHA-256 6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00

Image identity, container ID, port and mount were re-read from Docker after Compose completed. The old container was replaced; the persistent runtime directory remains attached.

## Browser visual smoke

The installed Chrome browser engine loaded the deployed 7070 page at desktop (1440 px) and mobile (390 px) viewports. Assertions passed in both:

- Page title and heading rendered as C6 research page.
- Summary API completed, displayed 3 horizon rows and the pinned summary SHA.
- Page clearly retained effect_status=not_confirmed.
- No missing-summary message, console errors, uncaught page errors or horizontal overflow.
- All 8 observed browser requests were to 127.0.0.1:7070 and returned HTTP 200; requests to any external host would have been blocked.

Screenshots and raw evidence:
- lab_tmp/c6_source_current_image_20261107_run01/browser-live-smoke-run03.json — SHA-256 4DB5C84E89C3F6760D1B50BBB88F75039535AF1A9B1EA16A645669221A88F470
- Desktop screenshot — SHA-256 9F6634631A7227910D40C9D0A916879DDB8F7C691A8F9D762B95E47929CE6C2E
- Mobile screenshot — SHA-256 6E248C252F1053F2DBD7E868405CC0C169B3190E2AB23D8746FE88010AF5A5A3
- Docker Compose recreate log — SHA-256 613CE3125EA0E3C1B2E1A12C1202DC30D86CCE49B20045EC139E26E400A8D2DA

The first two browser harness attempts did not reach the page: run-01 lacked Playwright's headless shell; run-02 pointed at a nonexistent bundled Chromium executable. Both setup failures are preserved. Run-03 used the already installed Chrome executable and passed.

## Scope

This verifies the new image is active at 7070 and the C6 summary page renders at desktop/mobile sizes. It does not prove authentication with a real account, candidate persistence across a real logged-in account, live quote/provider semantics, F3 source admission, or genuine prospective forecast effect. F3 remains not_accepted and F4 remains not_confirmed. No buy/sell, order, or portfolio execution path was used.