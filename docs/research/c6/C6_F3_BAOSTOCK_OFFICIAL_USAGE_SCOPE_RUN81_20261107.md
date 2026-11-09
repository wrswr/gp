# C6 F3 BaoStock official usage-rights scope check — run-81 (2026-11-07)

## Scope and sources

Read-only exact-domain review of BaoStock's official public portal/API knowledge-base entry points and official access-rules page. No account, API login, data download, collection, or provider contact occurred.

- Official portal: https://www.baostock.com/
- Official access rules: https://www.baostock.com/blacklist

The portal describes BaoStock as a free securities-data platform and advertises API documentation, daily updates, and data coverage. The access-rules page states an API ceiling of 50,000 requests/day and disallows concurrent connections; it describes blacklist controls. The pages reviewed did not yield a clear grant covering retention/use in an application, historical research redistribution, upstream source rights, or revisions/point-in-time publication. Direct page extraction returned a site shell, so this is a bounded review, not proof that no separate terms or permission exist.

## Decision

The free-access label and API rate rules are not sufficient evidence for `permission_status=verified`. Do not promote BaoStock R05 into the trusted resolver on this basis. F3 remains `not_accepted`; F4 remains `not_confirmed`. To close the rights sub-gate, obtain provider terms or written permission explicitly covering the intended internal retention/research use; separately preserve source, PIT/knowledge-time, calendar, and corporate-action lineage evidence. No new crawl was launched.

## Existing scope remains unchanged

This finding does not invalidate the R05 integrity work (5,815 checked artifacts; Qlib runner 3,866/3,866); it limits the acceptance claim to exploratory integrity only. No code, runtime configuration, account archive, or production state changed.