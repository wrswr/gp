# C6 mobile layout regression — run-54 (2026-11-07)

## CSS contract regression

- Added static regression assertions that the C6 page's mobile breakpoint constrains `main`, header/card/table/control containers and header children to the viewport, and wraps status/supporting text. The historical result table remains intentionally scrollable within its wrapper.
- Changed test: `tests/test_c6_f5_research_summary.py`, SHA-256 `409846F83DBB1182196F68F97611F7D690B2391F361435FB053F9D3B79E9F29B`.
- Page template SHA-256: `D2FC19F545CC5A5F6CD1C132D398EFA8B3562ABB31EBA9EC0E4A5D7DD37A8594`; this matches the deployed container copy at `/app/webui/templates/c6_research.html`.
- Targeted files `tests/test_c6_f3_evidence_summary.py` and `tests/test_c6_f5_research_summary.py`: **14 passed**, zero failures/errors/skips, 6.37s. Log SHA-256 `9A68C7D29949562B08487D737293AA6CE44E84FECD0FA532E3E1AF146D4BED51`.

## Rendered browser verification

- Extended `tests/browser_c6_daily_robyn_integration_smoke.py` to load `/research/c6`, serve its two C6 scripts and route both read-only summary APIs through Robyn `TestClient`, then assert the research page remains within a 390px viewport. Existing all-request interception and Python socket guard remained enabled.
- First browser attempt is preserved in `browser-smoke-f3-research.log`: it failed because the fixture did not yet serve the two research-page static scripts. This was a harness routing omission, not a page assertion result.
- Corrected second attempt passed: `C6_DAILY_ROBYN_BROWSER_INTEGRATION_PASSED routes=14 python_socket_attempts=0`; result SHA-256 `2A9D3D13AB5B6F95BB4189B4E5D55BA14C3DF1111BA25627E73D6D9BEC8F3E2D`.
- Mobile research-page geometry from the browser: viewport 390px, document width 390px, page width 390px, F3 card right edge 372px; result-table wrapper 312px wide contains the 620px table; the F3 status element has scroll/client widths 312/312. No page errors or external Python socket attempts.
- Rendered screenshot: `E:\lumo-trade\lab_tmp\c6_daily_robyn_browser_e2e_20261103\run-055758\research-mobile.png`, SHA-256 `062111F8E0EDB0FB3C452BD906A9B571F86D9B46B3A57A05F851623C95049366`.
- Updated browser test SHA-256: `698AE626557F58F43C0F6D030B460859F095B5CE6137F2CEF11602B6DF1505AD`.

The `lumo-trade` application container remains healthy and contains the exact page-template hash above; no rebuild was needed because the added browser fixture/test code does not change application runtime files. F3 remains `not_accepted`; F4 remains `not_confirmed`.
