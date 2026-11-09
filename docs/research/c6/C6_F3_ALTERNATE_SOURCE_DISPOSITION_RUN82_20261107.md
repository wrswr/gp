# C6 F3 alternate public-source disposition — run 82

Date: 2026-11-07

## Decision

Neither candidate reviewed in this pass is admitted as the trusted F3 source. No dataset was downloaded or merged. The existing BaoStock R05 package and its evidence were not changed.

## Zenodo record 22234132

Primary record: <https://zenodo.org/records/22234132> (DOI 10.5281/zenodo.22234132).

The record describes A-share daily close and previous-close data for 5,385 securities from 2005-01-04 through 2026-08-14, alongside a separate futures minute-bar file. It lists a data dictionary, manifest, and checksums. The record's displayed Rights section has a License heading but no license value. The A-share file is listed as 158.6 MB; the complete two-file package is listed as 298.3 MB. The description contains no point-in-time constituent methodology, provider publication/knowledge-time fields, or full corporate-action ledger.

Disposition: potentially useful only for a separately qualified close-price cross-check after its rights metadata and provenance are resolved. It cannot satisfy current F3 admission or F4 labels by itself: its published schema is close/previous-close only, the displayed license is blank, and it does not establish PIT membership or action lineage.

## GitHub `noblechang/a-share-data`

Primary repository: <https://github.com/noblechang/a-share-data>.

The README claims a 2010-01-04 to 2026-09-24 FREE_DATA_v0 snapshot, 5,559 securities including delisted names, 14.5 million daily bars, adjustment factors, trading calendars, monthly industry snapshots, and daily ST/suspension/limit fields. It attributes inputs to BaoStock, Tencent (ETF), AKShare audits, and exchange rules, and states research/learning use. The repository's displayed file tree contains README/restore/source-decision/checksum material but no dataset artifacts or `LICENSE`; the README points users to Releases, but the inspected repository page showed no release artifact entry. The README claims alone do not supply a verifiable downloadable snapshot, complete underlying data rights, or independently proven historical point-in-time and knowledge-time lineage.

Disposition: do not treat this repository as an acquired dataset or trusted source. Re-evaluate only if an immutable release with checksums, a clear data-use grant, complete source lineage, and reproducible PIT/action methodology becomes available.

## F3/F4 impact

- F3 remains `not_accepted`; no source-rights or provenance gate was satisfied by these pages.
- F4 remains `not_confirmed`; neither source contains contemporaneous immutable Lumo forecast snapshots or a matured prospective confirmation cohort.
- Existing selected-scope counts and all historical audit results remain unchanged. No test, collector, provider request, forecast, or production access was run.

## Review limits

This is a bounded review of the two public records as displayed on 2026-11-07, not a legal opinion and not proof that other terms or releases do not exist. In particular, a blank license field or absent release entry on the inspected page is recorded as unavailable evidence, not as proof of prohibition or permanent absence.
