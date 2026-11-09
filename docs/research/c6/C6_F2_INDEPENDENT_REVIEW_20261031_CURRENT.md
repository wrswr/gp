# C6 F2 independent current-hash review — 2026-10-31

## Disposition

**NEEDS CHANGE** before claiming compatibility with the existing interval-calibration interface. The F2 validator's local schema/target semantics are internally coherent, but an F2 return target cannot be wired directly to the existing close-price interval residual contract. This is a static independent review, not a test or forecast-effect result.

## Reviewed artifact hashes

| Artifact | SHA-256 |
|---|---|
| Development `research/c6_prospective_forecast_contract.py` | `706433B005F21A552FC3D9E214A0CD1D281C67219055F6840E871E7C7AF0A17C` |
| F2 schema freeze record | `B92A03454CBB480DA5C3376AFC9B4AC1E4FF4B17042C76A515D718E8D6A51BA2` |
| F2 prospective dataset contract | `E4CBDB849173038BF10007FA88EA5F0DD0BE0DCF4437442A7BCE1BC12B427600` |
| Development `analysis/daily_forecast_service.py` | `90A071C0A61694F766D38E613AF69EBBF92B285F60C7581716ACF6C8187C0B12` |
| Isolated `research/interval_calibrator.py` reviewed for interface comparison | `C87B2013CFF2E1C50ED2C0E4CA18950F0813D57391CC208925708478236AB3E8` |

The development tree does not contain `research/interval_calibrator.py` at the reviewed path. Its isolated implementation requires `interval_target == "close"` and computes absolute close-price residuals; it has no target-version, adjustment-basis, or adjustment-definition-hash binding.

## Findings

- F2 v1 declares `close-session-return-v1`, `C[t+h]/C[t]-1`, a non-empty subset of horizons 1/2/3 exchange sessions, and permits `raw`, `qfq`, or `hfq` with a syntactically validated adjustment-definition SHA. Rows must match the manifest's basis/hash.
- These declarations bind submitted rows to a declared basis, but do not prove that the hash names a reviewed canonical transformation or that the source is authoritative. F2 correctly states it validates submitted internal consistency, not external provenance.
- P3 uses `daily-close-target-v1`, emits B0/B1 point prices/returns, carries an adjustment label without requiring F2's adjustment-definition hash, accepts caller-provided target dates with optional calendar confirmation, and keeps intervals `null`/uncalibrated. Similar equations and horizon numbers do not make the target versions equivalent.
- The existing isolated calibrator's residual is in close-price units; F2's natural target residual is a fractional return. Directly passing a return residual to a close-price calibrator is dimensionally incompatible. Mature and source-verified residual evidence is also not available, so calibration/effectiveness claims must remain disabled and `not_confirmed`.

## Required design choice before any adapter/calibration claim

Choose one explicitly, then version and independently review the implementation:

A. **Price bridge:** for a frozen adjustment basis, set `price_center = C_t * (1 + predicted_return)` and compare it with the target close on the same basis. Bind the request, residual, target definition, adjustment basis/hash, anchor, label/source hash, horizon, and centerline version; reject any mismatch.

B. **Return calibration:** version the calibration schema to accept `interval_target=return` and an explicit fractional unit. Keep center and residual in the same return unit and bind the target definition, adjustment basis/hash, source/label lineage, horizon, and calibration version.

Neither design choice is implied by the current F2 freeze. Until a choice and implementation are independently reviewed, do not connect F2 outputs to calibrated P3 intervals. P3's legacy uncalibrated interval must not be relabeled calibrated or assigned coverage.

## Minimum verification after implementation

1. Positive cases for declared `raw`, `qfq`, and `hfq`; reject unknown basis, wrong transformation hash, and mixed-basis rows.
2. Reject mismatched target version, horizon, centerline, adjustment basis/hash, anchor, or source/label hash.
3. If using A, verify `anchor=10`, `predicted_return=0.1`, `actual_close=11.5` yields `price_center=11` and absolute price residual `0.5`, all in the declared basis. If using B, accept fraction-return residuals and reject close-price records.
4. Preserve immature/missing/invalid labels in the denominator and suppress calibrated output when mature verified residual count is insufficient.
5. Ensure `legacy_uncalibrated_1sigma` cannot be reported as a calibrated current baseline or coverage claim.

## Verification boundary

This review used static file and contract review only. No test, import, API call, database read, service, Qlib execution, provider request, or network collection was performed. No source was modified. The review does not establish the provenance or completeness of real data, model quality, or C6 acceptance.

