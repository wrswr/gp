# C6 开发版定向回归与环境复核 — 2026-11-03

## 环境

在 Windows 开发机上通过 Docker Desktop Linux daemon 检查：Docker client/server 29.8.1，daemon `linux/x86_64`；`docker version` 与 `docker info --format` 均成功。此次没有启动应用服务，也没有访问生产或真实行情源。

## 本轮定向回归

在 `E:\lumo-trade` 执行：

```powershell
.\.venv-intraday\Scripts\python.exe -m pytest -q tests/test_daily_forecast_repo.py tests/test_daily_forecast_application_service.py tests/test_daily_forecast_preview_service.py
node tests/test_c6_quote_snapshot_ui.cjs
```

结果：Python `23 passed`；报价快照 UI `2 scenarios passed`。覆盖归档并发/幂等、应用服务、当前日实时报价不得进入预测输入、报价 UI 始终禁止把未验证行情用于预测。

## 文件 SHA-256

| 文件 | SHA-256 |
|---|---|
| `data_store/daily_forecast_repo.py` | `7EF45F26AB60F08867C9A938326D1FB7BB941FEEAAF9CB31F6BBFA91F194CABF` |
| `webui/services/daily_forecast_preview_service.py` | `8B80B35F42536777EE3EDECB4D0C3C410A3EAA63DA5532E611066F6FD9196ED3` |
| `webui/services/kline_service.py` | `47E8C89B7755D1486EEBA40F2F79E0E24C65BE170C23BE232C78DB2708E23B36` |
| `webui/static/lumo_c6_quote_snapshot.js` | `35891A727B58584741EEF54DFF9E0A2A0E30F7506EBCF55DEDEC8036A2C56C65` |
| `tests/test_daily_forecast_repo.py` | `E6135D180A41467EE9E28DF44E87FDF76D377894407CBEA811CF1FC6868E03A6` |
| `tests/test_daily_forecast_application_service.py` | `4BC55225F3107608130A65B008F11AB3D7C2440A6BE6658069A2BCC86C062FAF` |
| `tests/test_daily_forecast_preview_service.py` | `62F364B67910776FEE5D369E2BCAAD7A248B4777A161137206ECE8673B63C1C7` |
| `tests/test_c6_quote_snapshot_ui.cjs` | `3D4C8F52296750FBFD54549826B2D0DC0359520E07E4CED7DCFC1DEB0D6DB12D` |

## F3/F4 验收边界

现有已签名 F3 运行记录 `ccc94461-70fd-4e44-afb8-66f4b93ad637`：Docker/Qlib 0.9.7 合成运行 exit 0，25/25 合成预测，容器回执校验成功。它仅证明合成 runner 路径；`forecast_effect=not_confirmed`。当前 F3/F4 的真实数据证据仍不具备可接受的来源/许可、完整 PIT 股票池/公司行动时间语义及同期 Lumo 历史预测，不能据此发布真实效果或准确率结论。

### 2026-11-03 本地行情包补充审计

只读、512 MB DuckDB 主审计并使用 1 GB 独立行键检查完成。包大小 `1,001,402,368` bytes，SHA-256 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`；14,496,343 条 bars 的 `(security_id, trade_date)` 键唯一。上游 GitHub README 将数据范围声明为沪深 5,559 只（含退市股）；实际主表为 SSE 2,467、SZSE 3,092，符合其声明的交易所范围，BSE 不在声明范围内。该范围声明和数量对齐仍不证明逐日点时股票池完整。

上游为 `noblechang/a-share-data` 的 `FREE_DATA_v0`（发布页列出提交 `7a8d083`）。本地 DuckDB 哈希与仓库 `SHA256SUMS.txt` 的哈希一致；README 声称基础来源为 BaoStock、ETF 为腾讯、AKShare 用于审计，且仅供学习研究。当前只验证了发布文件哈希与作者的源声明，未独立重建源数据，也未找到正式数据许可文件，因此许可仍未确认。

审计列出 3 条 OHLC 全缺记录：`CN:SZSE:000022`（2018-12-26）、`CN:SZSE:000043`（2019-12-16）、`CN:SZSE:300114`（2025-02-17）。三条均为 `tradestatus=0` 且成交量、成交额为空，记录分类为 `no_trade_flag_and_no_ohlc`。BaoStock API 文档将该字段定义为 `1=正常交易、0=停牌`；但尚未证明此数据库确由 BaoStock 生成，因此报告只记为“与 BaoStock 停牌码相符”，不当作已验证的停牌标签。[字段说明](https://github.com/baostock/baostock/blob/master/docs/pythonAPI.md)。这些记录在评分中须排除或待来源核验后处理。

新审计收据：`lab_tmp/c6_public_data_intake_20261103/audit-report-v6.json`（SHA-256 `C25C37E7780C075A6D355482FE9E78CA7D7D4CE6AACAD9D06B4F9AF2E8B05FB3`）。审计脚本 SHA-256 `B27F5FE11FA63A60536319CEE007974212DD8BC7FD7A445D5A19531B54D9A721`；新增审计测试 `tests/test_c6_public_duckdb_audit.py` 为 `3 passed`（SHA-256 `69CC0B085E782261216B116DCA5AF3BEFA48F923CB7E6F42EA32E8C51525ACAB`）。审计将交易所覆盖按上游声明的沪深范围比较，BSE 明确记录为不在此包声明范围。结论仍是 `acceptance_status=not_accepted`、`license_status=research_only_use_declared; formal_license_not_confirmed`、`point_in_time_universe_status=partial_not_proven`、`corporate_action_and_calendar_status=partial_not_proven`。哈希匹配、数据结构和范围声明只足以支持隔离研究运行准备，尚未执行该行情包上的真实 Qlib 运行，也不解锁 F4 真实效果结论。

## 当前行动门

Docker 环境不是阻塞项，本轮无需用户运行命令。真实效果验证仍需可核验且获准使用的 PIT 股票池、同期预测快照、带公司行动/停复牌/退市与交易日历的行情、标签成熟和特征可用时间；否则只可保持 `not_confirmed`，或从实时归档起开展前瞻确认期。

## Kronos-mini runtime smoke (added 2026-11-03)

An official commit-pinned HF Kronos-mini plus tokenizer loaded and produced 3 daily prediction rows from 64 synthetic OHLCV rows in an isolated CPU Docker image (offline inference, read-only source/model mounts, 4 GB memory cap, 2 CPUs, non-root). The dependency lock was hash-enforced during offline image build and `pip check` passed. Raw run SHA-256: `493914732FCA9DA93E33D13D6A818A15C073AD461CCD8FEBA940BF1307037EA7`.

The product loader now supports optional local pinned model/tokenizer directories through `LUMO_KRONOS_MINI_MODEL_DIR` and `LUMO_KRONOS_MINI_TOKENIZER_DIR`. The existing ModelScope path remains the default when both are unset; partial configuration or content hash mismatch fails closed. An offline Docker run through `load_model_payload` and `run_kronos_daily_bars` returned `http_status=200`, `daily_archive_ready=true`, and three finite rows; raw log SHA-256 `B92CCCD6698BBE33AD09E6CD3EEF7D57A9A0DA050F284294E5EEE192E5870B11`. The `test_model_runtime.py` final regression was **12 passed**. Cross-platform tree hash sorting now uses normalized relative POSIX paths; Windows and Linux hashes match. Detailed revisions, artifact hashes, retained failures and boundaries are in `C6_KRONOS_MINI_CPU_SMOKE_20261103.md`.

This validates the model loader/service adapter, not the HTTP route, browser UI or trusted daily evidence resolver. True prediction effects remain `not_confirmed`; the Linux signed resolver and qualifying real historical data are not provisioned.

## Chromium-to-Robyn daily forecast integration smoke (2026-11-03)

Ran `tests/browser_c6_daily_robyn_integration_smoke.py` with the installed Windows Chrome against the current C6 template fragment and production JavaScript, forwarding browser API requests into the actual Robyn handlers through `robyn.testing.TestClient`. **6/6 expected routes were exercised**: preview, auth login/logout, account evaluation, model load, and formal forecast. The preview request excluded the displayed quote overlay; authentication remained in page memory; model loading used an injected synthetic runtime; and the formal B1 route returned HTTP 503 without a trusted evidence resolver. No prediction was archived, and effect status remained `not_confirmed`. Desktop/mobile screenshots show no horizontal overflow; the run recorded zero page errors.

The harness sets a per-run `KRONOS_USER_DIR` under `lab_tmp`, disables the MarketIntelligence background refresh before importing `robyn_app`, clears proxy variables, blocks non-loopback Python sockets, and gives Chrome a deny-by-default resolver rule while intercepting every page request. The final run recorded **0 non-loopback Python socket attempts** and started no production server. Result JSON SHA-256: `95FD47D535294548DF959D0B21E6B70A1D42692C5553BC4B418684E735B978E0`; harness SHA-256: `6C5752EE870E30E06E3914B8584926F965D1143F0868DDCE4701D88D6B0E9A1F`. Artifacts and logs: `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-195321/` and `lab_tmp/c6_daily_robyn_browser_e2e_20261103/attempt-07.log`.

Safety correction retained: the first unguarded attempt imported the full app before the background-refresh side effect was disabled. Its log records **37 successful HTTP requests to Sina's public quote endpoints**; that attempt failed before producing a test result. We stopped it, preserved the log at `lab_tmp/c6_daily_api_browser_e2e_20261103/execution.log`, and added the import-time suppression plus socket/browser network guards before the successful run. The later harness iterations also retain their setup/assertion failures in `attempt-01.log` through `attempt-05.log`; they are not counted as passes.

This is a synthetic browser-to-handler integration check, not an end-to-end real-data or deployed-session acceptance. It does not validate source licensing/PIT, actual Kronos inference in the HTTP route, cross-account behavior in a deployed browser session, or forecast accuracy. F3/F4 remain `not_accepted` / `not_confirmed` pending admissible evidence.

## Pinned Kronos model-load route and CPU inference helper (2026-11-03)

Closed the local integration gap left by the Docker-only model smoke above. The new `tests/c6_kronos_real_model_route_smoke.py` imported the actual Robyn app after suppressing the pre-existing market-refresh side effect, then exercised the authenticated `/api/c6/model/load` handler against the repository's local, tree-hash-pinned Kronos-mini and tokenizer artifacts. It also invoked the actual `run_kronos_daily_bars` helper with 64 synthetic OHLCV rows. Outcome: route HTTP 200; 3 finite forecast closes; CPU; pinned model SHA-256 `eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08`; tokenizer SHA-256 `2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419`; no forecast archive was created; zero non-loopback Python socket attempts. Process RSS moved from 269.3 MiB to 324.3 MiB (about 55.0 MiB for this measured run; this is a process-level before/after delta, not an isolated model-only peak measurement).

The base `.venv-webui` was not modified. The missing `safetensors==0.7.0` Windows wheel was fetched from official PyPI with hash enforcement and installed only into the run-scoped `lab_tmp/.../isolated-site-packages` target. Retained lock and wheel are under `lab_tmp/c6_kronos_real_model_route_smoke_20261103/run-195953/`; final result is `lab_tmp/c6_kronos_real_model_route_smoke_20261103/run-200326/result.json` (SHA-256 `3D43DA1D3482160AD2A221EDF1B15E620E268E0989E9AFF9AE9BB2270CC9C335`), and the test harness SHA-256 is `E43E9E932795EBFD17160638D28D03BBB67804595133B64D0B19CBCE2F67D0AF`.

This proves the pinned local model can load through its actual API handler and its actual daily inference helper can process synthetic bars. It does **not** exercise `/api/daily-forecast/run` with trusted evidence: that formal route is still expected to fail closed (HTTP 503) until the trusted daily evidence resolver is provisioned. It is not a real-market prediction-effect test and does not change F3/F4 acceptance (`not_accepted` / `not_confirmed`).

## Chromium-to-Robyn candidate archive integration smoke (2026-11-03)

Added `tests/browser_c6_candidate_robyn_integration_smoke.py` to close the gap in the earlier candidate browser smoke, which mocked the API. This run used Chromium with the current screener template/JavaScript and forwarded requests to the actual Robyn login, screener, candidate-list and logout handlers; persistence used the real candidate snapshot service and a per-run temporary account store under `lab_tmp`. The screener itself returned a deliberately synthetic fixture. The test verified the UI's market filter (`pct_min=1.5`, `exclude_st=true`), sort `main_net_wan`, and request limit 100; the complete 120-member decision set was archived (42 included, 78 excluded), while only 10 display rows were returned. The archive list rendered the saved denominator and `caller_declared_unverified` provenance. Login gating, logout cleanup, no browser page errors, and no private full-member payload leakage also passed.

Network controls intercepted every Chromium request, disabled the app's market-map refresh before import, cleared proxy variables and denied all non-loopback Python sockets. Final result: `lab_tmp/c6_candidate_robyn_browser_e2e_20261103/run-203703/result.json`, SHA-256 `FFB656C3EE3F714B122E278E7E1F95DFAABB103F8B3E3F147C38F613DB51DB41`; harness SHA-256 `51ED0515BF8053D1F291FB1C346259C82E8847AE77C08BC94E220B129DACFEBD`. The run reports `C6_CANDIDATE_ROBYN_BROWSER_INTEGRATION_PASSED routes=4 python_socket_attempts=0`.

The harness development attempts are retained rather than counted as passes: `manual-rerun-01.log` records a debug-fixture serialization error; `manual-rerun-02.log` and `manual-rerun-03.log` record that the test adapter incorrectly passed the browser query string as part of the Robyn route path (404). The adapter now splits path/query and passes `query_params`; `final-run.log` is the passing run. This is an isolated synthetic integration smoke, not real-data provenance or forecast-effect validation. It does not change F3 acceptance or F4 effect status.

## Authenticated daily forecast → pinned Kronos → archive integration smoke (2026-11-03)

Added `tests/c6_kronos_daily_api_archive_smoke.py` to exercise the actual authenticated model-load, formal daily-forecast, and evaluation Robyn routes together with the actual application service, local pinned Kronos-mini predictor, and account-scoped archive repository. The test supplied 64 synthetic OHLCV rows and injected synthetic server-side source/calendar evidence. Results: model load HTTP 200, formal forecast HTTP 201, evaluation HTTP 200; three forecast horizons; archive readback identity/idempotency hash matched; response retained `forecast_accuracy_confirmed=false` and `effect_status=not_confirmed`. No non-loopback Python socket attempts were observed.

The run used an isolated per-run user root at `lab_tmp/c6_kronos_daily_api_archive_smoke_20261103/run-204734/user-data`. It did not modify the base `.venv-webui`; the PyPI `safetensors` wheel was installed with `--no-index --no-deps --target` into the run-scoped `env-01/isolated-site-packages`. The first attempt is retained at `attempt-01.log`: the test expected a nonexistent `snapshot_sha256` receipt field; the repository correctly returns `idempotency_hash`. The assertion was corrected to check the repository contract, then the final isolated run passed.

Artifacts: result `lab_tmp/c6_kronos_daily_api_archive_smoke_20261103/run-204734/result.json`, SHA-256 `8555CEEF14CEE0BAF7E577F238D9395E54E591D4BFB269DCB60B41C04E55904B`; harness SHA-256 `63B15DCF18D1A9A6C2B5262E8F8EF7D78E3FCB9A67C9781F6225DA63C0464B72`; final process log `lab_tmp/c6_kronos_daily_api_archive_smoke_20261103/final-run.log`, SHA-256 `E3195DEF08FEC9A861FDE2CB2913A199D81B644254BBA9D5C3497617F6B4936D`.

This closes a local synthetic API/model/archive wiring check. It does not validate the actual signed Linux resolver, real licensed/PIT market evidence, deployed browser-session flow, or forecast accuracy, and it does not start the 252-session prospective confirmation period. F3 stays `not_accepted`; real effect status stays `not_confirmed`.

## Linux signed-evidence resolver smoke (2026-11-03)

Added `tests/c6_daily_evidence_linux_smoke.py`. It creates an ephemeral Ed25519 key and canonical **synthetic-only** source-evidence bundle inside a Linux container, installs the signer pin/bundle/signature as root-owned files under a tmpfs system path, then drops to uid/gid `65534` before invoking the actual `configured_daily_evidence_resolver()` and OpenSSL verifier. Container policy: pinned Python 3.10.22 image, `--network=none`, read-only root filesystem, 256 MiB memory, one CPU, dropped capabilities except `SETUID`/`SETGID` needed for setup/drop, and only `/tmp` plus `/etc/lumo-c6` tmpfs mounts. The repository is mounted read-only.

The run accepted the valid signed bundle and rejected an out-of-scope account, expired bundle, signature-mismatched bundle, non-0444 evidence file, and group-writable parent: **6/6 checks passed**. It reports `forecast_accuracy_confirmed=false`; no DB, market data, application service, or production process was touched. Final denominator-bearing run: `lab_tmp/c6_daily_evidence_linux_smoke_20261103/run-02/docker.log`, exit 0. The earlier passing output-only run is retained at `run-01/docker.log`; pre-fix error history is in `run-01/attempt-history.md`. Windows adjacent regression (`test_c6_daily_evidence_resolver.py`, `test_c6_daily_input_admission.py`, `test_daily_forecast_input_reader.py`) passed **35 tests + 2 subtests**; `py_compile` passed.

The first Linux attempts exposed a resolver defect: parent validation used `mode & 0222`, which rejected root-owner-writable but non-group/world-writable standard parents such as `/etc` (0755). Changed the parent check to reject only group/world write bits (`0022`) while retaining expected-owner and symlink checks; pinned evidence files still require exact mode 0444. The Linux smoke now also verifies that a 0775 parent is rejected. Failed attempts are retained in this validation history and are not counted as passes.

SHA-256: resolver `webui/services/c6_daily_evidence_resolver.py` = `FCA2809CA2BD9EEE535D9F5A823FB440C22838945A252FB88375EE4A98D21353`; harness `tests/c6_daily_evidence_linux_smoke.py` = `ADB445521F06CE0E7CF499B933DA58970DEE836D49B7C74B3702F849F5C5AA7B`; final Docker log = `D32C49D420506AD0814AE5877AFCFFA0FC7D1998921034E7AE794D29F414DB52`.

This verifies Linux resolver file/signature/scope behavior using synthetic evidence. It does **not** admit the current public dataset, establish its license or PIT completeness, prove a live app deployment, or confirm forecast effect. F3 remains `not_accepted`; F4 remains `not_confirmed`.

### Linux signed resolver → local reader → pinned Kronos → archive integration — 2026-11-03

Added `tests/c6_daily_formal_forecast_linux_smoke.py` to exercise the integrated application service inside the existing pinned, offline Kronos Linux image. The container ran with `--network=none`, a 2 GiB memory cap, 2 CPUs, read-only source/model mounts, read-only root filesystem, and tmpfs-only writes. It generated 23 synthetic daily OHLCV rows, an ephemeral Ed25519 signer and a canonical synthetic evidence bundle in-container; then it used the actual Linux resolver, SQLite schema/contract, read-only daily input reader, formal application service, locally pinned Kronos-mini/tokenizer and account archive repository.

Final clean run: **10/10 checks passed**. It rejected a user outside the signed scope before opening SQLite; admitted the fixture only after resolver/signature and persisted-contract checks; confirmed the read path made no SQLite mutations; produced three forecast horizons with the actual pinned CPU model; archived and read-checked the immutable snapshot under the fixture account root; and preserved `forecast_accuracy_confirmed=false`. The source/model are synthetic test fixtures for this run; no provider, production database, production service or network was accessed.

The integration exposed a real contract mismatch: the signed evidence format permits a text `calendar.evidence_ref`, but the application service unconditionally passed that value to `dict()`. The service now normalizes non-empty text refs to `{"id": <text>}` and preserves structured refs as mappings. A regression assertion covers the text form; the adjacent Windows suite reports **42 passed, 2 subtests passed**.

All iterations are retained: `run-01` failed because the script path did not add the mounted repository root to `sys.path`; `run-02` found a missing ephemeral model-user directory; `run-03`/`run-04` reached the application and surfaced the calendar-reference type mismatch; `run-05` completed the flow but had a smoke-report expected-count typo (the actual 10 checks passed); `run-06` is the final clean 10/10 receipt. Final log: `lab_tmp/c6_daily_formal_forecast_linux_smoke_20261103/run-06/docker.log`, SHA-256 `864366BB8FBA79AD45D54A7DCC4CBFBCE7E01F1A7631D72D4CE0FD4426E7BB06`.

This closes a local synthetic integration gap in the signed-resolver-to-archive code path. It does not establish market-source licensing, point-in-time universe completeness, real forecast accuracy, or the 252-session confirmation period. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.

Relevant SHA-256: application service `webui/services/daily_forecast_application_service.py` `4BD30278EBF08EDA46008CF88552AE7686960EDC9D3295AE5EBDAC0D92F000F6`; regression `tests/test_daily_forecast_application_service.py` `80452C41AEA0E5C2E8062B7EDB98933F351BCDF8A599847C8965BEF155267324`; Linux integration harness `tests/c6_daily_formal_forecast_linux_smoke.py` `07E44D99EE22FBFBC1594B7B6975552ADA8A73FD98BEC1A9283CAB6450035B77`; final log SHA-256 is recorded above.

### Robyn HTTP formal-route isolation correction — 2026-11-03

Re-ran `tests/c6_daily_formal_forecast_robyn_linux_smoke.py` against `lumo-trade:local` image `sha256:04aef25ec3130ff1d4a772fdf94bdf97bcda099191358db79d521ed787e0e3fc`. The harness now explicitly places the app DB/config/results/model-cache paths under `/tmp/c6-robyn-daily-route`; only the synthetic fixture connection returns an in-memory SQLite database. Docker used `--network=none`, read-only root and source mount, bounded memory/CPU/PIDs, and tmpfs for `/tmp` plus synthetic signed evidence. The current log contains no `/data/user` path and reports **13/13 checks passed**: unauthenticated and out-of-scope requests do not open the DB, the actual Robyn formal route accepts the signed synthetic fixture, selects the isolated account DB path, makes no fixture DB mutations, creates three forecast horizons and reads back the account archive. Evaluation remains `not_confirmed` and `forecast_accuracy_confirmed=false`.

Current harness SHA-256: `tests/c6_daily_formal_forecast_robyn_linux_smoke.py` `9F96B43DB383A0A2D3153693BA300322C699E57BC9B2BD7FDA56A98D323ACDB6`; Docker log: `lab_tmp/c6_daily_formal_forecast_robyn_linux_smoke_20261103/run-02/docker.log` `6551040AAAD9A998C3F0785D1C540007C7AB3AF003B1FC44C70C7F5883C1C88E`.

The first run is retained but **not counted**: it emitted the image's default `/data/user/...` path in an import-time initialization log and its output denominator was mislabeled (12 actual checks, `checks_expected=10`). Its SHA-256 is `E448D912C7B6D5D3A9E5EE39AE892E2F3337C965614933CA58D2D0032BE77AB1`. The connection accessor had already been replaced by the in-memory fixture before HTTP requests, but the default-path observation still required correcting and rerunning the isolation check. The passing run does not establish licensed/PIT market data or actual forecast accuracy; F3 remains `not_accepted`, F4 remains `not_confirmed`.

#### Non-root application identity rerun

The follow-up `run-03` provisions the root-owned synthetic resolver files while privileged, then drops supplementary groups/GID/UID to `65534:65534` before issuing Robyn HTTP requests. Result: **14/14** checks passed, including the asserted non-root identity; the same auth/signed-scope/account-path/read-only/archive checks pass. Docker retained network isolation, read-only source/root and tmpfs-only writes. No `/data/user` path appears. Log SHA-256 `295F51D41A9DDFBB45AD606D6FAA0FECDB4BE6E31E2F6A6054F653818D23B979`; harness SHA-256 `9C0506EF34A01D5EF90F3A143FE9ECCDE4E84CE15C42429CBDE043B06D49B936`.

This strengthens the Linux application-identity check only. It remains a synthetic test and does not change F3 source/PIT/license acceptance or F4 effect status.

## F3 public-market Qlib run — exploratory only (2026-11-03)

The signed real-market runner was executed once against the locally downloaded DuckDB sample, not just the synthetic fixture. Run `f3run20261103c` used Qlib 0.9.7, exited 0, and its launcher verified the container receipt. The frozen forecast denominator was **396 predictions** across 99 securities and four sessions (2024-01-26, 2024-01-29 through 2024-01-31); all 396 were emitted. Container elapsed time was 8.497 seconds. Limits were 2 GiB memory, 2 CPUs and 64 PIDs; the runner was network-disabled with read-only input/root mounts. The DuckDB-to-JSONL preparation was bounded separately and retained its requested source denominator.

This is a Qlib/data-path smoke on a deterministic engineering sample, not a random universe or a Lumo forecast. The run result explicitly remains `acceptance_status=not_accepted`, `license_status=not_confirmed`, `pit_eligibility=not_proven`, and `effect_status=not_confirmed`. It does not lift the public package's source/license/PIT gaps or establish prediction accuracy.

Source DuckDB SHA-256: `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`; prepared manifest: `dec76a083c11556e10958c1a3b26b0bac07b6d684fe49144af485e30e12cedba`; prepared forecast rows: `b8056f6bc69637309ba2d34e5c35b319f643d1bafe20fc16933935a294306793`. Run artifacts are under `lab_tmp/c6_public_data_intake_20261103/f3-real-market-runner/runs/f3run20261103c/`:

- `result.json`: `98b55cb941d826443e40f2b88b14f3a3a62e00809864b26049bc8fc5d9fcafc4`
- `launcher_receipt.json`: `24668c130e9c6a27c1d47ca4a89d8c2f6304740233ed9e4bedf88c9040b5b8ac`
- `launcher.stdout.log`: `d01da939b6d2e281edd255b6d38e3267afe850cd7caa4bbc8125f587a4d17051`
- `launcher.stderr.log`: `8272b1e0a589c4812ec806eebb8a4cde810a02a97bf4dacf63297c2ca73bf44a`

The complete Robyn route regression also has a later pass record: `tests/test_robyn_app.py` **36 passed in 242.80s**, after the host filesystem scan was isolated in the test. This closes that local regression gap; it does not change external source or forecast-effect gates.

### Full product-template browser rerun

Extended `tests/browser_c6_daily_robyn_integration_smoke.py` from the extracted C6 fragment to the fully rendered `stock_analysis_home.html` template. The browser now opens the real collapsed `details.advanced-tools` section before exercising the C6 controls; without opening it, the quote panel is correctly present but not visible. Two failed diagnostic runs are retained at `lab_tmp/c6_daily_robyn_browser_e2e_20261103/attempt-08.log` and `attempt-09.log`; they exposed that test setup omission and are not counted as passes.

Final run: `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-221621/result.json`, SHA-256 `157508DFED144EABE16E17DDA9A4C04CFE21DB2DB124EEC6B0F998A5AF9014B5`. All 6 expected Robyn routes passed in the real product page: quote-safe preview, login, account evaluation, model load, formal run (expected fail-closed HTTP 503 with no trusted resolver), and logout. No page errors or non-loopback Python socket attempts; desktop and mobile widths had no horizontal overflow. Screenshots: `run-221621/desktop.png` and `run-221621/mobile.png`. Updated harness SHA-256: `BF1BF91B8EDE3C9A2A45FDE462837FEE3A73BF55929EE72FC7D433D99E1A2FBC`.

This is still a synthetic browser/API integration check. It confirms the product-page markup and local C6 interactions; it does not supply trusted real market evidence, prove licensed/PIT completeness, or establish forecast accuracy. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.

### Full product K-line → quote → forecast browser flow

Strengthened the preceding full-template check so it now retains and executes the actual inline `stock_analysis_home.html` controller, opens the real collapsed analysis section, enters `600000`, and clicks the page's K-line “查看” button. The request traverses the actual Robyn `/api/stock-kline/:stock_code` handler with an injected deterministic K-line service fixture; the page controller then sets its K-line context and invokes the actual quote snapshot renderer. No direct test call to the renderer is used. The six C6 Robyn routes remain live through `TestClient`; five unrelated dashboard bootstrap requests are explicitly returned synthetic empty responses, and unrelated app scripts are omitted.

Final run `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-222558/result.json`: **12 total browser API requests** (1 actual K-line handler, 6 actual C6 handlers, 5 isolated bootstrap stubs); all expected paths observed, no page errors, no non-loopback Python socket attempts, and no auth token in local/session storage. The daily formal request correctly fails closed with HTTP 503 because the trusted evidence resolver is intentionally disabled. Desktop/mobile viewport overflow checks passed. Result SHA-256 `FA0888742B599681670939639AE834E72FF6A819C8C2926DA1F63613AE1286D5`; harness SHA-256 `7463562A55F35A5168DFA69373585E60AD0E70AD72248ACC130D965AAC39B92D`; final log is `lab_tmp/c6_daily_robyn_browser_e2e_20261103/attempt-12.log` (SHA-256 `D49AC3406568892BB30E03D0908312D2151F07E36002AA59BF0399E4C70AC4D4`). Screenshots are `run-222558/desktop.png` and `run-222558/mobile.png`.

The intermediate `attempt-11.log` is retained: after wiring the actual full-page script, it correctly revealed the product stores the selected chart code in localStorage, so the old test's “all browser storage empty” assertion was too broad. The check now asserts that the C6 authorization token is absent from local/session storage while allowing the unrelated chart preference. This synthetic run strengthens local UI-to-route wiring only; it does not establish a deployed login/session, trusted real-data resolver, F3 source admissibility, or forecast accuracy. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.

### P3/F2 structural crosswalk strictness regression — 2026-11-03

A focused review found that the P3/F2 crosswalk treated Python `true` as horizon `1` and checked only that there were three horizon result objects, without binding each result's `target_horizon` and `target_at` back to the declared horizon/date pair. The adapter now requires exact integer horizon types (booleans rejected), exactly the declared P3 horizons, and one-to-one result/date alignment. This is structural validation only: the adapter still does not create F2 label rows, authenticate evidence, or assert forecast quality.

Regression history is retained in the goal-turn tool output: the pre-fix baseline was 7/7; the new tests then reproduced all three defects (3 failed, 7 passed); after the fix the adapter suite passed 10/10 in 0.54s. The combined adapter, formal application-service, and preview-service regression passed 25/25 in 4.22s using `.venv-intraday`. A first attempt with the base Python and `.venv-webui` could not start because neither environment has `pytest`; these were environment-selection errors, not test failures. No test is currently running.

Changed files and SHA-256: `research/c6_p3_adapter.py` `3C7219BFB7F2159926D38A5F77B82DD70492DB0034FCC098D14C82657675DB64`; `tests/test_c6_p3_adapter.py` `F659D260AA2B8071D82FC6E840A6BF685F7D2D4028E89DD60AE447A7BE0767EC`. The formal and preview application services were not changed in this pass.

This closes a local malformed-crosswalk acceptance gap. It does not authenticate the crosswalk evidence or admit the current market-data package. F3 remains `not_accepted`; F4 forecast-effect status remains `not_confirmed`.

### P3/F2 crosswalk full-page regression — 2026-11-03

After the structural adapter fix, reran the full Chromium product-page smoke through actual Robyn test-client routes. The actual K-line button path and quote-safe preview still pass; the formal route remains expected to return 503 with the trusted resolver disabled. Result: **12 API requests** (1 actual K-line handler, 6 actual C6 handlers, 5 isolated dashboard stubs), no browser page errors, no non-loopback Python socket attempts, and `effect_status=not_confirmed`. Result JSON `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-223647/result.json`, SHA-256 `5D0399CD681F8A08B01AA965D66F75C9A5752C4AB6A4BC0798714F45F93F2E24`; harness `tests/browser_c6_daily_robyn_integration_smoke.py`, SHA-256 `7463562A55F35A5168DFA69373585E60AD0E70AD72248ACC130D965AAC39B92D`.

The first invocation used `.venv-intraday`, which does not contain Playwright and exited before test setup; no browser test ran in that invocation. The rerun used `.venv-webui`, where Playwright is installed, and passed. This run revalidates only synthetic local UI/API wiring and fail-closed behavior; it does not prove deployed session integration, admissible real-data provenance, or forecast accuracy.
