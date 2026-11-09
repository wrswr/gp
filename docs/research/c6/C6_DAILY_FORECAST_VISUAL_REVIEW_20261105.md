# C6 Daily Forecast UI — Visual and Interaction Review (2026-11-05)

## Scope

Reviewed the current `stock_analysis_home.html` page and the C6 quote snapshot/daily forecast controls in desktop and mobile Chromium viewports. Chromium was launched headlessly by the existing Playwright smoke test against the in-process Robyn `TestClient`; no deployed/production service was started. All fixtures and account credentials were synthetic. The browser intercepted every page request and denied external DNS; the Python socket guard recorded no non-loopback attempts.

The workflow covered the real rendered template and local UI scripts, K-line request, quote snapshot display, baseline preview, synthetic account login, empty-account archive evaluation, mocked model-load response, fail-closed formal-run request, and logout. It verifies UI/API wiring and deterministic safeguards, not real data or forecast quality.

## Finding and fix

The first mobile pass detected an actionable layout defect: at a 390 px viewport, the C6 action region/button rendered at 533 px. The document hid the overflow, so a document-level overflow check alone missed controls extending beyond the visible content. The underlying chart area is a CSS grid whose implicit track inherited a large minimum width from chart content.

The template now gives `.chart-wrap` an explicit `minmax(0, 1fr)` track, constrains grid children to `min-width: 0` / `max-width: 100%`, and constrains the C6 snapshot card to the available width. The final C6 action region and button are 306 px at a 390 px viewport; the document remains 390 px wide. The test also serves the repository's local `lumo_trade_icon.png` rather than returning an empty image response, so screenshots show the real local icon without network access.

## Final run

Command:

```powershell
& 'E:\lumo-trade\.venv-webui\Scripts\python.exe' 'E:\lumo-trade\tests\browser_c6_daily_robyn_integration_smoke.py'
```

Outcome: `C6_DAILY_ROBYN_BROWSER_INTEGRATION_PASSED routes=12 python_socket_attempts=0`; exit code 0. The result records 12 API route requests, zero browser page errors, no non-loopback Python socket attempts, desktop card width 1188 px with no internal overflow, and mobile action width 306 px in a 390 px viewport. The formal-run route intentionally returned 503 because `trusted_daily_evidence_resolver_not_configured`; no forecast was persisted and `effect_status` remains `not_confirmed`.

Artifacts:

- Run directory: `E:\lumo-trade\lab_tmp\c6_daily_robyn_browser_e2e_20261103\run-135555`
- Result JSON SHA-256: `EA30AAAB812610520B07A46F2C9937AF048EB27276D2A18FF23331B58D52B0FC`
- Test log SHA-256: `D4A7C9DDA808278CE6CD9933E6F824514D6E2CF3FDF76C8943A463CAB793DDC3`
- Desktop screenshot SHA-256: `CC89560023F62CF541E1B39D740FEDC71B0F442EFB714728A02B752D9D5C11FA`
- Mobile screenshot SHA-256: `E23BBF3C8EEFE170BBA46C39E00123E09E891567DD65F24E8F2DAD9ECEB47D00`
- Template SHA-256: `78CD1F6CC74E39EAA382A16C9791DE01E1E29294EB3F1A0DD591618EBF66CF14`
- Browser smoke SHA-256: `5D38CFF86764DFAFCA3E7B63AF9C181A4C805D5508AD27CD77E2B134EAE6D538`

## Preserved failed iteration

Run `135016` failed the strengthened mobile assertion and retained the measured 533 px parent/button width in `run-diagnostic-20261105-135213.log`. The final CSS correction and run `135555` supersede that defect for the checked viewport; the failed run was not deleted. Intermediate successful run `135314` preceded the local icon response correction and is also retained.

## Acceptance boundary

This is a focused synthetic UI/API interaction and responsive-layout acceptance for the current local template and browser harness. It does not verify the user's open Chrome tab, the old `127.0.0.1:7070` deployment, a gateway/real authenticated session, genuine market-data rights/PIT lineage, real-model inference, or real forecast accuracy. C6 remains `not_accepted`; real effect remains `not_confirmed`.

The subsequent full source-pinned run-19 regression includes the current template, browser harness, local icon, and corrected `test_robyn_app.py` option-copy assertion: 43 Python files / 456 passed / 15 subtests / 0 failures, 3 Node scripts / 23 scenarios, and 96 pinned paths with zero drift. Run-18's one stale option-copy assertion failure and the focused 1/1 correction are retained; run-19 is the final full green regression. See `C6_CURRENT_CHECKPOINT_20261105.md` for manifest and raw-result hashes. The run-19 browser check is still headless isolated TestClient; it does not exercise the user's visible Chrome tab or deployed `127.0.0.1:7070` service.
