# C6 project migration status — 2026-10-31

## Scope

This migration adds the isolated, research-only C6 F1 candidate increment and
the frozen F2 prospective forecast dataset contract validator to the Lumo
Trade source tree. It does not integrate the candidate with product API/UI,
portfolio construction, orders, or the existing forecast service. It does not
add real-data ingestion or a Qlib runner.

## Added code

- `research/c6_trend_factor_candidate.py` builds a deterministic
  cross-sectional research ranking while preserving the requested universe
  denominator. Its direct factor-registry dependency, `analysis/factors/registry.py`, is present in the target tree and its SHA-256 matches the isolated source. Because the target has no Git metadata or pre-merge snapshot, whether this path was newly added cannot be independently attributed; no content difference is present.
- `scripts/research_portfolio_c6.py` is the local, offline candidate CLI used
  by the focused F1 test. It reads caller-supplied files under
  `lab_tmp/portfolio_c6_20261031/inputs/` and writes a new research receipt
  under that C6 run directory. It does not fetch data, access a database,
  create allocations, place orders, or start Qlib.
- `research/c6_prospective_forecast_contract.py` validates the F2 prospective
  dataset contract in memory; it does not read the application data store or
  invoke a model.
- The matching focused tests were copied into `tests/`. They were not executed
  in this target project during this migration.

## Acceptance evidence and limits

The source F1 closeout records a 5/5 synthetic test run. The source F2
checkpoint records a 24/24 synthetic `unittest` run. Those are historical
isolated-worktree reports, not target-project verification or evidence of
forecast quality. The source scope, contract, and F2 freeze record are archived
under `docs/research/c6/isolated_acceptance/`.

The archived F2 freeze record refers to a product crosswalk whose source hashes
were measured in the isolated worktree. They differ from the current target
project. That crosswalk was not copied and must not be treated as a current
review of this project's API/UI semantics. Product integration remains a
separate F5 task.

No real point-in-time universe, calendar, adjusted-price provenance, feature
availability, or mature-label source was reconciled here. F3 runner execution,
F4 forecast-quality evaluation, F5 product integration, and any strategy
effectiveness claim remain unapproved and unimplemented.




## Target-project focused regression addendum — 2026-10-31

After the migration, the two copied focused suites were run against this target
source tree using the existing `.venv-intraday` Python 3.11 interpreter. No
package was installed; `PYTHONDONTWRITEBYTECODE=1` and pytest cache was disabled.

- F1 candidate/CLI: first pytest attempt failed during setup: 3 passed, 2
  errors, both because the selected isolated `--basetemp` parent directory did
  not exist. The failed setup is recorded here; pytest could not create the requested basetemp because its parent did not exist, so no run directory was created and the two affected tests were not reached. After creating only the
  isolated parent directory, a new attempt at
  `lab_tmp/c6_development_test_runs/f1-20261031-02` passed **5 passed, 0
  failed, 0 skipped**.
- F2 in-memory contract validator: `python -m unittest discover -s
  E:\lumo-trade\tests -p test_c6_prospective_forecast_contract.py -v` passed
  **24 tests, 0 failures**.

These are target-project focused synthetic contract tests. They verify the
copied code and test behavior only; they do not run a real-data pipeline, Qlib,
model training, service/API, or the full project regression suite. They do not
establish forecast accuracy. Target source SHA values after testing remain:
F1 candidate `D6F84657CB3D20291F9601F3D3A378AA10AD2A1469B9A918C6B19BC461FF385E`,
F1 CLI `9EC21D7EC5A1CBB9244D68E62316A2029A35B8217917DDD0654A3E0DE333D754`,
F1 tests `2BFEB69B0F11F8027F5407900BC5C8BF2A831B1AA6B55F449D24A4B76F25135B`,
F2 validator `706433B005F21A552FC3D9E214A0CD1D281C67219055F6840E871E7C7AF0A17C`,
and F2 tests `ED3816231CB17EDE0CFE989C557EAA1D7708DFC5B3111EF9D9EEC99571ABE5F0`.

The focused F1/F2 source migration is now target-project verified. F3 real-data
runner, F4 effectiveness evaluation, F5 product integration, and the requested
100-stock weekly evaluation remain open or blocked on their separately listed
evidence prerequisites.

## F3/F4 exploratory Qlib execution addendum — 2026-11-02

This dated addendum supersedes the earlier “not run/not implemented” statement
for the isolated F3 data-verification and F4 exploratory runner only. It does
not claim formal F4 forecast-effect acceptance or close F5.

- Public Qlib dataset intake was verified: 71,487 files and 2,957,288,869
  uncompressed bytes; manifest SHA-256
  `ec3c450ce17555a89cb657d3b80c5af12e196a75430864917b2cc63ae6965eba`, tree
  SHA-256 `f3f7efee0d37216788237516749afa32bcbc7097d1fdc8e06778ff137f241b6c`.
- The isolated network-none, read-only-root, non-root Docker run completed with
  exit code 0 for frozen denominator 186,900 date/security rows and horizons
  1/2/3. It emitted 560,700 per-row evidence records plus the header. Each
  horizon had 185,972 comparable scored rows; 928 missing/immature/unscorable
  rows remain preserved.
- The Qlib Alpha158/LightGBM experiment yielded daily Rank IC 0.0533, 0.0409,
  0.0334 for horizons 1/2/3, respectively. Directional hit rate was 51.45%,
  50.90%, 50.78%. P3 retrospective replay Rank IC was negative at all three
  horizons. These exploratory measurements are not contemporaneous Lumo
  forecast accuracy; source-data PIT/adjustment/corporate-action lineage is not
  certified, and the P3 scores are historical replay outputs.
- F4 focused Docker unittest suite passed 15/15 after a real-run defect was
  found and fixed: `OneLabelDataset` now forwards `segments` to Qlib's
  `LGBModel.fit()`. Public-data manifest parsing and output evidence hashing
  were also changed to avoid loading full file bytes at once. The full record,
  including prior failed attempts and all hashes, is
  `C6_F4_EXTENDED_QLIB_RUN_CLOSEOUT_20261102.md`.
- Current migrated/updated source hashes: evaluator
  `4DF6FCFFC9BF1C76757FA36791E43DEEB2E58A4BB249F970FE99D2D2A871E95A`, public
  data verifier
  `5B612D6FB2BF81D04D88A4B4DBE4F599CC8E0D833E283E3503E072544537F959`.

F4 execution for this frozen exploratory Qlib run is complete. Independent
review of data semantics, score interpretation, and missing-row denominator
is still required before any formal predictive-effect acceptance. No F5 API/UI
integration, service launch, or trading/portfolio feature was part of this
run. The random 100-stock evaluation of contemporaneously archived Lumo
forecasts remains unavailable because the required PIT sampling frame and
matching archived forecasts/labels are not established.



## F3 development integration addendum — 2026-11-02

This addendum supersedes earlier migration-status statements that the F3 synthetic Docker runner was absent from the development tree. The runner, entrypoint, deterministic 150-row synthetic fixture, Dockerfile, hashed dependency lock, and its test suite are in `E:\lumo-trade`. Their current hashes and accepted Qlib run are documented in `C6_F3_DEV_RUNNER_AND_PUBLIC_SAMPLE_CLOSEOUT_20261102.md`.

A separate 4.82 MB publisher-labeled CC0 daily-price snapshot is included only as a test fixture under `tests/fixtures/c6_f3_public_cc0/`; its manifest verifier and CSV shape tests pass. This snapshot is not PIT membership or complete corporate-action evidence. The isolated Qlib dataset with unclear downstream rights remains outside the development/runtime tree. Current no-network Linux Docker focused verification: 22 tests, 0 failures/errors, 1 Windows-only skip (21 applicable pass). F3 is accepted only for the synthetic runner boundary and public-sample integrity/parser smoke, not full real-data intake or forecast effect. F4 effect remains not_confirmed; F5 remains open.

## F4 independent review and F5 read-only research-summary increment — 2026-11-02

F4's target-aligned Qlib replay was independently checked against the frozen raw artifact and denominator. The research execution and summary are accepted for exploratory use only; formal predictive-effect acceptance remains `not_confirmed` because forecast-origin, PIT universe, adjustment/corporate-action lineage, licensing and confirmation-period evidence do not meet the acceptance gate. See `C6_F4_INDEPENDENT_REVIEW_20261102.md`.

F5 now has a separate read-only historical research-summary page and hash-checked aggregate-summary API. Its focused API/template tests passed 4/4 in isolated Linux Docker; the earlier Windows environment attempt had 2 passed and 2 setup errors because Robyn was absent and is retained separately. Browser visual/interaction acceptance is still pending. It exposes no raw dataset or row-level predictions and does not call the P3 forecast, provider, Qlib, label-write, account or order paths. See `C6_F5_RESEARCH_SUMMARY_INTEGRATION_20261102.md`. Do not treat this as a live forecast feature or an F4 effectiveness pass.

## F5 browser closeout — 2026-11-02

This update supersedes the earlier open/pending F5 browser statements above. The C6 read-only research summary is now integrated and accepted within its display/interaction scope: desktop and 390px Chrome render, homepage navigation, API denominators, hash-tamper 503/fail-closed state, independent narrow-screen table scrolling, and absence of mutation requests were verified. The focused Docker test is 5/5 after a localized copy and responsive overflow fix. Evidence, screenshots, raw pass/fail logs, and current source hashes are recorded in `C6_F5_RESEARCH_SUMMARY_INTEGRATION_20261102.md` and the isolated `lab_tmp/portfolio_c6_20261031/f5_route_smoke_20261102/browser_qa_20261102/` directory.

This F5 closeout does not change F4’s forecast-quality status: it remains `not_confirmed` pending the external evidence and preregistered 252-session confirmation gate in `C6_F4_TRUE_EFFECT_UPGRADE_GATE_20261102.md`. A first browser-server attempt unexpectedly invoked the original Robyn startup refresh and issued HTTPS GETs to Sina and Jin10; the container was stopped/removed, no trade actions occurred, and incomplete logging is disclosed in the F5 closeout and isolated incident note. All final UI acceptance used the restricted three-GET safe harness.
