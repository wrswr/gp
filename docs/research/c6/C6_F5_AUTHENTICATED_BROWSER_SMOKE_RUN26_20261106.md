# C6 F5 authenticated browser smoke — run-26 (2026-11-06)

## Result

Two isolated Chromium browser flows passed against the development source's actual Robyn handlers and a temporary AuthService account database. The data and model inputs were synthetic. No production server, market provider, or non-loopback network was used. This is F5 authenticated interaction evidence; it does not accept F3 data, confirm forecast effectiveness, or certify a deployed runtime.

## Candidate snapshot flow

- Runner: `E:\lumo-trade\lab_tmp\c6_f5_authenticated_candidate_browser_20261106\browser_c6_candidate_real_auth_smoke_r05.py`
- Runner SHA-256: `E4E1E5DB7EC9B9BFB982303B8624132920FCEBA563A0D88FD3B1C993BCB1CF99`
- Result: `E:\lumo-trade\lab_tmp\c6_f5_authenticated_candidate_browser_20261106\run-211539\result.json`
- Result SHA-256: `D69F111F6651026E221B4AE85CB35F3D772BE0AAB3F9998AC9730F5405929C93`
- API transcript SHA-256: `87170024DA346D8CA3794946581F94A7F02E68A8BB287BB48D485D11FEEB51B1`
- Desktop/mobile screenshots SHA-256: `7B13931D7247207D744CFB878AC55B72AEBCFAD16454BE86190661EC5BB5A20C` / `214383DCF87CD843F8CE48EB3A7BE6A74534D5441259A47F8F819BA58C222468`
- Flow: actual AuthService login -> synthetic screener query -> persist full candidate snapshot -> list/detail -> logout.
- Denominator: requested 120; included 42; excluded 78; not evaluated 0; only 10 rows returned for display. Snapshot reports `caller_declared_unverified` provenance.
- A second temporary account listed zero snapshots and received 404 on cross-account detail fetch, including when spoofing `X-User-ID` and `user_id` query input. No full private member set was exposed in the screener response.
- No page errors or non-loopback Python socket attempts; browser storage did not retain the credential/token.

## Daily forecast flow

- Runner: `E:\lumo-trade\lab_tmp\c6_f5_authenticated_candidate_browser_20261106\browser_c6_daily_real_auth_smoke_r02.py`
- Runner SHA-256: `C4683A204FE1DF811949E82A8136E07D15B496755D8CA366F48853F193280F4F`
- Result SHA-256: `2E38017C8EFA45075821217F985AFB72EBE920671E2AD43B57FB0373BA2E9FB3`
- Desktop/mobile screenshots SHA-256: `CC89560023F62CF541E1B39D740FEDC71B0F442EFB714728A02B752D9D5C11FA` / `E23BBF3C8EEFE170BBA46C39E00123E09E891567DD65F24E8F2DAD9ECEB47D00`
- Flow: actual AuthService login and evaluation route, synthetic K-line preview, model-load stub, then formal forecast request with the evidence resolver deliberately disabled.
- Expected fail-closed result: formal request HTTP 503; `effect_status=not_confirmed`; UI makes no forecast claim from the unverified quote. Login/logout, preview, evaluation, responsive layout, and no-overflow checks passed.
- No page errors, non-loopback Python socket attempts, or external browser DNS requests.

## Source and harness boundaries

The runners imported the local development source and actual Robyn `TestClient` handlers. Current post-run source hashes recorded during this audit:

| File | SHA-256 |
|---|---|
| `webui/robyn_app.py` | `F6A1447B317C7613F5711A26B9F654A20C3370B8C64DA8CE2015CECA97CAFAB1` |
| `webui/services/auth_service.py` | `D1FCAC0C85E45154BE390C71061D63FAA2657B74D36B61F023145CA538761988` |
| `webui/services/market_intelligence.py` | `9931AAE6EBA7ECB8DEE51A683C1FF8601A4519A0140F6F0FC1894CDA71920145` |
| `webui/services/c6_candidate_snapshot_service.py` | `7D3BE93B6953EBE01D527605627EF9F4B7B489DC5257BACCC1A7DB9E3C61115A` |
| `webui/templates/index.html` | `0BF97D8616A6A66896A2F339042B95A13380096C31FD5528D843ABA659CF6313` |

These are post-run worktree hashes; this ad hoc smoke did not include a pre-run source-lock manifest or packaged image. It is not a source-frozen release acceptance. All browser/API data were intercepted or locally synthesized; AuthService wrote only into each run's temporary user-data directory. Credentials and bearer tokens are redacted from evidence.

Harness setup failures were retained: candidate revisions r01-r03 had generation/compile issues; r04 failed due to a missing `secrets` import; final r05 passed. Daily r01 failed due to a missing `secrets` import; r02 passed. These were harness-only attempts; no production server was launched.

## Acceptance status

- F5 authenticated browser interaction: **passed for these isolated synthetic flows**.
- Account isolation and full-candidate denominator UI/API path: **passed for this synthetic test**.
- Trusted market provenance, admitted F3 evidence, actual model forecast execution, prospective accuracy, and deployed browser behavior: **not confirmed**.
- Overall C6: **not accepted**. F3 source/PIT/corporate-action admission and F4 prospective cohort gates remain open.

