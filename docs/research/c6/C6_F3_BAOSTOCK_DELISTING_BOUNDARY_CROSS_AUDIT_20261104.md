# BaoStock delisting-boundary cross-audit — 2026-11-04

This note cross-checks three securities whose BaoStock security-master `outDate` falls inside the receipt-bound 2025-03-10..2025-06-20 snapshot window. Listing/delisting dates were checked against issuer or exchange notices; the membership observations come from the previously integrity-audited daily snapshots.

## Results

| Security | Official delisting / delisting date | Prior session snapshot | Delisting-date snapshot | Interpretation |
|---|---|---|---|---|
| `sz.300117` | 2025-04-30 | 2025-04-29: present, `tradeStatus=0` | 2025-04-30: present, `tradeStatus=0` | Still listed in that date's universe but suspended; membership must not be confused with tradability. |
| `sz.300630` | 2025-05-22 | 2025-05-21: present, `tradeStatus=1` | 2025-05-22: absent | Last trading session is the prior day; removed on delisting date. |
| `sz.300108` | 2025-05-29 | 2025-05-28: present, `tradeStatus=0` | 2025-05-29: absent | Suspended before delisting and absent on delisting date. |

The official issuer notice for 300117 specifies its delisting/delisting date as 2025-04-30. The official exchange notice for 300630 gives delisting and removal date 2025-05-22, with delisting-period trading ending the prior session. The official issuer notice for 300108 gives delisting date 2025-05-29. Source URLs are included below.

## Evidence hashes

| Evidence | SHA-256 |
|---|---|
| BaoStock `security_basic.csv.gz` | `2a828e41b79db916ebe6141f104cb3d658c55bdb8227aab4c224d6ac291aafcf` |
| Prior audited 70-session audit JSON | `83229896F9E12436F5B35A4CA6B82EB8292457A41EC14559AEF91D8D4EB57BF5` |
| `universe/day=2025-04-29.csv.gz` | `b21c53ac952abef77f1fa9eaf4dd7ed6206c10f5785978d971e2827d179db022` |
| `universe/day=2025-04-30.csv.gz` | `0cecf04f5c159cbf38022c6c13c813e778e0d2ce2bccfd3643c4bec89888471f` |
| `universe/day=2025-05-21.csv.gz` | `a6910f3c4808b0d5b690b99db7ae2795aa800630249025be4a1b2f139f144ad4` |
| `universe/day=2025-05-22.csv.gz` | `3e73ad2a543191670d30fdb8da23416696a88d0447d7788bb2be664bef2773c9` |
| `universe/day=2025-05-28.csv.gz` | `bdac702477167b7d17580afb12aa28ccd46f91dffc943a8db3fcf776bd5ea874` |
| `universe/day=2025-05-29.csv.gz` | `09072a56e2c42fba8a5841c8c7d76f851d313049e68d43606ae3a31daad6c01e` |

## Sources

- 300117 issuer delisting/removal notice (2025-04-29): https://file.finance.sina.com.cn/211.154.219.97%3A9494/MRGG/CNSESZ_STOCK/2025/2025-4/2025-04-29/11071396.PDF
- 300630 SZSE issuer notice states delisting/removal date 2025-05-22: https://disc.static.szse.cn/download/disc/disk03/finalpage/2025-05-21/58b04443-b9f9-4f00-99de-1ab3ab8bb5c5.PDF
- 300108 issuer delisting/removal notice (2025-05-29): https://static.cninfo.com.cn/finalpage/2025-05-29/1223713336.PDF
- BaoStock API docs define `tradeStatus=1` as normal trading and `tradeStatus=0` as suspended: https://github.com/baostock/baostock/blob/master/docs/pythonAPI.md

## Acceptance limit

All three examples match a coherent *security membership vs tradability* distinction: a halted but still-listed security can remain in a date snapshot, while a delisted security is removed; final tradable day can precede the removal date. This is only a three-case boundary check, not proof of complete delisted-history coverage or provider publication-time completeness. Security membership and daily tradability must be separate fields in F3/F4 datasets. F3 remains `not_accepted`; F4 remains `not_confirmed`.
