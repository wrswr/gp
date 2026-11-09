# F3 Qlib index-membership discrepancy follow-up — 2026-11-05

## Finding

The sole v2 coverage alert is **historically explainable, but not resolved for a complete point-in-time dataset**. It must not be deleted from the audit or auto-normalized to the successor security.

The frozen Qlib package has these exact facts:

- `csi300.txt` contains seven `SHT00018` intervals from 2005-04-08 through 2007-01-03.
- `all.txt` contains no `SHT00018`; its SHA-256 is `eb2a31e683e288e9629501bd4705583ab5a329f4ed9f70fddca75ef41d5d1e8b`.
- `csi300.txt` SHA-256 is `29913856f1d81a734cf531c1c5e4584218b1383840ed80f9dbffd3e538de2adf`.
- `all.txt` has `SH600018` from 2006-10-26; `csi300.txt` has it from 2007-01-04. The archive contains `features/sh600018`, but no `features/sht00018`.
- These values are from the archived package identified in [the v2 TAR audit](C6_F3_QLIB_TAR_STREAM_AUDIT_20261105.md), archive SHA-256 `dc917293925635189e982f47d35b960c3db8a9c3f11312c937673c8afdec21aa`.

## External cross-check

The Shanghai Stock Exchange's 2005 sample-list page identifies stock code `600018` as 上港集箱: <https://www.sse.com.cn/market/sseindex/diclosure/c/c_20150911_3984896.shtml>. A historical market page identifies 上港集箱's ticker as `T00018`: <https://finance.sina.com.cn/realstock/company/shT00018/nc.shtml>. The archive code `SHT00018` is consistent with the `SH` market prefix plus that historical ticker; the archive publisher has not supplied a signed identifier crosswalk, so this interpretation remains an evidence-backed inference.

An SSE-hosted filing states that Shanghai International Port Group absorbed Shanghai Port Container Co. and that the new group's shares began trading on 2006-10-26, with a 1:4.5 exchange ratio: <https://static.sse.com.cn/stock/disclosure/announcement/c/202409/601456_20240927_9KJG.pdf>. This supports treating `SHT00018` and `SH600018` as predecessor/successor identities connected by a corporate action, not as interchangeable strings.

## C6 impact and disposition

The package records index membership for the predecessor through 2007-01-03 but supplies no corresponding predecessor feature series. The successor feature series begins 2006-10-26, so filling the gap by relabeling successor bars would erase the exchange ratio and corporate-action boundary. For research using those early dates, this is a genuine coverage/lineage gap. It does not by itself show that later-period bars are malformed, but it prevents claiming complete historical PIT coverage across the affected intervals.

Keep the v2 receipt's `index_symbols_missing_from_all` alert and exit code 3. Do not patch the source lists, map the old identifier to the successor in code, or treat a synthetic mapping as real market evidence. To resolve the historical gap, the source owner must provide a verifiable instrument crosswalk/corporate-action record and eligible predecessor prices, or the project must explicitly approve a narrower evaluation date range and record the excluded interval. The latter would be a scoped research decision, not proof that the archive is complete.

This follow-up does not independently review the TAR auditor implementation, establish market-data rights, or start/confirm the prospective Lumo evaluation. F3 remains `not_accepted`; F4 effect remains `not_confirmed`; overall C6 remains `not_accepted`.
