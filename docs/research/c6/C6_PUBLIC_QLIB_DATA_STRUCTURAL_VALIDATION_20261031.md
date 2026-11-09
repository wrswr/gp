# Public Qlib data package structural validation — 2026-10-31

## Result

The downloaded and extracted `chenditc/investment_data` release `2026-10-31` passed a read-only structural inspection. The corrected check passed **7/7** assertions. This is an input-format and filesystem-integrity check only; it is **not** a Qlib run, F3 acceptance, F4 evaluation, or forecast-quality result.

### Artifact identity

- Archive size: `570112941` bytes.
- Archive SHA-256: `76e73c49667d47c23c21693e881c2274fb085d4103a183ab07d488de8c34faa3`.
- Manifest SHA-256: `e5645854e36e086cf8d6d4e0fa879ee6c2dcb45b6639b937da4fdf6ba89d908f`.
- Qlib provider root in the isolated intake: `.../public_data_intake/investment_data_2026-10-31/qlib_bin/qlib_bin/`.
- Extracted file comparison against the verified archive: 61,738/61,738 content hashes matched; no missing/extra files, size mismatches, unsafe paths, or symlinks.

### Structural test denominator

The corrected standard-library validation passed 7/7:

1. Observed calendar contains valid ISO dates in strictly increasing, unique order (6,499 dates, 2000-01-04 through 2026-10-30).
2. Future calendar extends the observed calendar in strictly increasing order (6,543 entries through 2026-12-31; future entries are calendar scaffolding, not observed market data).
3. `instruments/all.txt` has 6,173 unique codes with parseable, non-reversed start/end intervals.
4. Feature inventory contains exactly the ten expected fields (`adjclose`, `amount`, `change`, `close`, `factor`, `high`, `low`, `open`, `volume`, `vwap`), 6,173 files per field.
5. Every instrument has one complete ten-field file set after case-normalizing directory codes.
6. Every binary feature file has a positive, 4-byte-aligned length.
7. No symlinks were found.

The first structural attempt is retained as 6/7. Its only failure was a checker case-sensitivity mismatch between uppercase instrument codes and lowercase feature directories; the validator was corrected to case-normalize before joining. The second attempt then passed 7/7. Raw JSON evidence is preserved under `docs/research/c6/evidence/`.

## Acceptance boundary

No Qlib import, model training, Docker/container run, service, database, provider call, accuracy metric, or test against forecast outputs was performed. The F3 Linux runner design remains unapproved and its runner is not implemented. The dataset repository documents mixed upstream sources, but this release does not independently establish downstream use rights, PIT membership completeness, feature `available_at`/`received_at`, adjustment/corporate-action lineage, or mature-label completeness. Therefore:

- The package remains isolated and is **not merged into the application's runtime/data directory**.
- It may be considered only as a candidate for a future isolated format/pipeline smoke after the applicable approval gates are satisfied.
- It is not accepted as F3/F4 real-data evidence and must not support an accuracy or forecast-effect claim.

See the detailed isolated intake note at `E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working\lab_tmp\portfolio_c6_20261031\public_data_intake\investment_data_2026-10-31\C6_PUBLIC_QLIB_ARCHIVE_TRIAGE_20261031.md`.

## Additional calendar/feature span check — 2026-10-31

A read-only standard-library pass checked the binary offset and value count for every feature file against the instrument interval and Qlib calendar. Denominator: 6,173 instruments × 10 fields = 61,730 files. Result: **61,730/61,730 aligned; 0 failures**. This is still a structural consistency check only; it does not prove source completeness, PIT membership correctness, licenses, adjustment/corporate-action lineage, or label maturity. Raw JSON is preserved at `docs/research/c6/evidence/C6_PUBLIC_QLIB_DATA_CALENDAR_ALIGNMENT_20261031.json`.
