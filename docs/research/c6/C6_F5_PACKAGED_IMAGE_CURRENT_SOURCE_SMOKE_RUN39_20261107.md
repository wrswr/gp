# F5 packaged development image smoke — run-39 (2026-11-07)

## Result

PASS: the cached development image itself (without mounting the host source tree) contains the current F5 route, template, and pinned research summary, and serves both routes in an isolated Robyn TestClient smoke.

- Image tag: `lumo-trade:c6-f5-live-http-run27`.
- Image ID: `sha256:aa78b4ac1a49b60a0ecfb3d7835f1a2916be5193695ce082ce8919c1ef0da02c`.
- Container: ephemeral with `--rm`, Docker `network=none`, read-only root filesystem, non-root UID/GID 10001, 1 GiB memory cap, no published ports; `/tmp` and `/data/user` were disposable tmpfs.
- The only host mount was the read-only smoke script directory; no source checkout or runtime/database directory was mounted.
- Image SHA-256 checks matched current development source for `webui/robyn_app.py` (`F6A1447B317C7613F5711A26B9F654A20C3370B8C64DA8CE2015CECA97CAFAB1`), `analysis/c6_research_summary.py` (`698ED9B215E82D11904CC8C8E31243EFB8EED3E90DD564808706660D9F33B209`), `webui/templates/c6_research.html` (`2BC00C1DB40ED7287DBFA664E40A02DECCE1A065C184FB305735F3EDA48371A0`), and `data_store/c6_f4_research_summary.json` (`6352E588412CB3CE923E24AA0D5CF3AE55543FC54BC991EAB0DA25EBF4CEEF00`).
- `GET /api/c6/research-summary`: HTTP 200, `effect_status=not_confirmed`, response summary SHA matched the packaged artifact.
- `GET /research/c6`: HTTP 200, page shows the unconfirmed status and does not disclose `/app/data_store`.
- Full log: `lab_tmp/c6_f5_packaged_image_smoke_run39_20261107/packaged-image-smoke.log` (SHA-256 `E90C64CB35C735D5DBD8D5C3FED4D3B66D530688CAA914329F85F2C744F65E8C`). The `--rm` test container was removed.

## Scope

This proves the cached development image package and these two F5 routes match the current relevant source artifacts. It does not prove that the active `lumo-trade` container uses this image: the active container still uses the separate old `lumo-trade:local` image, with no source bind mount; its summary route returned 404. No active container was restarted or changed.

Overall C6 remains `not_accepted`: F3 source/PIT/action admission and F4 real prospective-effect confirmation are still open. The packaged summary intentionally remains `not_confirmed`.
