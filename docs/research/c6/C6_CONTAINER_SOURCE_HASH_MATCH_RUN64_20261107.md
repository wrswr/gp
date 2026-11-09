# C6 container/source hash match — run 64

Date: 2026-11-07 (Asia/Shanghai)

Read-only Docker inspection of the live `lumo-trade` container confirmed its C6 research page assets exactly match the development tree. The container remained healthy on `127.0.0.1:7070`; no rebuild, restart, or file write was performed.

Container: `lumo-trade`, ID `a7c2f17db05e`, image ID `sha256:4d35ab711ef7af3367a76f213b55727ede8215de264083ebbefeec529455037c`.

| File | Development SHA-256 | Container SHA-256 | Match |
|---|---|---|---|
| `webui/templates/c6_research.html` | `0e195b49fc08b7b31449fc8c8690679e3b7bc001381da323acafd6c77c168202` | `0e195b49fc08b7b31449fc8c8690679e3b7bc001381da323acafd6c77c168202` | yes |
| `webui/static/lumo_c6_quote_snapshot.js` | `0609394743c3ed9191e3ed4cc74bbba7f9c3af4448f72961c06ed7c3a87da9e2` | `0609394743c3ed9191e3ed4cc74bbba7f9c3af4448f72961c06ed7c3a87da9e2` | yes |
| `webui/static/lumo_c6_daily_forecast.js` | `c8e1cd3fdc9f9851dff1ebf863748082e9f31abe44fa866826d31cf992eeec06` | `c8e1cd3fdc9f9851dff1ebf863748082e9f31abe44fa866826d31cf992eeec06` | yes |

Combined with run-63's actual-container Chrome GET-only rendering, this confirms the current C6 page/scripts are deployed, not stale. It does not alter acceptance: F3 remains `not_accepted`; F4 remains `not_confirmed`.
