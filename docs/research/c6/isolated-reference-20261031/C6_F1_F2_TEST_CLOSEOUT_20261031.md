# C6 F1/F2 focused test closeout — 2026-10-31

Status: F1/F2 focused synthetic contract tests pass on the current development source hashes. This is not full-project, Qlib, real-data, model-quality, or forecast-effect acceptance.

## Environment and scope

- Target source root: E:\lumo-trade
- Existing interpreter: E:\lumo-trade\.venv-intraday\Scripts\python.exe (no dependency installation)
- PYTHONDONTWRITEBYTECODE=1; pytest cache plugin disabled.
- F1 run label: f1-closeout-20261031-01
- F1 isolated basetemp: E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working\lab_tmp\c6_development_test_runs\f1-closeout-20261031-01
- Working directory: E:\lumo-trade
- F1 command: E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest -p no:cacheprovider --basetemp=E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working\lab_tmp\c6_development_test_runs\f1-closeout-20261031-01 E:\lumo-trade\tests\test_c6_trend_factor_candidate.py -q
- F1 raw result: 5 passed, 0 failed, 0 skipped; exit 0.
- F2 command: E:\lumo-trade\.venv-intraday\Scripts\python.exe -m unittest discover -s E:\lumo-trade\tests -p test_c6_prospective_forecast_contract.py -v
- F2 raw result: Ran 24 tests in 0.025s; OK; exit 0.
- The complete test-case denominators are 5 F1 cases and 24 F2 cases. Raw runner output is retained in the Codex execution record for this closeout. No real provider, Qlib runner, production database, or service was used.

## Current source hashes

| File | SHA-256 |
|---|---|
| research/c6_trend_factor_candidate.py | d6f84657cb3d20291f9601f3d3a378aa10ad2a1469b9a918c6b19bc461ff385e |
| scripts/research_portfolio_c6.py | 9ec21d7ec5a1cbb9244d68e62316a2029a35b8217917ddd0654a3e0de333d754 |
| tests/test_c6_trend_factor_candidate.py | 2bfeb69b0f11f8027f5407900bc5c8bf2a831b1aa6b55f449d24a4b76f25135b |
| research/c6_prospective_forecast_contract.py | 706433b005f21a552fc3d9e214a0cd1d281c67219055f6840e871e7c7af0a17c |
| tests/test_c6_prospective_forecast_contract.py | ed3816231cb17ede0cfe989c557eaa1d7708dfc5b3111ef9d9eec99571abe5f0 |
| F3 matrix draft (not executed) | a4fabb768563df27fa34f39036c5c4798c45bc4058eeb7837a7bf12e54ad9181 |

## F2 unittest case denominator

All 24 cases reported OK:

1. test_candidate_frame_hash_is_verified
2. test_candidate_frame_rejects_duplicate_slots
3. test_candidate_frame_rejects_member_and_exclusion_overlap
4. test_candidate_frame_requires_every_slot_to_be_member_or_explicit_exclusion
5. test_confirmation_labels_are_joined_only_after_model_and_predictions_are_frozen
6. test_delisted_state_requires_event_evidence_and_withholds_target
7. test_eligible_row_cannot_cross_the_next_split_boundary
8. test_eligible_train_label_must_be_received_by_fit_cutoff
9. test_immature_labels_remain_counted_without_target_values
10. test_json_loader_rejects_duplicate_keys_and_nonfinite_numbers
11. test_label_end_must_match_requested_horizon_on_calendar
12. test_labels_arriving_after_fit_cutoff_are_retained_but_not_eligible
13. test_manifest_accepts_frozen_prospective_contract
14. test_manifest_rejects_retrospective_origin_and_too_small_purge
15. test_manifest_rejects_unrecognized_price_adjustment_basis
16. test_manifest_supports_point_in_time_membership_not_a_current_universe_cross_product
17. test_missing_and_invalid_states_remain_in_requested_denominator
18. test_row_cutoff_must_equal_the_calendar_cutoff_for_its_session
19. test_rows_preserve_full_security_session_horizon_denominator
20. test_rows_reject_adjustment_basis_mismatch
21. test_rows_reject_future_features
22. test_rows_reject_membership_not_known_at_prediction_cutoff
23. test_rows_reject_missing_denominator_slot_and_duplicates
24. test_rows_reject_unknown_registered_factor_ids

## Historical failure retention

The earlier F1 setup attempt remains in history: 3 passed, 2 setup errors because the isolated basetemp parent did not exist. This closeout used a distinct fresh run directory and does not erase or relabel that failure.

## Acceptance boundary and remaining work

- F1 proves only deterministic local candidate/CLI behavior on synthetic inputs; its rank is not an individual-stock forecast or probability.
- F2 proves only internal consistency of a submitted prospective data contract; it does not prove PIT-universe completeness, source authenticity, real labels, or forecast effectiveness.
- F3 matrix remains DRAFT / NOT FROZEN / NOT EXECUTED, design denominator 49, execution 0/49. It is a design artifact, not a test run or authorization.
- F3 Qlib/Docker execution remains blocked pending the real licensed data bundle, runner implementation and independent review, frozen manifest/anchor, and exact single-use approval.
- F4 forecast accuracy/effectiveness remains not_confirmed; no representative 100-stock evaluation can be computed from the 22-code historical prediction cohort.
- F5 product API/UI integration remains unimplemented pending product semantic decisions and a valid forecast artifact.

No package was installed. No network/data collection, live service, production database, trading/portfolio action, or Qlib execution occurred.
