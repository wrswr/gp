# C6 current-source container refresh — run 47 (2026-11-07)

## Outcome

Rebuilt the `lumo-trade:local` image from `E:\lumo-trade` with the repository Dockerfile (`docker compose build --pull=false lumo-trade`) and force-recreated only the `lumo-trade` service (`docker compose up -d --no-deps --force-recreate lumo-trade`). Compose removed the prior main application container and started the replacement. The new container is healthy.

- Previous container ID: `713ac5c6fb0cd36757511e70c0d38d6e55e9951ef7ff7e99ea85644f1ce698ff`
- New container ID: `7af1129370d5bcc319ab09e9c04cc353def12deed5d252aca7d08387e1f00535`
- New image ID: `sha256:c1f7d2e3965cc1fc4fd0255e25c6af9a44a48e37c121cc4327b05722e894e089`
- Container start time: `2026-11-06T20:51:42.586036598Z`
- Compose keeps `E:\lumo-trade\runtime` mounted at `/data/user`; no user data volume was removed.

## Source identity

Before the rebuild, the following selected C6 package files in the old container already matched the development tree. After the rebuild, they still match exactly:

| File | SHA-256 |
|---|---|
| `webui/services/daily_forecast_application_service.py` | `6aec3f29ffc745b18b37d6042fc63deece60ce652625382ccfbfea3babd83ed8` |
| `data_store/daily_forecast_repo.py` | `ce8efdb82efa6a463f106277f0c3739aaebc07ffdae422864abaca7ef116a428` |
| `webui/static/lumo_c6_daily_forecast.js` | `2c450e47ff5e2ff2d60c146f32eff512cf21f771f6ba2ce54e8f7656a0286919` |
| `webui/templates/c6_research.html` | `2bc00c1db40ed7287dbfa664e40a02decce1a065c184fb305735f3eda48371a0` |
| `data_store/c6_f4_research_summary.json` | `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00` |

The rebuild therefore refreshed the image/container, but the selected C6 runtime sources had not drifted from the prior container.

## Runtime checks

- Docker health: `running`, `healthy`.
- `GET http://127.0.0.1:7070/`: HTTP 200.
- `GET http://127.0.0.1:7070/research/c6`: HTTP 200.
- `GET http://127.0.0.1:7070/api/c6/research-summary`: HTTP 200; exact summary hash above; `effect_status=not_confirmed`.
- Only the main app service was recreated. Other test containers and Natapp were not changed.

The Compose service publishes loopback port 7070. This run does not establish that a separately observed browser URL on port 18772 is the same process.

## Scope boundary

This is a current-source image/container refresh and HTTP smoke, not a C6 model/data acceptance. F3 source admission remains `not_accepted`; F4 prospective forecast-effect confirmation remains `not_confirmed`; no production data, live provider collection, trading, or order action was performed.
