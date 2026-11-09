# C6 development container refresh — run-76 (2026-11-07)

## Scope

Rebuilt and force-recreated only the local development Compose service `lumo-trade` from the current `E:\lumo-trade` build context, after the user requested replacing the old container with current project code. No source files or dependencies changed in this refresh. No data collection, provider/model request, login, forecast, archive write, production access, or trading action was performed.

## Container lifecycle

- Replaced container: `b7ba04bb1a9e043d6f9b5fa87586312e42f5cf35deed80d5c76b587b123ad97e`
- New container: `6ec2f85ffb1e92be2b3e2b4925564877c3c0a6aa3022c1b0352d5f2de9c6b04d`
- New image: `sha256:5356ce3fec15fe1e58e86a6a2df20b15ee829461df4f5b5602ba87c7238f63ee`
- Health: `healthy`; only published app port is `127.0.0.1:7070`.
- Persistent mount preserved: `E:\lumo-trade\runtime` → `/data/user`.
- Compose command scope: `docker compose build lumo-trade`; then `docker compose up -d --no-deps --force-recreate --wait --wait-timeout 180 lumo-trade`.
- Other Compose profiles/services were not recreated.

## Read-only runtime smoke

All returned HTTP 200:

- `/`
- `/research/c6`
- `/api/c6/research-summary`
- `/api/c6/f3-evidence-summary`

The F3 API still reports `formal_f3_acceptance=not_accepted`, `effect_status=not_confirmed`, and R05 Qlib execution `3866/3866` as integrity evidence only.

## Source equality

Container hashes exactly match the development files:

| File | SHA-256 |
|---|---|
| `analysis/c6_f3_evidence_summary.py` | `c15065c5277ca18c9c7954375f084f98f037aab9d83a4d4a836b1665d6a22c9f` |
| `data_store/c6_f3_evidence_summary.json` | `cf4656c779d740147b6295bf9ca12d0b6f982c30db2e64531f1413b8fbda6f74` |
| `webui/templates/c6_research.html` | `3c722923e4f05ca59b92b9b617eb63613319bad8e1d99935b71eb34d4b7ff06d` |
| `webui/static/lumo_c6_quote_snapshot.js` | `0609394743c3ed9191e3ed4cc74bbba7f9c3af4448f72961c06ed7c3a87da9e2` |
| `webui/static/lumo_c6_daily_forecast.js` | `c8e1cd3fdc9f9851dff1ebf863748082e9f31abe44fa866826d31cf992eeec06` |

## Result boundary

This is a container freshness/runtime health check, not a C6 acceptance run. It does not alter F3 source-rights/PIT/action-lineage gates or F4 prospective-cohort/effect gates. No code test suite was rerun.