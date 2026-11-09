# C6 trusted-source blocker UI and current-source deployment — run-80 (2026-11-07)

## Change

The formal daily-forecast UI now translates common fail-closed service reason codes into clear Chinese explanations while retaining the exact diagnostic code. A blocked request explicitly states that no forecast was generated or archived. This does not bypass the signed evidence resolver.

## Verification

- `node tests/test_c6_daily_forecast_ui.cjs`: **12 scenarios passed**, exit 0.
- Updated UI source SHA-256: `605468eda5ef87fa47c3fea8b7e4d950a182131b76ea5da76d03d2dd018e6dd7`.
- Updated Node test SHA-256: `f6a9483593d40f7999bac3907ceb4ed55543ca49605a2babcf447cd08d7ac90b`; test asserts the translated missing-evidence explanation, retained reason code, and no forecast render.
- Rebuilt and force-recreated only Compose service `lumo-trade`; persistent user-data mount and unrelated containers were left untouched.
- Current container: `7c8a8528e4057b6f09cb736655f2967bec49463bb42a72842976b27a54a849e4`; image `sha256:504c42823cbfea323f9e096dd54a893515544b193300bb6e7cee95fe64a289a7`; health `running/healthy`; app bound only to loopback port 7070.
- Host and container JS SHA-256 match exactly. `/`, `/research/c6`, `/api/c6/research-summary`, and `/api/c6/f3-evidence-summary` return HTTP 200; the F3 API reports 3,866/3,866 runner verification and `not_accepted` formal status. Port 18772 remains unavailable and is not this app.
- Live F4 summary remains a retrospective 22-session Qlib 0.9.5 replay; `effect_status=not_confirmed`.

## Scope and remaining gates

No provider/model call, login, forecast, archive write, data collection, production access, or trade occurred. F3 remains `not_accepted` because source rights, PIT/knowledge-time and complete corporate-action lineage are not established. F4 actual prospective effect remains `not_confirmed`; genuine confirmation still requires admitted source evidence, authenticated immutable contemporaneous Lumo forecast/input rows, and 252 mature sessions. This UI change does not promote any acceptance state.