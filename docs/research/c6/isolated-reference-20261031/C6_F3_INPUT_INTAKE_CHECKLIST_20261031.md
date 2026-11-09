# C6 F3/F4 real-data evidence intake checklist — 2026-10-31

## Status

Prepared for data-owner handoff. No real dataset has been received, inspected,
or approved. Do not copy credentials or production database contents into the
isolated research root. Every supplied artifact must be read-only, licensed for
research use, and accompanied by a source/version and hash.

## Required artifact bundle

Supply one immutable bundle with a manifest and these components:

1. **Historical point-in-time universe** — one row per security/session, with
   membership effective time, source version, security code, exchange, and
   explicit delisting/status coverage. Include the full candidate request frame
   and an explicit exclusion ledger; do not substitute today's constituents.
2. **Exchange calendar and security status** — versioned session list with
   timezone, exchange, open-session dates, coverage interval, completeness
   declaration, and source evidence for suspension/status/delisting where used.
3. **Daily price bars and corporate actions** — complete daily OHLCV (at minimum
   close for labels), raw source rows or a reproducible transformation, declared
   `raw`/`qfq`/`hfq` basis, adjustment-method/version hash, action factors/events,
   currency, units, session, exchange, and provider completion/observed time.
4. **Registered feature panel** — exact existing Lumo feature IDs/schema and
   one value/status row for each requested security-session. Include source
   object/hash and `available_at` plus `received_at`; any unavailable field must
   remain an explicit missing/invalid state.
5. **Forward labels** — target session/date, actual close on the same adjustment
   basis, computed close-to-close return, label-end time, source version/hash,
   observation/receipt time, and proof the source is complete through the target
   date. No label may appear as a model feature before maturity.
6. **Chronological split proposal** — ordered train, validation, untouched
   confirmation intervals; decision cutoff and freeze timestamps; purge at least
   the maximum scored horizon (three sessions) or more where label-end overlap
   requires. Record that confirmation metrics were not viewed during tuning.
7. **License/terms** — evidence that storage and research evaluation are allowed,
   retention limitations, attribution requirements, and any prohibited use.

## Manifest and integrity requirements

- Include schema version `lumo-c6-prospective-forecast-v1`, target version
  `close-session-return-v1`, horizons, exchange/timezone, units/currency,
  `price_adjustment`, adjustment-definition hash, feature IDs/schema hash,
  each artifact path and SHA-256, source/version, coverage start/end, and
  completeness statement.
- Include counts for the full candidate frame, PIT members, exclusions, each
  requested horizon, missing, invalid, suspended/delisted, purged, immature, and
  late labels. Counts must reconcile; explain every excluded slot.
- The hash proves byte identity only. An independent reviewer must reconcile
  the export against its authoritative source and check license, cutoffs,
  adjustment, coverage, and denominator completeness.
- Keep the confirmation interval sealed from model selection; provide its
  artifact separately or encrypted/sealed until the predeclared evaluator is
  frozen.

## Safe handoff procedure

First send the manifest and aggregate counts. After read-only scope approval,
place the local bundle under an isolated, non-production research input path
and provide exact path plus hashes. Do not send API keys, private keys, account
tokens, user data, or database backups. If no source has complete PIT history,
calendar and adjusted bars, report the missing columns and counts; do not fill
them with synthetic or current-universe data and call it real.

## Owner action needed

Identify the licensed historical data export/provider and provide (a) its
artifact bundle, or (b) a redacted schema/sample plus source/version and a
written confirmation that the full research export can be produced. A schema
sample alone is not sufficient to pass F3/F4.
