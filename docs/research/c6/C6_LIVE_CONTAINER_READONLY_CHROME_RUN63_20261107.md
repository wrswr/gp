# C6 live container read-only Chrome verification — run 63

Date: 2026-11-07 (Asia/Shanghai)

## Result

The current `lumo-trade` container rendered `/research/c6` in local Chrome 156.0.8078.80. This was a read-only visit: the browser allowed only GET requests to `127.0.0.1:7070`, blocked any other origin and every non-GET request, and did not log in or invoke forecast/archive actions.

- Page and both research-summary APIs plus both C6 scripts returned HTTP 200 (5 first-party GETs; no external request attempts and no mutation attempts).
- No browser page errors.
- Desktop viewport: 1440×1000. Mobile viewport/document width: 390/390; mobile screenshot was visually checked and has no horizontal overflow.
- Visible F3 status is `not_accepted`; its offline Qlib 0.9.7 runner shows 3,866/3,866 execution-verified. This is runner evidence only, not data-source admission.
- Visible F4 summary is the public Qlib CN retrospective sample, Qlib 0.9.5, 22 sessions. Effect remains `not_confirmed`; it is not a contemporaneous Lumo forecast cohort.

The `lumo-trade` container was healthy during the check (`sha256:4d35ab711ef7af3367a76f213b55727ede8215de264083ebbefeec529455037c`, loopback port 7070). No container was changed; the unrelated Natapp container was untouched.

## Evidence

- Harness: `lab_tmp/c6_live_app_browser_run63_20261107/verify_live_c6_page.py`, SHA-256 `91F89E15952F09902DBEBBCF952CA39D581ED9A11559EA176F54E1DE3CAB6997`.
- Result: `lab_tmp/c6_live_app_browser_run63_20261107/result.json`, SHA-256 `90336C523174964708CECD2305BD206A1B12283B73D04D10B1AB4A3968A03593`.
- Desktop screenshot: `lab_tmp/c6_live_app_browser_run63_20261107/live-c6-desktop.png`, SHA-256 `8711DFC8B97C6C731B11947DDCB151B0330BB60535E87D815233ADE55EE64EE5`.
- Mobile screenshot: `lab_tmp/c6_live_app_browser_run63_20261107/live-c6-mobile.png`, SHA-256 `9C43BB1781A30809D4A9446096A6A5E91567475B5B18E189D9EDF5C94EF4D664`.
- F3 summary SHA-256: `7fcd03abe6d7a51e8d042ac5d677af96ab72c9f9c8103242417c1305df844aca`.
- F4 summary SHA-256: `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00`.

## Acceptance boundary

This verifies the actual deployed page/API presentation and safe read-only rendering. It does not upgrade F3 or F4. F3 remains `not_accepted` while provider-use rights, historical PIT/knowledge-time completeness, and full corporate-action/revision lineage remain unproven. F4 remains `not_confirmed`: the displayed retrospective study has only 22 sessions and no contemporaneous archived Lumo forecast cohort. Existing forecast/archive APIs remain forecast-only and do not create trading actions.
