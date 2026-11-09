# Current-source Linux HTTP acceptance progress

## Runtime and scope

The supplied `http://127.0.0.1:7070/` is served by container `lumo-trade`, image `sha256:04aef25ec3130ff1d4a772fdf94bdf97bcda099191358db79d521ed787e0e3fc`, created on 2026-10-20. Its only bind mount is `E:\lumo-trade\runtime` at `/data/user`. Its application/template hashes differ from the development source. `/research/c6` returned `Not found`, and `/app/webui/templates/c6_research.html` was absent.

An isolated acceptance image was built offline using that installed dependency image and a current-source snapshot. Image r02 is `sha256:0a7cb848c29d78404aaf4acf0ce93fae54f2a874dde8533abba805af65a0931d`. Its source manifest contains 464 entries with SHA-256 `ccec730bc2b9e9f96780b12de329ea24cfb4b71878d8ee25d2003802fdaa76ad`.

Container `lumo-c6-ui-20261105-r02` runs the real Robyn HTTP server under UID 65532 with a read-only root, temporary `/tmp` storage, 768 MiB RAM, one CPU, dropped capabilities, and an internal Docker network. Observed idle memory was 86.51 MiB. The acceptance bootstrap replaces the application's background startup event, suppresses constructor-triggered industry refresh, disables model imports, and sets the trusted daily input resolver unavailable. It blocks external Python socket connections. These changes exist solely in the temporary acceptance package. Authentication, candidate snapshot routes and account storage use the application implementations.

## HTTP results

The loopback HTTP probe inside the Linux container passed **17/17** checks with temporary accounts and synthetic three-member query data.

- C6 research route and three UI scripts returned 200.
- Unauthenticated identity returned 401. A real HTTP login returned an accepted session. Authenticated identity matched the account.
- Candidate snapshot creation returned 201 and retained all three requested slots, with one included, one excluded and one unevaluated. Caller provenance remained `caller_declared_unverified`.
- The owner could read the snapshot. The second account received 404 and an empty listing.
- A formal daily forecast without trusted input returned 503 with `trusted_daily_evidence_resolver_not_configured`.
- Logout succeeded, followed by 401 for the revoked token.

Result file `lab_tmp/c6_live_ui_20261105/http-check-r01.json` has SHA-256 `ece0e78516300e60f5aa7bcfee028c026f1f3afc4f656efc2ca42c50883b28f2`.

An additional real HTTP/1.1 authentication-header probe passed **7/7** checks. A single valid token returned 200. Two different accounts' Authorization fields, repeated copies of the same token, case-varied duplicate field names, and a comma-coalesced credentials field all returned 401 with `authorization_header_ambiguous`. A caller-provided query user ID without authentication returned 401, and an invalid token returned 401. The probe used fresh temporary account sessions and revoked both afterwards. Result `lab_tmp/c6_live_ui_20261105/http-headers-r01.json` has SHA-256 `3b08d9b408d3392c3a48716112667b8c98e9dabd5dbbdd47e8385cbb9dbf1c1c`. This covers the direct Robyn boundary. The stopped gateway's header forwarding remains outside this evidence.

## Retained failures and browser gate

Image r01 omitted `finetune`, causing an import failure. The r02 snapshot includes that package. The first gateway attempt failed on a restricted chown, and its replacement failed on default cache paths under a read-only filesystem. The gateway configuration now uses `/tmp` for each cache directory. The subsequent gateway restart command was rejected by automatic approval review with `blocked by policy` and no more specific reason. Restart did not occur. Failed containers/logs remain available.

Docker did not publish the application's port from its internal network. A separate non-root nginx gateway is configured on host loopback port 18772, forwarding only to the acceptance backend. Container `lumo-c6-ui-gateway-20261105-r02` remains stopped pending the rejected restart action. Browser access to the test page therefore remains unverified. The native Chrome connector was unavailable, and the in-app browser was used for the original 7070 inspection.

## Remaining acceptance requirements

C6 remains `not_accepted`, and actual forecast effect remains `not_confirmed`. This run establishes current-source HTTP authentication and account-isolation behavior using temporary accounts. Browser login/interactions, trusted market-input admission and successful formal forecasting, actual provider semantics, point-in-time evidence and mature prospective forecasts remain required. The data collection is still incomplete at 2,241 of 5,252 securities. The preregistered 252-session confirmation period remains outstanding.

The existing run-17 evidence was also re-read. It reports 456 pytest cases and 15 passed subtests, while the XML contains 456 `testcase` elements. The prior checkpoint's description of 471 JUnit test cases was a counting error. The 23 Node scenarios and 94 unchanged source/test hashes were confirmed separately.

## 2026-11-05 local endpoint recheck

Read-only GETs from the Windows host returned `http://127.0.0.1:7070/` = HTTP 200 (449,523 response bytes), `http://127.0.0.1:7070/research/c6` = HTTP 404, and `http://127.0.0.1:18772/research/c6` = connection refused. Docker inspection showed the isolated gateway container exited with code 1; the acceptance backend remained running. The prior gateway start action was rejected by automatic approval review, so it was not retried. Windows Chrome automation also stopped because it could not determine the current browser URL with enough confidence to enforce policy. No browser UI interaction was completed in this recheck.

The BaoStock round-robin intake was also checked without scanning bar contents. Its collector lock still names PID 10864, but that PID is absent. The output contains 2,241 bar files, 2,241 matching receipt files, and 0 partial files out of the planned 5,252 securities. The collector is stopped; the lock is stale. No lock removal or collector restart was attempted because the previous restart action was rejected by automatic approval review.

## 2026-11-05 proxy bypass and endpoint recheck (addendum)

Windows Internet Settings report the proxy enabled, with a configured proxy server, and a loopback bypass rule matching 127.0.0.1/localhost/<local>; WinHTTP reports direct access. Explicit no-proxy curl requests reached the loopback services: :7070/ returned HTTP 200 (449,523 bytes), :7070/research/c6 returned HTTP 404, and :18772/research/c6 returned HTTP 200 (9,309 bytes). Thus the system proxy is not needed to reach these endpoints, and the old :7070 instance lacks the C6 route. This does not rule out a Chrome-specific proxy extension or custom browser launch setting. Computer Use could not verify the visible Chrome tab because it could not determine the current URL with sufficient confidence; no browser setting was changed.

Machine-readable evidence: lab_tmp/c6_live_ui_20261105/proxy-http-recheck-r01.json; SHA-256 B5CFBD670DE05BDB6031266E84406BD34987D5A33A61F155C09516F74DEC3441.
