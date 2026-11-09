# C6 F3 BaoStock rights review — run 83

Date: 2026-11-07

## Scope and result

Reviewed the currently visible official BaoStock homepage, stock-basic API documentation, local adjustment-factor instructions, and access-rules page, plus exact-domain searches for data-use, copyright, authorization, and service terms. The pages describe the API, access limits, data fields, and examples for exporting rows to CSV or calculating adjusted prices locally. The reviewed material did not expose an explicit grant for retaining BaoStock data for internal application/research use, displaying derived product outputs, or redistribution.

Direct page extraction returned only the site's shell in this review; search-indexed official documentation was available. This is a bounded evidence gap, not proof that no separate terms or grant exists. No message was sent to BaoStock and no provider endpoint was called.

## F3 consequence

Keep the local R05 package in exploratory intake and leave `permission_status` unverified. Do not promote the signed trusted-source bundle or present this review as a legal conclusion. A written provider grant/terms citation covering the intended use (private research, retention, application display, and any redistribution) would resolve only the rights gate; historical PIT membership, publication/knowledge-time, and the complete action/revision ledger remain separate F3 requirements.

## Primary sources reviewed

- <https://baostock.com/>
- <https://www.baostock.com/mainContent?file=stockBasic.md>
- <https://www.baostock.com/mainContent?file=localdatafactorInfo.md>
- <https://www.baostock.com/blacklist>

## Status

F3 remains `not_accepted`; F4 remains `not_confirmed`. No code, data, or runtime state changed. No test, crawler, forecast, or production access was run.
