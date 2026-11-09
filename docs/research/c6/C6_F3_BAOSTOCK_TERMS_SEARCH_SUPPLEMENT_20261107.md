# F3 BaoStock official terms search supplement — 2026-11-07

## Scope

Read-only public-web review of official BaoStock pages for the data-use/redistribution grant needed before admitting the R05 package to a customer-facing trusted resolver. No provider API call, login, collection, or data upload occurred.

## Sources checked

- BaoStock API knowledge base: https://www.baostock.com/api/
- BaoStock access rules: https://www.baostock.com/blacklist
- BaoStock local adjustment-factor method: https://www.baostock.com/mainContent?file=localdatafactorInfo.md
- BaoStock factor introduction: https://www.baostock.com/helpdocs/pdf/BaoStock%E5%A4%8D%E6%9D%83%E5%9B%A0%E5%AD%90%E7%AE%80%E4%BB%8B.pdf

The official API knowledge base describes API documentation, update timing, market-data scope, and access-rule pages. Exact-domain searches for copyright/data-use language, an agreement, or redistribution terms returned no official search result. Direct page fetches exposed only the site shell in this review, so this search cannot prove that no separate terms or private provider grant exists.

## Decision

This search did not produce the missing explicit permission statement for retaining, transforming, or displaying the provider data in the product. Keep the BaoStock R05 bundle exploratory and outside the trusted resolver; F3 stays `not_accepted`. This is a bounded public-source finding, not a legal conclusion. F4 remains `not_confirmed`, independently, because it requires immutable contemporaneous forecasts plus a matured 252-session cohort.

To close this specific gate, obtain a written provider terms page or direct provider confirmation that identifies the intended use (internal research versus customer-facing display/retention), the relevant fields/history, and retention/redistribution limits. Existing local integrity receipts remain valid only for their selected sample scope.

## Evidence references

- Existing bounded review: `C6_F3_BAOSTOCK_PUBLIC_TERMS_REVIEW_20261107.md`.
- R05 selected-scope integrity audit: `C6_F3_R05_AUDIT_CLOSEOUT_RUN46_20261107.md`.
