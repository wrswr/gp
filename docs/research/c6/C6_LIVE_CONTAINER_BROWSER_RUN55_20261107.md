# C6 live development-container browser verification — run-55 (2026-11-07)

The actual Docker-served page at http://127.0.0.1:7070/research/c6 passed Chromium desktop and mobile checks. This supplements run-54, which rendered current source through Robyn TestClient.

## Runtime identity

- Container: `215c19f44e8bb900cf021712c854819083fc1e80ce61ec394d9c0e79255f1012`.
- Image: `sha256:33f40ab742d2393769c0c70a4b9a2fa4c1326852a784f0ad821a8a2316a7c001`.
- Container health was rechecked after verification: `healthy`.
- Deployed/current research template SHA-256: `d2fc19f545cc5a5f6cd1c132d398efa8b3562abb31eba9ec0e4a5d7dd37a8594` (run-52 content comparison).

## Verified behavior

- Five requests returned HTTP 200: research page, quote script, daily-forecast script, historical research-summary API, F3 evidence-summary API.
- At 390px: document width 390px, main width 390px, F3 card right edge 372px. The metric table is 620px inside its own 312px scroll wrapper; F3 status scroll/client widths are 312/312.
- At 1440px: document width 1440px; main width 1036px; F3 card right edge 1220px.
- Browser request routing allowed only `http://127.0.0.1:7070`; zero external requests and zero page errors were observed.
- Mobile screenshot was visually inspected and confirms contained cards, controls and wrapped evidence text.
- Displayed state remains F3 `not_accepted`, F4 `not_confirmed`.

## Preserved artifacts

Directory: `lab_tmp/c6_live_container_browser_run55_20261107/`.

| Artifact | SHA-256 |
|---|---|
| `result.json` | `c11e9c2b1337f0b0fd51f16511f4f097170486ae3596f98f1c15377ae41021db` |
| `smoke.py` | `d5b2db59f6c3b6577b1dc41071087b53aaf654093c1ba2483f964c96900b1259` |
| `run.log` | `1e7316d1771c847bf3666e6ba628b8909e14dba064d67e5a21a23a077ec89f11` |
| `live-mobile.png` | `062111f8e0edb0fb3c452bd906a9b571f86d9b46b3a57a05f851623c95049366` |
| `live-desktop.png` | `a4b55367821908d2c5cbbb80d3cb7c882cb5422411588acb376181d5f4912d3c` |

Run-55 verifies deployed page/assets/read-only APIs and responsive rendering. Authenticated write workflows remain covered by their separate synthetic/isolated evidence. F3 source admission and F4 prospective confirmation remain open.
