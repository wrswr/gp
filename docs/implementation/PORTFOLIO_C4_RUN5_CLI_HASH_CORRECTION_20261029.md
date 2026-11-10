# C4 run 5 CLI evidence hash correction

The supervisor personally revised isolated `scripts/research_portfolio.py` after run r5. Before SHA256 `0D811F3182161E7EC563573A766EEE7555127DAFFA85A73670C0A69338EE0551`; after SHA256 `1880C408EDD634E735F83B8701F222B07F94E3597A3B5E2C5C25718273D20364`.

Static root cause for slot 31: alignment can correctly classify invalid sealed forecast rows as `data_incomplete` with `forecast_schema_or_canonical_content_hash_invalid`, but the CLI previously persisted such a result rather than rejecting the bad hash before constructing the repository. The new branch rejects only invalid schema/content-hash forecast evidence before any repository creation, retaining data-incomplete behavior for missing evidence. Slot 31 already asserts wrong hash yields structured error and no directory; this change has not been executed or independently validated.

Run r5 and consumed approval remain preserved. The test guard explicitly refused integer descriptor open audit events; no rerun, entry-point change, guard weakening or bypass is authorized. C4 remains unaccepted, the actual full denominator remains 23 passed / 9 failed in run r5, and current source changes are untested. Real effect remains not_confirmed.
