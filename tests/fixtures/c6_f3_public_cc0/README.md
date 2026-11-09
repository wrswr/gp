# F3 public price sample fixture

This small fixture is included only for parser and file-integrity tests. The source page labels the upstream Kaggle snapshot CC0 1.0; see the pinned source details in `intake_manifest.json`.

- 4,820,733 bytes; SHA-256 `9c2c6d7ebe39b6971a761880e1b5efe5dca1e887d51d9f5afdd059d4c2ac9971`
- 43,277 rows; 172 symbols; 252 dates from 2023-12-21 through 2024-12-20
- Fields: Date, Symbol, Adj Close, Close, High, Low, Open, Volume
- Location: `data/prices.csv`; input is immutable in tests and is never used by runtime code.

The source is a saved price sample, not a complete historical constituent universe. It does not include authoritative point-in-time membership, complete action events with knowledge timestamps, feature availability/receipt timestamps, or a complete exchange calendar. Those gaps are not fabricated or filled by this fixture; F3's 150-row generated Qlib fixture remains a separate, explicitly synthetic runner test. Nothing here supports forecast accuracy or a production data claim.
