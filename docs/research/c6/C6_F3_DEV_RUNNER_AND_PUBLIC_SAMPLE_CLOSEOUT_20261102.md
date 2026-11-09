# C6 F3 development runner and public-data sample closeout — 2026-11-02

## Result

The F3 synthetic Linux Docker/Qlib runner is present in the development tree and its independently reviewed one-use run remains auditable. A small, publisher-labeled CC0 price snapshot was added under test fixtures and verified through the public-data manifest verifier. The run is still synthetic-only; the public CSV is a separate integrity/CSV-parser smoke fixture and is not passed to the fixed synthetic Qlib runner.

## Development-tree runner artifacts

| Artifact | SHA-256 |
|---|---|
| `research/c6_f3_linux_docker_runner.py` | `6f8d97a1e62aafbcac1bb1b84bc1f55038fbf310158c9eed3add61222720d4b4` |
| `research/c6_f3_container_entrypoint.py` | `de20ab34da807d76598a63eb7f1f4b6d7eef61f9688b3c51eceec7207ee9f3dd` |
| `research/c6_f3_synthetic_fixture.py` | `58feb9b7ad314c758cd1a670b1bd63925911574d0165621b042fd3bbc34a592b` |
| `research/Dockerfile.c6-f3-synthetic` | `c114c77a3bbaf35de771014746543e4a5d6cda6ad93fe31bb4530816c8cf8d90` |
| `research/requirements-qlib.lock` | `61e1152b2849f6a746e837312f9682fe5a911737c6c10d8ca01a8b8c157ce850` |
| `tests/test_c6_f3_linux_docker_runner.py` | `d3d8702c2427f0d2f838eda7b94dc0586bb468bcdfbe6bb6c0d324e2c0654002` |

The prior one-use run `12ad9fc4-cf38-4c2f-8ca2-42f37beb733b` used immutable image `lumo-c6-f3-synthetic@sha256:6bca33c0311b422565da1a36945cf7df8f3c427d67b7db70d1202c297493a04b`. Qlib 0.9.7 trained and emitted all 25/25 synthetic forecast rows; independent read-only review accepted the synthetic runner boundary. `forecast_effect=not_confirmed`; no real-market result or product accuracy claim follows from this run. Run payload, signature, predictions, logs, and receipts are retained under `lab_tmp/portfolio_c6_20261031/f3_docker_work/` in the development tree.

## CC0 public price sample

A saved S&P 500 daily-price sample was downloaded from the publisher's dataset page and copied into `tests/fixtures/c6_f3_public_cc0/` (not runtime or production data). The publisher labels this snapshot CC0 1.0 and identifies the upstream Kaggle snapshot/version. The exact source and limitations are in the fixture README and `intake_manifest.json`.

- CSV: `tests/fixtures/c6_f3_public_cc0/data/prices.csv`
- Size: 4,820,733 bytes; SHA-256 `9c2c6d7ebe39b6971a761880e1b5efe5dca1e887d51d9f5afdd059d4c2ac9971`
- Parsed streaming denominator: 43,277 rows; 172 symbols; 252 observed dates, 2023-12-21 through 2024-12-20; zero blank required fields.
- Manifest SHA-256: `d4f884a2223219725807df54061a7d4028e1929dbe340828fa276012a2f816c2`
- Verifier receipt: `status=verified`, one file, 4,820,733 bytes; tree SHA-256 `465ed1bc903a541955f42ce7fb60370f03871bcf2239659b7d5d43016c9d77f5`.

This is a saved subset, not the full S&P 500 and not point-in-time membership. It lacks authoritative PIT membership, complete corporate-action event/knowledge-time history, a complete exchange calendar, and feature available/received timestamps. No missing rows or events were invented and presented as real. The project's generated 150-row Qlib fixture remains separate and explicitly synthetic.

## Developer-target verification

One no-network Linux Docker test run mounted the development checkout read-only, used a non-root UID, read-only container root, bounded tmpfs, 2 GiB memory, 2 CPUs, and 64 PIDs. It executed:

- all 19 F3 Docker launcher tests;
- 3 public-sample manifest/CSV/scope tests.

Raw result: **22 tests, 0 failures, 0 errors, 1 skipped** (the Windows-only host refusal check is intentionally skipped on Linux); thus 21 applicable tests passed. Log: `lab_tmp/portfolio_c6_20261031/f3_docker_work/runner-cli-logs/f3-dev-public-data-integration-r2-20261102.log`, SHA-256 `b5a46e520004c1928c821363f27977de006427fff1aeadd463c0a9af60a0f3d3`. The immediately preceding attempt is retained at `.../f3-dev-public-data-integration-20261102.log`, SHA-256 `b9f5dada465489e5f6f68c6f4877aef1e780f33b8d260158709ea848e3f21ae4`; it exposed and led to removal of an invalid assumption that each symbol's source rows were date-sorted.

The independent CLI data-integrity check was also run against the development fixture and returned the manifest and tree hashes above. No service was started and no production data store was accessed.

## Acceptance boundary

F3's **synthetic Docker/Qlib runner path** and the development-tree **public sample integrity/parser smoke** are merged and verified. The public dataset does not make F3 real-data acceptance complete: PIT universe membership, complete/authoritative action and calendar evidence, and verified data-use/source lineage remain open. The larger Qlib input with unclear downstream rights remains in the isolated research area. F4 remains exploratory/not formally accepted; F5 remains separate. No trading or portfolio execution was added.

## Current runner execution addendum — 2026-11-03

The earlier runner/lock hashes above are superseded for this current execution by the signed run below; the historical run and its evidence remain preserved.

- Run ID: `ccc94461-70fd-4e44-afb8-66f4b93ad637`; signed payload SHA-256 `435649e2ad71323d13c933a9eab4f2e4498d74a96877bee54e9d55a0e42e859a`; signature SHA-256 `9a36534ccfba922df0df06e555ec532b852dcfb3f26b4c45bee73a853ca1abec`.
- Runner SHA-256 `7ae1e460f11d509987511f1fab8d9aff934c12802e394743bf72aeb128bf1c15`; dependency lock SHA-256 `027f826a043a28a07b2316b6c45b58d2e40059f8e64a344b9ffb155aad8f26c0` (190 LF lines; package/version/hash entries unchanged from the approved candidate).
- Pinned image `lumo-c6-f3-synthetic@sha256:6bca33c0311b422565da1a36945cf7df8f3c427d67b7db70d1202c297493a04b`; container ID `feb42e5b36a13b80a622e5f99e891322be7ff716625bc44e8b70a87d9805fdff`.
- Result: exit 0, 6.363005 seconds, 25/25 synthetic predictions verified, Qlib 0.9.7; `forecast_effect=not_confirmed`, trading artifacts disallowed. The runner was approved and executed in WSL Ubuntu-24.04 with the user-owned one-use signature. No real market source or model effectiveness was tested.
- Evidence directory: `lab_tmp/portfolio_c6_20261031/f3_docker_work/runs/ccc94461-70fd-4e44-afb8-66f4b93ad637/`. Launcher receipt SHA-256 `db0128bc3b4c1ec6409882c8cb8ad7d44cb7c7ba929fd343d0b53327e6e6e55`; container receipt `17edd599b02ced6aec3788c2531fdc1223f14b948758bd73aacebe9121315dd2`; predictions `05ec1add4cd14a056ad332c96c768b96d13ea1de3273b6e96f528ceaa30c9d3d`.
- Two pre-launch refusals were preserved: the first detected CRLF bytes against the signed LF lock hash; the second was a misspelled signature path. Neither launched Docker. The corrected invocation above is the sole successful run for this approval.

This addendum accepts only the current isolated synthetic Docker/Qlib runner path. F3 real-source/PIT/license acceptance and F4 true-effect confirmation remain open.