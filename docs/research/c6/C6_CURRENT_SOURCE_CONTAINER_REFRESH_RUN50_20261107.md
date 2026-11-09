# Current-source container refresh — run-50 (2026-11-07)

- Executed from E:\lumo-trade Compose project: docker compose up -d --build --force-recreate lumo-trade.
- Rebuilt lumo-trade:local from the current Docker build context; Docker reused cached OS/runtime dependency layers and recopied the project source layer.
- Replaced container 7af1129370d5bcc319ab09e9c04cc353def12deed5d252aca7d08387e1f00535 with d057efdddbac68eaaebb9b62a9df6a273103b7961f24ac0f16bbb352d62e79c8.
- New image: sha256:5d996f61279294753a052e37d7a82802da8155df58b93baaf113e62914b7e3ec; app container is healthy on 127.0.0.1:7070.
- Preserved the only user-data bind mount: E:\lumo-trade\runtime -> /data/user. No other container was recreated or stopped.
- Six inspected runtime files matched host SHA-256 after rebuild:
  - analysis/daily_forecast_service.py: 56994787ec45b7bca5ac5e0f9081f715062e3f6dc3d09879d0749781ef3d89bc
  - webui/services/daily_forecast_application_service.py: 6aec3f29ffc745b18b37d6042fc63deece60ce652625382ccfbfea3babd83ed8
  - webui/static/lumo_c6_daily_forecast.js: 2c450e47ff5e2ff2d60c146f32eff512cf21f771f6ba2ce54e8f7656a0286919
  - analysis/c6_research_summary.py: 698ed9b215e82d11904cc8c8e31243efb8eed3e90dd564808706660d9f33b209
  - webui/robyn_app.py: f6a1447b317c7613f5711a26b9f654a20c3370b8c64da8ce2015ceca97cafab1
  - webui/templates/c6_research.html: 2bc00c1db40ed7287dbfa664e40a02decce1a065c184fb305735f3eda48371a0
- Runtime smoke only (no full test suite): /, /research/c6, and /api/c6/research-summary returned HTTP 200. API retains status=exploratory_retrospective_not_formal_acceptance and effect_status=not_confirmed.
- 127.0.0.1:18772 refused the connection during this check; it is not the current Compose app endpoint. Use http://127.0.0.1:7070/research/c6.
- Before rebuilding, the selected core file hashes already matched the host. The refresh packages the current full build context but does not prove that the earlier 18772 page was caused by stale source. C6 gates are unchanged: F3 remains not_accepted; genuine prospective F4 effect remains not_confirmed.
