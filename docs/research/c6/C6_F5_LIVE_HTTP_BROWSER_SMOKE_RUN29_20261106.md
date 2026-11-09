# C6 F5 live HTTP/browser smoke — run-29

Date: 2026-11-06  
Scope: isolated development Docker runtime, authenticated forecast-only UI/API smoke, Chromium desktop/mobile screenshots. No production service, provider collection, real quote data, or real model was used.

## Result

The saved browser result reports **20 checks passed**. The smoke exercised the actual Robyn HTTP server from the development image and two temporary AuthService accounts. Synthetic fixture rows were used.

- Candidate snapshot creation returned HTTP 201. The requested denominator was 3: 1 included, 1 excluded, 1 not evaluated. The first account listed one saved snapshot; the second account listed zero and received 404 for the first account's detail.
- The UI displayed the provenance-unverified state. Daily preview reached the live HTTP route using synthetic bars and remained `not_confirmed`.
- With the trusted daily evidence resolver absent, the formal forecast button stayed disabled and the route failed closed with HTTP 503 and `trusted_daily_evidence_resolver_not_configured`.
- Login/logout and session revocation passed for both temporary accounts. The runner recorded no page errors and no unexpected browser requests.
- Desktop and 390-pixel mobile screenshots were visually reviewed. The mobile document width was 390 pixels, with no horizontal overflow.

The image was the test-only image `lumo-trade:c6-f5-live-http-run27`, immutable ID `sha256:aa78b4ac1a49b60a0ecfb3d7835f1a2916be5193695ce082ce8919c1ef0da02c`, size 1,205,230,178 bytes. Image configuration uses UID/GID 10001 and sets `KRONOS_OFFLINE_TEST_MODE=1` and `C6_TEST_NETWORK_GUARD=1`. Startup logs confirm background scheduler/data jobs were disabled.

The browser harness stubbed five unrelated dashboard API calls and the unrelated `cdn.plot.ly/plotly-2.32.0.min.js` asset. The browser request guard recorded no unexpected requests. Separately, the app process attempted DNS resolution for `vip.stock.finance.sina.com.cn` twice; the container's network guard denied both attempts before connection. No external response was received.

## Evidence and reproducibility limits

The artifact directory is `lab_tmp/c6_f5_live_http_browser_run29_20261106/`. The copied runner has stale embedded labels: `result.json` says `run-27` and `live-localhost-http-docker-internal-network`, and the console says `RUN27`, although the saved run directory is run-29 and the image is the `run27` test image. The raw artifacts are preserved unchanged; this report identifies the attempt by its actual directory and hashes rather than correcting the result file. Treat the functional assertions as a successful isolated smoke, with the run-label/mode mismatch retained as a traceability defect.

Cleanup was checked after execution: no matching test container or named volume remained, and no listener remained on host port 18775.

This is not a live deployment acceptance, a real-provider/no-egress proof beyond the observed DNS guard events, or evidence of forecast accuracy. The resolver was intentionally unavailable and all bars/candidates were synthetic. The five dashboard APIs and Plotly asset were test stubs. F3 market-data admission and F4 prospective outcome confirmation remain open.

## Pinned artifacts

| Item | SHA-256 / identifier |
|---|---|
| Test image | `sha256:aa78b4ac1a49b60a0ecfb3d7835f1a2916be5193695ce082ce8919c1ef0da02c` |
| `webui/robyn_app.py` | `f6a1447b317c7613f5711a26b9f654a20c3370b8c64da8ce2015ceca97cafab1` |
| `webui/services/auth_service.py` | `d1fcac0c85e45154be390c71061d63faa2657b74d36b61f023145ca538761988` |
| `webui/services/c6_candidate_snapshot_service.py` | `7d3be93b6953ebe01d527605627ef9f4b7b489dc5257baccc1a7db9e3c61115a` |
| `webui/templates/index.html` | `0bf97d8616a6a66896a2f339042b95a13380096c31fd5528d843aba659cf6313` |
| Browser runner | `ae7db84cd9ee4dcd511a262e7ca4e3e24d82c472e9fe14f7a9c9505fc08ba7a5` |
| `browser/result.json` | `239ad6eaa551a6845d2185afdc7a5420214baf342eba878149acd08754bbabe2` |
| Desktop screenshot | `152ae3e239194cadcc9d99fb92be61af724b4abf772c72b140f62e79fd68e8a4` |
| Mobile screenshot | `0910ca4a54d03773598691f1a0981a978096a1f6240e97b25d7df2ce84f8790d` |
| Browser console log | `87e185978441320005852cac831121672580baae33defeeac8f888401104cef4` |
| Runtime container log | `c2fc61ea39fb796d6b7a48d8b09162208bc64dc6251e05d238b199105f70a683` |

