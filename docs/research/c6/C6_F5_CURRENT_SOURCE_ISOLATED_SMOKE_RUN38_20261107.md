# F5 current-source isolated route smoke — run-38 (2026-11-07)

## Result

PASS for current development-source API/page route behavior in an isolated Robyn TestClient smoke.

- Source: read-only bind mount `E:\lumo-trade` -> `/app`.
- Dependency image: cached `lumo-trade:c6-f5-live-http-run27`; the image was used as a Python/Robyn environment. This run did not rebuild an image or update the active runtime.
- Isolation: Docker `network=none`, read-only root filesystem, UID/GID 10001, 1 GiB memory limit, no published ports; `/tmp` and `/data/user` were disposable tmpfs. No production runtime/database mount was used.
- `GET /api/c6/research-summary`: HTTP 200; `effect_status=not_confirmed`; API summary SHA-256 matched the current source artifact `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`.
- `GET /research/c6`: HTTP 200; page retained the not-confirmed status and did not expose `/app/data_store`.
- Direct smoke script SHA-256: $smokeHash.
- Result JSON SHA-256: $resultHash.
- Full Docker log SHA-256: $logHash.
- Before/after source hash manifests are preserved in `lab_tmp/c6_f5_current_source_smoke_run38_20261107/`; they are identical. The `--rm` container was removed; the existing `lumo-trade` container remains running unchanged.

## Preserved setup attempts

- Run-36 could not start its pytest file because the cached image has no `pytest` module (`No module named pytest`). No test assertions ran in that attempt.
- Run-37 reached app import but failed during setup because the disposable `/data/user` tmpfs was not writable by UID 10001. No route assertions ran in that attempt.
- Both attempts remain preserved in their respective run directories; run-38 corrects the tmpfs ownership and directly exercises both routes.

## Acceptance boundary

This establishes an isolated route/page smoke against the current read-only-mounted development source. It is not a fresh-image build, Chromium visual acceptance, authenticated real-user deployment test, or update of the active `lumo-trade:local` runtime. The active container remains on the old image and the earlier `/api/c6/research-summary` request there returned HTTP 404.

Overall C6 remains `not_accepted`: F3 source rights, PIT/knowledge-time and corporate-action evidence remain open; F4 genuine prospective forecast effectiveness remains `not_confirmed` and requires admitted data plus the registered 252-session maturation period.
