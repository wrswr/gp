# C6 F2 schema/validator freeze record — 2026-10-31

## Decision and scope

**Frozen:** C6 forecast-only prospective dataset schema v1 and its in-memory
contract validator, at the exact artifact hashes below.

**Not frozen/approved:** any real dataset, provider export, Qlib execution,
trained model, forecast-quality result, or product rollout. The environment is
not authorized to collect data, start a service, connect a provider, run Qlib,
or write to production. This freeze is a reproducible local research-contract
baseline only.

The frozen target is `close-session-return-v1`: for each requested horizon
`h` in the supported subset of `{1,2,3}` exchange sessions, the label is
`C[t+h]/C[t]-1`, using one explicitly declared and evidenced adjustment basis
for both endpoints. Horizon target dates are resolved only from the submitted
calendar reference; absent/incomplete calendar evidence leaves resolution
unconfirmed. No rank or factor score is a probability or explanation. No
trading, portfolio, order, execution, or P&L artifact is permitted in this C6
scope.

The validator preserves the declared candidate-security-session frame,
partitions each candidate into requested point-in-time membership or an
explicit exclusion, crosses each horizon, retains missing/invalid/immature
states, and checks internal denominator conservation. This only establishes
consistency relative to the submitted frame. It cannot prove that the frame,
PIT membership, provider hash, calendar, adjustment, or evidence references are
complete or authoritative.

## Independent review and local verification

The independent reviewer confirmed all six source hashes in the product
crosswalk and the static API/UI, target formula, three-horizon, supplied-
calendar mapping, and mature-label semantics. The reviewer did not run tests.
The owner reports the focused synthetic `unittest` suite at **24 run / 24
passed / 0 failed**; this is not independent test execution and proves no real
data lineage or forecast effectiveness.

## Frozen artifacts (SHA-256)

- Execution plan:
  `52FA34364CB3A9AC789E1C60D76941B3F040A42D45A37ED055C049DA258BA451`
- Dataset contract draft, frozen as schema v1:
  `E4CBDB849173038BF10007FA88EA5F0DD0BE0DCF4437442A7BCE1BC12B427600`
- Contract validator:
  `706433B005F21A552FC3D9E214A0CD1D281C67219055F6840E871E7C7AF0A17C`
- Focused synthetic contract tests:
  `ED3816231CB17EDE0CFE989C557EAA1D7708DFC5B3111EF9D9EEC99571ABE5F0`
- Product-contract crosswalk, independently reviewed:
  `D14BF3AA3336D1D2C60EE5FBBEDB95479051E032276695DAA0DA10D523F8DDE7`
- Independent review memo:
  `0E5E1262DBBD27E5B91927336D00B7AFF8601FD7705C00AA34B31B6D61E485AA`

The validator and test files were not edited as part of this freeze; the plan
and contract documents were updated only to record status, scope, review, and
hashes. A change to the frozen target, denominator, missing-state semantics,
validator behavior, or listed artifact requires a new version and review.

## Gates before real-data use or execution

Before F3/F4 consume real data, separately supply and reconcile authoritative
historical PIT universe membership, the exchange calendar/open-session dates,
adjusted prices and corporate-action methodology, registered-feature
availability/receipt timestamps, mature label closes and label-arrival evidence,
and data-use terms. Self-declared hashes do not authenticate those sources.

F3 additionally requires its own frozen Qlib runner/image/data manifest,
resource and timeout limits, explicit proof that confirmation labels cannot
enter fit/tune, a no-network/non-root/read-only-source isolated container, a
one-use execution approval, and an independent preflight. F4 requires a frozen
baseline and untouched chronological confirmation interval, mature labels,
predeclared forecast metrics, and independent review. F5 UI/API integration is
separate. Each gate stays closed until its evidence is supplied and approved.

## Next action

Use `C6_F3_INPUT_INTAKE_CHECKLIST_20261031.md` to obtain the immutable,
licensed evidence bundle, then implement and independently review a concrete
F3 runner against that manifest. The read-only preflight design is
`C6_F3_LINUX_RUNNER_PREFLIGHT_DESIGN_20261031.md`. Do not start execution or
real-data ingestion until the required source artifacts and one-use approval
are present.
