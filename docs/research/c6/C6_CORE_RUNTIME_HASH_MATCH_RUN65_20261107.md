# C6 core runtime/development hash match — run 65

Date: 2026-11-07 (Asia/Shanghai)

Read-only `sha256sum` inside the healthy `lumo-trade` container matched the current development tree for all 10 selected C6 application files. No container or runtime data was changed.

Container: ID `a7c2f17db05e`, image `sha256:4d35ab711ef7af3367a76f213b55727ede8215de264083ebbefeec529455037c`, loopback port `127.0.0.1:7070`.

| Path | SHA-256 in development and container |
|---|---|
| `webui/robyn_app.py` | `1a8fcc379726abb35b8c007f862d8ab35548f0e63bcd11e85fbfa1033c793406` |
| `webui/services/c6_candidate_snapshot_service.py` | `7d3be93b6953ebe01d527605627ef9f4b7b489dc5257baccc1a7db9e3c61115a` |
| `webui/services/daily_forecast_application_service.py` | `6aec3f29ffc745b18b37d6042fc63deece60ce652625382ccfbfea3babd83ed8` |
| `webui/services/daily_forecast_evaluation_service.py` | `837d8b6a82ce2949d8e8f15876b41e389a5d12a7eab25a34b07426501e5a50b0` |
| `data_store/daily_forecast_repo.py` | `1d1292482606324ab48136ecfcf376476e5bbaaba42fc3f9187e90bd287124a9` |
| `data_store/daily_forecast_input_reader.py` | `58235368679b4991a9f81784a0c4cc595c7bfcfe5fb5757d2c3f759a6c5ae4da` |
| `webui/templates/c6_research.html` | `0e195b49fc08b7b31449fc8c8690679e3b7bc001381da323acafd6c77c168202` |
| `webui/static/lumo_c6_candidate_pool.js` | `9b6a45f8bd26718a6229e994e7c2ecc537697f7d58732fec56c9fedcc4c2fcf1` |
| `webui/static/lumo_c6_quote_snapshot.js` | `0609394743c3ed9191e3ed4cc74bbba7f9c3af4448f72961c06ed7c3a87da9e2` |
| `webui/static/lumo_c6_daily_forecast.js` | `c8e1cd3fdc9f9851dff1ebf863748082e9f31abe44fa866826d31cf992eeec06` |

This confirms the live image contains the current source for candidate snapshot retention, daily forecast/archive/evaluation routing, read-only input admission, quote display, and the C6 page. It only resolves deployment freshness; it does not validate source rights, PIT completeness, actual after-hours classification, or forecast effectiveness. F3 remains `not_accepted`; F4 remains `not_confirmed`.
