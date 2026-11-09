# C6 current project container rebuild and stale UI container cleanup — run-42 (2026-11-07)

## Action

- Rebuilt `lumo-trade:local` from current `E:\lumo-trade` using `compose.yaml` and local cached base/dependency layers (`docker compose ... build --pull=false lumo-trade`). The Docker build context was 141.50 kB; all dependency-install layers were cached, and the source copy plus runtime import smoke completed successfully.
- Compose force-recreated only the `lumo-trade` service (`--no-deps --force-recreate`). Old container `2d41d0f96f24bf50eb545c640eb0db0c9fa73e40844e9bfab987cb6b1c8b053c` was replaced by `59d53e65db15bcb49d11c45975de8f62c885ae3a5f3186ba1ed1f5ec5dc285a`.
- New image ID: `sha256:9fb35a38d63aee894ebb0df69be3349d61e6496fe0cc95ddf3496cc2b7aacedc`.
- Preserved writable persistent bind mount `E:\lumo-trade\runtime -> /data/user`; no volume, database, or runtime directory was removed.
- Removed eight stopped legacy `lumo-c6-ui-*` app/gateway containers. The UI app containers had no mounts; the gateways only had the old read-only nginx config mount. Their image layers and config files were retained. Other test/browser containers and `lumo-trade-natapp` were left untouched.

## Verification

- Container state: `running`, health: `healthy`; local binding: `127.0.0.1:7070->7070/tcp`.
- 18 runtime source/data files from the prior current-source manifest were rehashed against `E:\lumo-trade`; `0` source-to-image mismatches.
- `GET /`: HTTP 200; `GET /research/c6`: HTTP 200; `GET /api/c6/research-summary`: HTTP 200, `effect_status=not_confirmed`.
- Legacy `127.0.0.1:18772` gateway was exited and had no listener before cleanup. Use `http://127.0.0.1:7070/research/c6` for the current project.

## Scope

This refreshes the local development container only. It does not modify production or start data collection. F3 remains `not_accepted`; forecast effect remains `not_confirmed`.