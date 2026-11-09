# C6 F3 Public Data Source Audit — 2026-11-07

## Scope

Read-only public-web review of GitHub candidates for source artifacts that could supplement the exploratory BaoStock R05 bundle. No repository was cloned, no data was downloaded, and no product/runtime data or source was changed. This review distinguishes repository-code licensing from rights to redistribute upstream market data.

## Findings

| Candidate | What it can contribute | Why it does not close F3 |
|---|---|---|
| `unliftedq/index-constitution` — https://github.com/unliftedq/index-constitution | Repository contains historical CSI 300/CSI 500 membership CSVs, inclusion/removal histories and symbol-event CSVs; README says the China index histories were normalized from official China Securities Index announcements. The repo has an MIT `LICENSE`. Potentially useful as an auxiliary PIT membership cross-check for those two indexes. | This is index membership, not a full A-share historical universe, daily price bundle, adjustment factors, or a complete corporate-action/announcement-revision ledger. The MIT file licenses repository software/content as written; it does not itself prove rights for the underlying exchange/index market data. Not sufficient as sole F3 input. |
| `noblechang/a-share-data` — https://github.com/noblechang/a-share-data | README claims 2010–2026 bars, delisted names, factors, calendar and broad universe; claims raw tar and DuckDB release assets. | Repository currently presents one commit, zero stars, no visible `LICENSE` file or actual release assets in the rendered GitHub page; upstreams are BaoStock/Tencent/AKShare. Claims are not independently reproduced, and there is no established publication/knowledge-time or upstream data-use grant. Do not download/admit based on README claims alone. |
| `tiantianlaolao/astock-data-toolkit` — https://github.com/tiantianlaolao/astock-data-toolkit | MIT-licensed collection code covering bars, valuation, dividends, announcements and other data-source connectors. | README explicitly says the repository supplies programs, not data files. Its data comes from multiple upstream providers; a code license is not a market-data grant. It does not establish PIT completeness or provider knowledge-time. Potential collector reference only, not F3 evidence. |

## Decision

No newly reviewed GitHub candidate independently closes the current R05 gaps. Keep the R05 source bundle exploratory and keep `rights_status=not_independently_confirmed`, `pit_status=not_proven`, F3 `not_accepted`, and F4 `not_confirmed`.

`index-constitution` is the only useful supplement found in this pass: it may support a later *restricted CSI 300/500* membership cross-check after its data provenance and individual official notices are verified. It cannot silently redefine the current all-market/R05 denominator.

## Next evidence steps

1. The current R05 one-use Qlib plumbing approval request is unsigned; its payload SHA-256 is `579ff777e627bafd9942b557e00beae26bb9bf921e4df97f043c4ea33dd1f99d`, run ID `c6-r05-f3-588ca1fab4854e57a5c4df25d288be16`, and it expires at `2026-11-07T04:04:49Z`. A successful run would verify offline adapter/runner plumbing only; it would not admit data or confirm forecast effect.
2. Keep the current Lumo input/forecast archive running. The true F4 claim needs contemporaneous immutable forecast/input snapshots and the preregistered 252-session matured cohort; retrospective Qlib rows or public market history cannot recreate those forecasts.
3. Resolve upstream data-use scope, historical PIT membership/publication-time, and complete corporate-action semantics before changing the trusted evidence resolver or product source status.

## Web evidence reviewed

- GitHub `index-constitution` README and history/event listings: https://github.com/unliftedq/index-constitution and https://github.com/unliftedq/index-constitution/tree/main/history
- GitHub `index-constitution` MIT license: https://github.com/unliftedq/index-constitution/blob/main/LICENSE
- GitHub `a-share-data` README/repository listing: https://github.com/noblechang/a-share-data
- GitHub `astock-data-toolkit` README/license listing: https://github.com/tiantianlaolao/astock-data-toolkit

