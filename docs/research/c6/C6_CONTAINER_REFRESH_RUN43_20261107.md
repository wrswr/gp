# C6 Docker source refresh — run 43 (2026-11-07)

## Finding

The `lumo-trade` web application had already been rebuilt after the latest web runtime changes: its key runtime files matched the source tree. The F3 research helper `research/c6_baostock_intake.py`, however, had changed after that image was built (source SHA-256 `25e2f0d8e4a0d7a01b5044dec96cf568714e3ed37bd996ce0448aacdf0a7ba70`; prior image SHA-256 `6c53c4525f2750e285c625d4abccc6ce52cfc18ecaa576d5afab07d39dec4a1d`). The browser URL from the supplied screenshot used port 18772, where no listener was present; the current app is bound to `127.0.0.1:7070`.

## Action

Rebuilt from `E:\lumo-trade` with `docker compose build --pull=false lumo-trade` and recreated only the `lumo-trade` service using `up -d --no-deps --force-recreate`. The persistent `E:\lumo-trade\runtime -> /data/user` bind mount was preserved. No data collection or production service was started.

## Verification

- Container ID: `dd1fe18feada55882e89793779cd7016f57c7642d28b89321f2256080e729f6f`
- Image ID: `sha256:46590680ce760b09b6d617fff136237d7c7e26dfd9dbde30c7d541585a4b1ee1`
- State: running, healthy; port `127.0.0.1:7070->7070/tcp`
- `/app/research/c6_baostock_intake.py` SHA-256 matches source: `25e2f0d8e4a0d7a01b5044dec96cf568714e3ed37bd996ce0448aacdf0a7ba70`
- `/app/webui/services/daily_forecast_application_service.py` SHA-256 matches source: `6aec3f29ffc745b18b37d6042fc63deece60ce652625382ccfbfea3babd83ed8`
- `/app/data_store/c6_f4_research_summary.json` SHA-256 matches source: `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`
- `GET /`, `GET /research/c6`, `GET /api/c6/research-summary`: HTTP 200. The API still correctly reports `effect_status=not_confirmed`.
- `http://127.0.0.1:18772/research/c6`: connection refused at verification time.
