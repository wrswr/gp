# C6 F3 CNEquity alternate-source review — run 01 (2026-11-07)

## Scope

Read the current CNEquity project documentation at `https://github.com/rootSunc/CNEquity` and its published dataset/source/legal pages. No source clone, package installation, data collection, provider request, or project configuration change was made. The user previously said they would handle additional market-data collection, so this review stops at source capability and gap analysis.

## Potential contribution

CNEquity is a potentially useful implementation/data-lake candidate, not a ready-made dataset:

- Its project says code is Apache-2.0, but the production data lake is not shipped in the repository; each downloaded dataset remains subject to its upstream provider's terms.
- Its documentation advertises a no-token baseline with a three-year core A-share history and a `full` profile reaching daily bars from 2016. Core tables include instruments, trading calendar/status, daily bars, corporate actions, adjustment factors, and industry/index data.
- Curated rows carry `source`, `data_version`, and `fetched_at`; announcement index rows have announcement dates and support `as_of` reads.
- Corporate-action repair can retain issuer notices, announcement identifiers, PDF page references and PDF SHA-256, and leaves ambiguous/correction-chain cases unresolved rather than filling them.
- It explicitly states that current constituents cannot be backdated. Official CSI/CNI index snapshots are retained on their observed/effective dates, but historical coverage varies by index and dates before the first retained snapshot remain unknown.

These semantics could provide stronger offline evidence than a merged snapshot for selected horizons, especially for provenance, event reconciliation and observed PIT membership.

## Remaining blockers

1. The source project itself says open-source code does not grant rights to fetched data. Its source-policy matrix treats unverified permission as `unknown`; primary providers include TDX, EastMoney, Sina, BaoStock and CNINFO, with source-specific terms to be checked. Therefore code license and public accessibility do not admit its resulting data to the trusted resolver.
2. It does not ship a dataset; getting rows requires running collection. No collection was started in this review.
3. It documents finite and uneven historical coverage. Full-profile daily bars begin in 2016; some index membership histories begin later or only accumulate; some security-status history is incomplete, especially BSE historical ST. Coverage would need frozen-scope validation before use.
4. Corporate actions are primarily keyed by ex-date; issuer notices improve evidence for some fields but do not promise a complete announcement/revision ledger for every event.
5. This does not produce contemporaneous Lumo forecasts. F4 still needs immutable forecast/input snapshots and a fully matured prospective cohort.

## Decision

Classify CNEquity as **a candidate local ingestion framework and methodology reference**, not an admitted data source. It could be evaluated against a small, user-approved offline scope once the user completes or authorizes collection, but it cannot replace F3 rights/PIT/action review or start the F4 confirmation clock by itself.

Status unchanged: F3 `not_accepted`; F4 `not_confirmed`; overall C6 `not_accepted`. No buy/sell or execution functionality is involved.

## First-party references

- Project: https://github.com/rootSunc/CNEquity
- Free-data scope and historical ranges: https://rootsunc.github.io/CNEquity/en/guides/free-a-share-data/
- Dataset and PIT coverage catalog: https://rootsunc.github.io/CNEquity/en/datasets/catalog/
- License/source boundary: https://rootsunc.github.io/CNEquity/en/legal-and-data-sources/
- Source/history limits: https://rootsunc.github.io/CNEquity/en/datasets/sources/
- Look-ahead/PIT notes: https://rootsunc.github.io/CNEquity/en/guides/avoid-look-ahead-bias/