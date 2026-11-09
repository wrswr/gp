# Current C6 live-container browser verification — run-75

Date: 2026-11-07 (Asia/Shanghai)

## Result

The live C6 research page passed a read-only Chromium check from the Docker network. The browser request gate permitted only GETs to the lumo-trade application origin and blocked any other origin or method before sending. It loaded the page, both current C6 scripts and both summary APIs: **5/5 returned HTTP 200**, zero blocked/external requests, zero mutation attempts and zero page errors. No login, forecast or archive action was invoked.

The desktop document width was 1440/1440. The mobile 390×844 document width was 390/390; the live mobile screenshot was visually inspected. The rendered F3 section showed the selected R05 audit (5,815 checked artifacts) and runner execution proof (3,866/3,866). Both remain exploratory evidence only: F3 is not_accepted and F4 effect is not_confirmed.

## Runtime and URL

The running app is container b7ba04bb1a9e043d6f9b5fa87586312e42f5cf35deed80d5c76b587b123ad97e, image sha256:2dda0e37c5bdbd61841c62a563d835ed266cac124b55577fa6572639b3bf4f2d, healthy on host loopback port 7070. All five pinned runtime source hashes match the development files; see the run manifest. The correct current page URL is http://127.0.0.1:7070/research/c6.

The previously viewed URL http://127.0.0.1:18772/research/c6 refused the connection during this check; port 18772 is not the current Compose app. The app container was not rebuilt or changed during run-75. Other containers were untouched.

## Evidence

- Run manifest SHA-256: ca89be6d26ec5f38ded7a02c0e278a7acbaa05a89bed7699f4a461ba833ebaa2 (lab_tmp/c6_live_container_browser_run75_20261107/run-manifest.json).
- Result JSON SHA-256: 2e2b88a73ac459c3657faa5a08cf54ffd9116a450884ba49e8c80987b3a49894.
- Browser harness SHA-256: 5b972a27cf99923d77121d9bf6222831b337ba388205dc74da95e58fdc4ba7eb.
- Run log SHA-256: aad94241925d5db627d03e767c1bc4ce30318eb96a074af29cc6240d434d3063.
- Desktop screenshot SHA-256: 54df95a100ad6d9179443888692b8825b05a261bb6e0ff36b7d24294799f418e.
- Mobile screenshot SHA-256: c316049e69dae2dedc02c7cac18d5fbf4a7ed85cb6a2f79656698e76a03faa27.

## Acceptance boundary

This closes a current live-container page-render and source-freshness check only. It does not accept the BaoStock source or confirm prediction performance. Provider rights, PIT/knowledge-time evidence and complete action/revision lineage remain open for F3. F4 still lacks a contemporaneous Lumo forecast cohort and matured 252-session prospective labels. Overall C6 remains not_accepted.
