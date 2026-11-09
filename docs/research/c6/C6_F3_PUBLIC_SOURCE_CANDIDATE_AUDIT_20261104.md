# C6 F3 public-data candidate audit — 2026-11-04

## Decision

No newly reviewed public source clears the F3/F4 data-admission gate. The strongest candidate is GSAS FinTech Lab's China Stock Market Open Benchmark dataset, but its data directory is currently inaccessible from this environment and the page does not provide a machine-readable data license or source-rights instrument. Keep it as `candidate_pending_access_and_terms`; do not ingest it into a trusted resolver.

## Candidates reviewed

| Candidate | Useful coverage | Evidence/limitation | Decision |
|---|---|---|---|
| GSAS FinTech Lab, DailyBar / Dividend / Trading Halt | Claims daily bars for all instruments traded on Chinese exchanges (1991-02 through 2020-03), plus A-share dividend and halt history | The page invites researchers to download/use and asks acknowledgement. It does not state a license, data provider chain, point-in-time publication/knowledge timestamps, or completeness guarantees. The linked `DailyBar/` directory returned HTTP 403 to a normal HEAD request on 2026-11-04; no access-control workaround was attempted. | Best follow-up candidate, not admitted; obtain a working authorized download link and written terms. |
| Zenodo `10.5281/zenodo.22234132` | 5,385 A-shares, daily close and previous close, 2005-01-04 through 2026-08-14 | The record's License field is blank; the A-share file is close/pre-close only, not OHLCV or a PIT security-state ledger. | Exclude from F3/F4 accepted inputs. |
| Hugging Face `zcxi/suju` | Dataset card declares CC-BY-4.0; 8.3M daily rows, 2021-08 through 2026-02 | Card says the merged symbols were derived from raw CSV filenames. It does not provide source-level rights evidence, provider publication/knowledge times, or complete halt/delist/corporate-action status. A card-level license is not sufficient to resolve underlying-data rights. | Exploratory format/testing only; not admitted. |
| GitHub `rootSunc/CNEquity` | Local Parquet collection and tools for bars, trading status, corporate actions and delisting events | The repository distinguishes its Apache-2.0 code license from upstream dataset terms. Its own source guidance says dataset coverage and rights remain source-specific. | Potential engineering source, not a data-license substitute. |
| BaoStock | The installed SDK successfully logged in and queried without a token; the collector already obtained exploratory snapshots | Official access rules specify request-rate/concurrency restrictions but no affirmative data reuse/redistribution license was found in reviewed materials. Anonymous access does not establish rights, historical PIT completeness or vendor publication time. | Continue `not_accepted` until use terms and evidence are supplied. |

## Next evidence needed

For GSAS, obtain an accessible authorized file link and written clarification of internal research/storage/derived-label use, source provenance, historical membership semantics, date/time availability, and revisions. For any source, keep attribution and the original manifest/hash. The 2020 end date also means it cannot start a current 252-session confirmation period; synchronized Lumo predictions must be archived prospectively from an admitted source.

## Source references

- GSAS dataset description and researcher-use statement: <https://www.gsas.edu.hk/china-stock-market-open-benchmark-datasets/>
- GSAS FinTech Lab overview: <https://www.gsas.edu.hk/fintech-lab/>
- Zenodo record: <https://zenodo.org/records/22234132>
- Hugging Face dataset card: <https://huggingface.co/datasets/zcxi/suju>
- CNEquity repository: <https://github.com/rootSunc/CNEquity>
- BaoStock access rules: <https://www.baostock.com/blacklist>

F3 remains `not_accepted`; F4 true prospective forecast effect remains `not_confirmed`. No claims are made about the unverified dataset results.
