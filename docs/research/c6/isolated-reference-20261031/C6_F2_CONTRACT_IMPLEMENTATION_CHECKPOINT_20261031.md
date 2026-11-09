# C6 F2 contract implementation checkpoint — 2026-10-31

## Disposition

F1 source/artifact readiness review is complete. F2 now has a frozen v1
prospective forecast dataset schema and an unintegrated in-memory validator.
The validator's focused synthetic suite passes 24/24. It now partitions the
explicit pre-screen candidate frame exactly into requested PIT members and
explicit exclusions, retains missing/invalid/immature row states, and reports
denominator conservation. The source-hashed UI/API/target crosswalk received
independent read-only review; the schema/validator contract is frozen as v1.
This does not approve a real dataset or execution. Real point-in-time
data-source completeness, exchange-calendar evidence, and adjustment
provenance have not been established. F3 Qlib execution, F4 forecast-quality
evaluation, and F5 product integration have not started. No real data or
forecast-effect claim is made.

## Work split

- Primary implementation: contract semantics, validator, local tests, plan and
  evidence record.
- Chancellor (`01a17dc0-0346-7541-8fcf-8df100fc2020`): read-only independent
  review of the contract/module and user-facing forecast contract, with one
  checkpoint message per review point. Prior findings:
  1. The implementation uses explicit PIT security-session membership crossed
     with requested horizons and preserves the listed denominator. This cannot
     prove completeness against the authoritative PIT universe source.
  2. Supported adjustment labels are `raw`, `qfq`, and `hfq`; row cutoff and
     label end are bound to the declared calendar. Source correctness is not
     verified by self-declared hashes.
  3. State-specific reasons and selected evidence-reference/hash fields are
     required, but refs are format-checked rather than resolved/authenticated.
     External source reconciliation remains a gate.
  4. Interval bounds are explicitly absent/`uncalibrated`; no explanations are
     emitted or fabricated from ranks.
  5. Earlier results were described as reported local synthetic `unittest`
     validation; the reviewer did not rerun tests and does not certify real
     data, Qlib execution, or forecast effect.
  6. Updated memo SHA-256 is
     `FDC9D668151067137D721546167307B7748333A0D57AF68A19FFDF93DE1CB0A5`.
     It confirms the candidate partition relative to the submitted candidate
     frame and retains external-source/target-semantic blockers. The final
     two-horizon test hash is included; the reviewer did not run tests.

## Local verification

Command, run from the isolated working root:

```powershell
python -m unittest discover -s tests -p 'test_c6_prospective_forecast_contract.py' -v
```

Result: **24 tests run, 24 passed, 0 failed**. This verifies local synthetic
contract behavior only. It does not run Qlib, train a model, inspect the
production SQLite database, validate real source provenance, or establish
forecast effectiveness. The tested cases include duplicate/non-finite JSON,
manifest/hash validity, target adjustment consistency, PIT membership slots,
session cutoffs, future features, candidate/member/exclusion partition and
denominator conservation, complete listed denominator, missing/invalid/
immature state retention, duplicate rows, label maturity/arrival, split purge,
confirmation-label join ordering, and delisting evidence declarations.

## Remaining gates after the F2 schema freeze

1. Obtain an approved, independently reconciled historical PIT-universe
   source/export. Self-consistent membership hashes do not establish source
   completeness. Calendar, adjusted bars/actions, features, labels, availability
   timestamps, and terms also need provenance.
2. Real-source reconciliation remains mandatory before F3/F4 consume data.
   At F3, independently test resource limits, no portfolio/order
   artifacts, and end-to-end confirmation-label isolation before execution.
   Any Qlib run needs its own isolated runner review and one-use approval. Do
   not use the frozen retrospective P6 adapter unchanged.

Initial forecast output keeps interval bounds absent and status `uncalibrated`;
no explanation is emitted. No ranks are represented as model explanations.
Quantitative trading and order execution remain out of scope.

## Hashes at this checkpoint

SHA-256:

- Execution plan: `52FA34364CB3A9AC789E1C60D76941B3F040A42D45A37ED055C049DA258BA451`
- Contract draft/schema v1: `E4CBDB849173038BF10007FA88EA5F0DD0BE0DCF4437442A7BCE1BC12B427600`
- Validator candidate: `706433B005F21A552FC3D9E214A0CD1D281C67219055F6840E871E7C7AF0A17C`
- Focused tests: `ED3816231CB17EDE0CFE989C557EAA1D7708DFC5B3111EF9D9EEC99571ABE5F0`
- F1 readiness audit: `425F588A45B1F6E581969846B5E342749BF70121B203DA29A851B236465DF4E3`
- F1 readiness matrix: `9F2E1D6978F2211B22BB636D5AF45FF35502B3976549812720354D7BD3F00DDF`
- Chancellor independent review:
  `0E5E1262DBBD27E5B91927336D00B7AFF8601FD7705C00AA34B31B6D61E485AA`
- Product-contract crosswalk:
  `D14BF3AA3336D1D2C60EE5FBBEDB95479051E032276695DAA0DA10D523F8DDE7`

The crosswalk was corrected and independently re-reviewed; its frozen SHA-256
is `D14BF3AA3336D1D2C60EE5FBBEDB95479051E032276695DAA0DA10D523F8DDE7`.
The corrected independent-review memo SHA-256 is
`0E5E1262DBBD27E5B91927336D00B7AFF8601FD7705C00AA34B31B6D61E485AA`.
The schema freeze is recorded in
`C6_F2_SCHEMA_FREEZE_RECORD_20261031.md` (SHA-256
`B92A03454CBB480DA5C3376AFC9B4AC1E4FF4B17042C76A515D718E8D6A51BA2`); data
and execution remain unapproved.
The read-only source-intake checklist SHA-256 is
`3FA42E60DA134125ACA82BDC5EBFAD0A96C8374CF27541016FF4701F6CE6E7D2`.
The read-only Linux runner preflight design SHA-256 is
`958AF5678262183B52838FDA7DE4D15CD60205EE4C14B452F915A3B268583FB3`.
These documents define prerequisites only; F3 execution has not begun.

These hashes identify the reviewed local artifacts at this checkpoint; they do
not imply that the manifest, runner, data, or any run has been frozen or
approved.

## Product crosswalk addendum

Static source hashes recorded in
`C6_F2_PRODUCT_CONTRACT_CROSSWALK_20261031.md`:

- `analysis/daily_forecast_service.py`:
  `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`
- `data_store/daily_forecast_repo.py`:
  `B69EBFFCBC0DBF14D008AA4BF3E3CC2397CA05DF080382BB76AD72470E077956`
- `webui/robyn_app.py`:
  `8F4D288F03472AD74D1E4A71C891E0767E6805FE7B5847CF586A9930DADC69F3`
- `webui/templates/stock_analysis_home.html`:
  `88F41B3FB43DD0A7FB5E6A5656C8520520F7644721E0FB721A1E4A6BCDF52318`
- `tests/test_daily_forecast_service.py`:
  `F0EEB3EC266B7478D0A3E7C016D269494EC32099BA5332CB65EC0B72DC9E58A1`
- `tests/test_daily_forecast_api_contract.py`:
  `A2E67BB7F59C2CBC3FF2028C2DCAC937C4BBD2E507058F866348791E0720C6C9`

Crosswalk SHA-256: `007F63CE4531F65E2CC9C70FC4EF1B60A38F12CDDBF3C7A40CDFC3DF655F3E8F`.
Independent review is pending. No code or tests were changed in this addendum;
the prior 24/24 synthetic-test result remains the validator test record, not a
verification of UI/API behavior or real data provenance.
