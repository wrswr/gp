# P3→C6 Forecast Artifact Adapter: Run 12 and Development Merge Gap

## Scope

Run 12 extends the isolated P3-to-C6 adapter with a test that constructs the P3 snapshot through the current `DailyForecastService.predict`, then adds the application evidence reference and recomputes P3 identity/content hashes before invoking the C6 adapter. This guards against relying only on a test fixture that fabricates a valid P3 object.

The fixture still uses synthetic OHLC, calendar, and provenance values. It proves only that the current P3 service output shape can pass through the isolated adapter when supplied internally consistent evidence references. It does not prove provider provenance, live resolver admission, lawful/data-source acceptance, a real forecast archive path, or forecast accuracy. The produced C6 artifact correctly remains `evidence_status=not_confirmed` with `forecast_quality_claim=false`; it does not create F2 label rows or calibrated intervals.

## Run evidence

- Run: `lab_tmp/c6-p3-adapter-primary/run-12`
- Command: `lab_tmp/ui-venv/Scripts/python.exe -m unittest discover -s tests -p test_c6_p3_forecast_adapter.py -v`
- Result: 21 tests passed, 0 failures/errors, exit code 0.
- Log SHA-256: `D746303C67989A344F05337C206489E5D3002D10CFC045D91ABA22CB4EAD7E2C`
- Source manifest SHA-256: `82D81741C8C883E598C30FB35B4BB0318718D7393AE12416B5DF29C1AD56F9FC`
- Verification record: `lab_tmp/c6-p3-adapter-primary/run-12/verification.json`
- Earlier attempts and failures are retained by reference in that record; none were deleted or rewritten.

## Development-tree comparison

The development tree currently has `research/c6_p3_adapter.py`, whose functions assess P3/F2 structural compatibility and leave evidence `not_confirmed`; it does not emit the C6 forecast artifact produced by the isolated adapter. The isolated adapter/test are therefore a candidate complement, not a completed merge.

A direct file copy is not yet justified:

- The C6 validator differs between trees (`research/c6_prospective_forecast_contract.py` SHA-256: development `5298946A2CC2BA6FC4B03552E4DDC5943A249B637E4393A75C37729991B4698E`; isolated `706433B005F21A552FC3D9E214A0CD1D281C67219055F6840E871E7C7AF0A17C`).
- The P3 service differs between trees (development `analysis/daily_forecast_service.py` SHA-256 `26BFF9B5118F7D1113ED1CDF4F213AF18722566CAA405D273DC8B1AB62BC81BF`; isolated `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`).
- Isolated adapter imports `analysis/quant_contracts.py`, which is absent from the development tree.

## Merge gate

To accept this capability in the development product, adapt the adapter to the development P3/F2 schemas and available P1 contract module, wire it into the correct application/service path, preserve the fail-closed/no-label/no-accuracy-claim behavior, and run target tests against the development tree. Then obtain independent review against exact source hashes. This run alone does not satisfy that gate.

No development-tree files were changed in this run. No network, production DB, production service, or real market data were used.