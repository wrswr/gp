# F3 raw-audit page offline Chromium smoke — run-74

Date: 2026-11-07 (Asia/Shanghai)

## Result

The current C6 research page/browser harness passed **9/9 scenarios** in Playwright 1.64.1 / Chromium 156.0.8078.4. The browser made 13 intercepted synthetic fixture requests, with zero non-fixture requests and zero page errors. The checked 390×844 mobile layout has a 390px document width and no horizontal overflow. The screenshot was inspected.

The browser test ran in the cached Playwright Docker image with --network none, a read-only container filesystem and read-only source mount. It made no provider/model calls and wrote no forecast archive. The temporary PyPI install was only for the isolated Playwright runtime: Playwright 1.64.1, pyee 14.0.0, greenlet 3.5.6 and typing-extensions 4.16.0. The installed tree is 425 files / 148762144 bytes, with aggregate tree hash ec08aaab3cc55054a33771d93f67fddf8a92fef2749d9f743bfdf85570ba82bb.

## Runtime freshness

The live lumo-trade container is b7ba04bb1a9e043d6f9b5fa87586312e42f5cf35deed80d5c76b587b123ad97e, image sha256:2dda0e37c5bdbd61841c62a563d835ed266cac124b55577fa6572639b3bf4f2d, state running, health healthy, bound only to 127.0.0.1:7070. The five checked runtime source hashes exactly match the development tree. The C6 page and both summary APIs returned HTTP 200. No rebuild or container removal was needed during run-74; the existing healthy app already serves the current source. Natapp and unrelated containers were left untouched.

## Attempts

- Attempt 01 failed before the browser test because the cached Playwright browser image did not include the Python Playwright package. Log SHA-256: 0f41789937d99212b3e214d2b96c3d79fda3ebc078750b6180e39fa128337adb.
- Attempt 02 installed the pinned package set from official PyPI, then ran the test offline. It passed 9/9. Log SHA-256: 971c150bb0a5f89ea98b8410e7c031039bcfb61fbf415984af6b47c19c5eb180.
- The Playwright package install log SHA-256 is f09e483e657e074270206ef6192e35bc7d91c65b315c91c5150a319e366a2d32.

## Acceptance boundary

This closes the run-73 visual-browser setup gap and verifies the current development page's synthetic browser interactions. It does not accept the source data. F3 remains not_accepted: provider-use rights, historical PIT/knowledge-time completeness and full corporate-action/revision lineage are unresolved. F4 remains not_confirmed: a contemporaneous Lumo forecast cohort and matured prospective labels are still absent. Overall C6 remains not_accepted.

## Evidence

- Run manifest SHA-256: 3eeea569a3ed192f713d2d6fbbf6bdf2b92b22d4dc1945a7379d98c41d54e766 — lab_tmp/c6_f3_raw_audit_browser_run74_20261107/run-manifest.json.
- Browser result SHA-256: 4e16acd675949f1f56cb502cf649acb1bbb7b99119262e96d304d963558e8936.
- Screenshot SHA-256: 76f94fab6a045c68606cb829a08a73361827e1930397e4d3a4968f0135d35033.
- Package tree SHA-256: ec08aaab3cc55054a33771d93f67fddf8a92fef2749d9f743bfdf85570ba82bb.
- Current runtime source hashes and full artifact paths are listed in the run manifest.
