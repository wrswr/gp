# F3 BaoStock public terms and method review — 2026-11-07

## Public pages checked

- Official BaoStock homepage/platform overview: https://www.baostock.com/
- Official access rules and rate limits: https://www.baostock.com/blacklist
- Official local adjustment-factor method: https://www.baostock.com/mainContent?file=localdatafactorInfo.md
- Official factor introduction PDF: https://www.baostock.com/helpdocs/pdf/BaoStock%E5%A4%8D%E6%9D%83%E5%9B%A0%E5%AD%90%E7%AE%80%E4%BB%8B.pdf

The reviewed pages document APIs, a 50,000-request daily limit, prohibition on concurrent API connections, and examples for saving bars/factors locally and calculating adjusted prices for research. In the reviewed material, I did not find an explicit license or grant covering retention, redistribution, or use of BaoStock data in a customer-facing product. This is a bounded source review, not a claim that no such terms exist elsewhere.

## Local intake connection

The current BaoStock R02 intake audit reports 5,252/5,252 requested bars, but 0 adjustment-factor artifacts and 0 dividend-event artifacts; it also records no provider publication/knowledge-time evidence and no independently confirmed rights basis. Existing local collector phases can collect factors and a bounded dividend sample, but collecting them would not itself establish source permission or historical as-known-time lineage.

## Decision

Keep the BaoStock bundle exploratory and keep F3 `not_accepted`. No further BaoStock API requests were made for this review. To resolve the rights item, obtain an applicable written data-use statement or provider terms reference; separately preserve and audit adjustment/action coverage and availability timestamps. F4 remains `not_confirmed` regardless of this source review because actual contemporaneous Lumo forecasts and a matured prospective cohort are still required.