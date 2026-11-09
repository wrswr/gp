# Lumo C6 阶段成果报告 — 2026-11-05

## 结论

C6 forecast-only 工程已取得可复核的开发版进展：F3 隔离 Qlib 运行路径、日预测核心、F4 评估服务以及 F5 页面/API 路径已进入 `E:\lumo-trade` 开发树，相关定向测试均有通过记录。**C6 整体仍未验收，预测效果仍为 `not_confirmed`。**本报告中的通过结果证明的是代码合同、接口与隔离运行链路，不代表真实市场预测准确，也不构成买卖或交易能力。

产品范围仍按用户要求限定为候选研判、预测展示和前瞻评估；不包含量化交易、组合生成或下单。

## 对项目的实际价值

1. **候选查询能留下可追溯证据**：为“随查随存”提供不可变快照、完整分母和哈希基础；页面展示截断不应缩小归档口径。
2. **预测输入与结果合同更清楚**：日频预览/正式归档、目标期限、Kronos 服务端模型身份和可信数据解析器之间形成分层；证据缺失时正式路径 fail-closed。
3. **历史评估能保持诚实分母**：账户归档评估按全部请求快照统计，区分未成熟标签与可评分标签；归档诊断不会自动升级为预测效果验收。
4. **页面到服务的链路可测**：研究页、报价时间展示、登录账户隔离、API 和浏览器操作都有本地合成回归覆盖。

## 已完成并合并到开发树

- **F3 隔离 Qlib runner**：Linux Docker 离线 runner、Qlib 0.9.7 LightGBM API 冒烟及数据检查代码已进入开发树。AlphaDojo R03 对 32 个确定性选取的标的跑出 2,839 个预测键；运行报告标明这是 `lgbmodel_dataset_api_smoke_without_native_provider`，没有使用原生 Qlib provider，数据许可为 `not_confirmed`、PIT 资格 `not_proven`。因此只接受隔离模型 API/管线冒烟，不接受真实数据准入或效果结论。
- **P3 日预测基础**：目标合同、日预测服务、Kronos 适配、P3 适配器及不可变快照仓库迁入开发树。
- **F4/F5 服务层**：正式预测应用服务、只读预览、账户归档评估和可信证据解析器迁入开发树。缺可信行情解析器时保持 fail-closed。
- **F5 页面/API**：研究页、日预测 UI、账户归档评估 API 已接线；修复了旧评估器与新仓库 schema 不匹配导致的 409，并为账户范围的评估响应设置 `Cache-Control: no-store`。
- **报价时间显示**：页面优先展示服务端接收时间，避免嵌套供应商时间覆盖服务端时间。

详细范围、每项源文件 hash 和历史失败记录见 [C6 开发合并台账](C6_DEV_MERGE_LOG_20261105.md)。

## 验收证据

| 验证项 | 结果 | 边界 |
|---|---:|---|
| 2026-11-04 C6 聚焦回归 | Python 288 passed、0 skipped、10 subtests passed；Node 22/22 | 聚焦回归，不是全仓测试；不证明数据权利或预测效果 |
| P3 服务/仓库/适配器 | 105 passed、0 failed、0 skipped | 本地确定性输入 |
| F4/F5 服务链与认证集成 | 143 passed、0 failed、0 skipped、2 subtests passed | 使用隔离/合成账户和测试输入 |
| 研究页日预测 UI | Node 10/10 | UI 合同测试 |
| 报价时间 UI | Node 4/4 | 包含服务端与嵌套时间冲突场景 |
| Chromium 页面流程 | 9/9；12 个 fixture 请求、0 个非 fixture 请求、0 页面错误 | 使用本机 Chrome 与拦截的合成 API，不连模型/供应商、不写归档 |
| Robyn 日预测/C6 路由专项 | 7 passed、0 failed | 29 项非专项测试被排除 |
| Robyn API 全文件 | 36 passed、0 failed、0 skipped | 完整 `tests/test_robyn_app.py` 文件回归 |
| F3 AlphaDojo Qlib R03 | Qlib 0.9.7 执行 fit/predict；输出 2,839 个预测键 | 只证明隔离 API smoke；不证明 native provider、PIT 或效果 |

各套件覆盖范围有交叠，**不得把表中数字相加当作唯一用例总数**。首次失败和中断尝试均保留在日志中；最终通过结果没有覆盖历史失败。

## 尚未完成的验收门

1. **F3 数据准入**：需核验数据许可/使用权、证券身份及历史点时股票池、交易日历、停复牌/退市、公司行动与复权方式、来源发布时间和知识时间。AlphaDojo 样本不能替代这些证据。
2. **F4 真实前瞻效果**：需要同期生成并不可变归档的 Lumo 预测快照、完整股票/日期分母，以及按 1/2/3 个交易日成熟的可信结果标签；还需完成预注册的 252 个交易日确认期。回放、合成输出或现有小样本均不能冒充真实准确率。
3. **F5 实际运行会话**：当前覆盖为本机合成认证/浏览器/API 流程；真实部署会话与可信数据解析器接入仍需独立验收。
4. **整体 C6**：上述数据来源、同期预测与成熟标签、长期确认期及完整回归未过之前保持 `not_accepted` / `not_confirmed`。

## 关键原始证据

- AlphaDojo R03 运行结果：`E:\lumo-trade\lab_tmp\c6_public_data_intake_20261104\f3-alphadojo-runner\runs\c6-alphadojo-20261104-r03\result.json`；SHA-256 `3B24EFB08B96CF58651ABC4494A65DCEC5CCD2A06DA3A310BE7E7750BBE10685`。
- Robyn 全文件回归日志：`E:\lumo-trade\lab_tmp\c6_f5_ui_merge_20261105\pytest-robyn-app-full-r02.log`；SHA-256 `DD28FD6DFF094193EEAC3A6EDF53D9BA04375C1FECE6851AC417AAAD8DF675E2`。
- C6 合并台账：`E:\lumo-trade\docs\research\c6\C6_DEV_MERGE_LOG_20261105.md`。
- 先前缺口报告：`E:\lumo-trade\docs\research\c6\C6_RESULTS_AND_ACCEPTANCE_GAPS_20261104.md`。

## 2026-11-05 更新：F4/F5 修复后的 C6 全量回归

为核验开发树当前 P3 归档格式与 F4/F5 评估器的兼容性，修正了 F5 评估器对物理归档目录键、预测快照字段和标签来源字段的读取，并将 F4 P3 回放测试夹具改为当前日线输入合同。旧格式导致的失败轮次保留，未改小测试分母。

| 范围 | 最终结果 |
|---|---:|
| C6 Python 回归 | 42 个测试文件；425 passed、3 skipped、0 failed、10 subtests passed |
| C6 UI 合约 | 3 个 Node 脚本全部 exit 0；共 23 个场景（9 + 10 + 4） |
| 总体进程 | exit 0；2026-11-05 04:58:01 +08:00 完成 |

最终运行目录：`E:\lumo-trade\lab_tmp\c6_final_regression_20261105\run-06`。关键证据：

- 冻结 manifest SHA-256：`cf279f5e160f80b7b0e516b3d1604d964d002be2494d1778a92809ee1feb0d2b`
- pytest 日志 SHA-256：`489750fc622cbb64d28eae929a217b9da1ce6ca7c997f015017c2d03e789b8f1`
- JUnit XML SHA-256：`f6e8aad25a5ac7379df844720d89ed7386b8dd95d36f50b91d7be211363ca6a3`
- 机器结果 JSON SHA-256：`432ab6aed63f58d1233e4dda2b0f6d280e1316cf4f51f857b6036cabce65f3d5`
- Node 场景日志分别位于同一目录的 `test_c6_candidate_pool_ui.log`、`test_c6_daily_forecast_ui.log`、`test_c6_quote_snapshot_ui.log`。

这轮验收只说明当前开发树通过了所列本地确定性回归；3 个跳过项仍计入原始分母，不能解释成通过。它不证明 Qlib 原生 provider 的真实数据运行、数据许可/PIT 来源、真实账户部署行为或预测准确率。F4 效果继续为 `not_confirmed`，整体 C6 仍为 `not_accepted`；外部数据证据、同步预测快照和成熟标签、252 个交易日确认期等验收门未关闭。历史失败记录继续保留。


## 2026-11-05 更新：冻结输入文件已补到隔离工作目录

原冻结 runner 指定的 `ashare_pit.duckdb` 不在工作目录；在开发目录发现同名文件后，按 SHA-256 核对为 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`，大小 1,001,402,368 bytes，并复制到：

`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working\lab_tmp\c6_public_data_intake_20261104\ashare_pit.duckdb`

复制后哈希复核一致。已尝试交给宰相会话继续只读核对 manifest、sidecar、数据库 schema 与 frozen runner，但该会话当前为 `idle` 且目标已 `paused`，并明确表示不会从跨会话消息恢复工作。因此目前**没有人在该会话执行数据核验或 runner**。本次只完成文件归位和哈希复核，尚未运行该 runner；也不代表许可、PIT 来源质量或 F4 效果通过。若要由宰相继续，用户需在宰相会话直接发出恢复指令；之后仍须确认旧审批有效或取得新的单次审批。

## 2026-11-05 F3 data-source recheck

The pinned FREE_DATA_v0 DuckDB bytes are present in the isolated work root and match the publisher's SHA-256. A catalog-only, read-only schema check (DuckDB 2.0.0, one thread, 256 MiB cap) confirmed the expected seven tables and showed that the core schema lacks explicit knowledge-time, per-date PIT membership, and corporate-action announcement timestamps. This improves the data intake evidence but does not close the F3 source gate: source-use rights remain `not_confirmed` and PIT eligibility remains `not_proven`. The dataset also cannot provide missing contemporaneous Lumo forecasts, so F4 remains `not_confirmed`. Details and the machine-readable record are in [the F3 source audit](C6_F3_PUBLIC_DATA_LICENSE_AND_EVIDENCE_AUDIT_20261104.md) and `lab_tmp/c6_final_regression_20261105/data-source-recheck-20261105.json`.
### F3 upstream terms check

I also reviewed the public BaoStock API documentation. The reviewed pages document data endpoints and fields but do not establish a reuse/redistribution grant for this bundled historical copy. This is a documentation gap, not a conclusion that permission is prohibited. The evidence gate remains open; see the dated official-source review in the F3 audit.

## 2026-11-05 update: Chancellor handoff status

A C6 takeover request was sent to the Codex conversation titled `宰相` (thread `01a17dc0-0346-7541-8fcf-8df100fc2020`). The thread was still idle/paused and explicitly declined to resume because the user had previously paused work in that conversation. No C6 code, data, tests, or runner were changed or started by that handoff. Therefore the earlier statement that the Chancellor conversation was actively processing C6 was incorrect. C6 remains open; this session continues the local review. To resume work in that separate conversation, the user must directly send the resume instruction there.

## 2026-11-05 final update: F4 evidence fail-closed guard and current full regression

### F4 archive scoring hardening

Source review found a fail-open case: an archive entry could be counted as scored even when its input-evidence reference or point-in-time timestamps were absent or malformed. The evaluator now keeps such entries in the requested denominator but marks them unscored with an evidence/timing error. It requires a source reference, timezone-aware receive/cutoff/as-of/generation timestamps, consistent cutoff and analysis times, six valid SHA-256 provenance fields, and matching input/anchor/last-bar dates; data received after the decision cutoff or with a future data-as-of is rejected. Regression cases cover missing references, missing receive time, cutoff mismatch, and malformed hashes.

- Targeted F4/F5 regression: **16 passed, 0 failed, 9 subtests passed**, exit 0. Run directory: `E:\lumo-trade\lab_tmp\c6_f4_input_evidence_hardening_20261105\run-02`.
- Current evaluator SHA-256: `b9305e9b299737f2ace1f5bcd6626157824d1f59f65f4f7e30ea0e382d796128`.
- Regression test SHA-256: `ace475c846d8728ce696923da3fc75b07e9bba33df58ebcbe292c856a5ad166c`.
- Targeted manifest/log/JUnit SHA-256: `43de3a5fc55619c35c93d616e1797bc56e05ecf9d9caceabd89864ae4b34d314` / `846c7a35fd89ba74d0e758a6c92ac5074239154381e23aa57356cb634f055f0b` / `e6938d34fc51a15b85a6546680ccceb0b9ab04fb55efe832d75a6d9023abe385`.

### Frozen C6 regression after the change

The prior run-06 manifest was copied forward and refreshed with current hashes for the same **42 Python test files, 3 Node scripts, and 46 implementation sources**; all 91 test/source paths are hash-locked. The final run used `.venv-intraday` with pytest 9.1.1, SciPy 1.17.1, and Robyn 0.88.0. It did not start a service, collect market data, or access production data.

| Suite | Result |
|---|---:|
| Python C6 regression | **426 passed, 3 skipped, 0 failed; 14 subtests passed** |
| Candidate-pool UI contract | **9 scenarios passed** |
| Daily-forecast UI contract | **10 scenarios passed** |
| Quote-snapshot UI contract | **4 scenarios passed** |
| Node scripts | **3/3 exit 0** |
| Overall process | **exit 0** |

The three skips are explicitly retained: `test_c6_alphadojo_parquet_audit`, `test_c6_f3_alphadojo_dataset`, and `test_c6_public_parquet_audit`. They are not counted as passes.

- Run directory: `E:\lumo-trade\lab_tmp\c6_final_regression_20261105\run-10\full-regression`.
- Frozen manifest SHA-256: `8db4bd99a27eb51620af2ff189a25667de43c02645ce515ad70d9cfca74df746`.
- Pytest log SHA-256: `f7b1e5677a0f90dd62cd904589a4c44ba284181dd3e4ad3cccd35d0c50263c52`.
- JUnit XML SHA-256: `d72b44fd76bd9bc8f556d26dfcac546232f35961eb075162c05078a6d02690e1`.
- Machine execution record SHA-256: `f05439f6da77a57661a842b2c53404936bb98f1c85ca5ce58b87c7de043084a3`.

Earlier environment-only failures and the run-09 SciPy import failures remain in their original run directories; they were not overwritten. Run-10 supersedes them for the current code snapshot.

### Outcome and remaining acceptance boundary

This closes the local deterministic regression gate for the current development snapshot and tightens F4 against scoring rows without auditable point-in-time input evidence. It does **not** accept C6 as a whole and does **not** establish forecast accuracy. F3 still lacks verified data-use rights and point-in-time universe/corporate-action provenance; F4 still lacks contemporaneous Lumo forecasts and matured outcome labels and its 252-trading-session preregistered confirmation period; the browser/API integration remains synthetic rather than a real deployed-account acceptance. Keep overall C6 `not_accepted` and forecast effect `not_confirmed` until those evidence gates are closed.

## 2026-11-05 superseding update: data-test dependencies installed; zero-skip full regression

The run-10 regression had 3 module-level skips solely because `pyarrow` and `duckdb` were absent from the isolated `.venv-intraday`. Installed the pinned test dependencies from official PyPI into that virtual environment only: `pyarrow==23.0.1`, `duckdb==2.0.0`. The install report and log are preserved under `lab_tmp/c6_final_regression_20261105/run-11/`; no project-wide or production Python environment was changed.

Re-ran the same 42 Python files, 3 Node UI scripts, and 46 implementation sources. The frozen manifest contains hashes for all 91 test/source paths.

| Suite | Result |
|---|---:|
| Python C6 regression | **434 passed, 0 skipped, 0 failed; 14 subtests passed** |
| JUnit denominator | **448 cases including subtests; 0 failures/errors/skips** |
| Candidate-pool UI | **9 scenarios passed** |
| Daily-forecast UI | **10 scenarios passed** |
| Quote-snapshot UI | **4 scenarios passed** |
| Node scripts / overall | **3/3 exit 0 / exit 0** |

Run: `E:\lumo-trade\lab_tmp\c6_final_regression_20261105\run-12\full-regression`.

- Manifest SHA-256: `9ee7df65fd5f7590eea7587846303a6186e01295dcfb5d81a4f1351b519bed55`.
- Pytest log SHA-256: `81ee5be63559a0d28c8bcc9db679622b12ea3e514d15ccc41f56817018c6d0e9`.
- JUnit XML SHA-256: `b55e0a2944a724a8675ee436cfe7b6a1570dd54f45e8b8f0b445d3a64b22d60b`.
- Execution JSON SHA-256: `eac6a3ad534e1bc875b0cfb39b8b42c43a18c02710603cfbe28ae3e573c47e74`.
- Dependency install log / pip report SHA-256: `b4bd17b587e6336c1bef2b8258a8cd6116115c918dea139de8ff336e32b9ac60` / `7544bfc2664ebfc678d43c6785eab4b31142fead4b6ec78f219cf9ca77bdf905`.

This supersedes run-10 for the current code snapshot and resolves the environment-only skips. It does not change the external acceptance boundary above: code regression is green, while source rights/PIT provenance, actual contemporaneous forecast outcomes, and the registered 252-session period remain open; C6 remains `not_accepted` and forecast effect remains `not_confirmed`.

## 2026-11-05 final no-skip regression supersedes run-10

Installed `pyarrow==23.0.1` and `duckdb==2.0.0` only in `E:\lumo-trade\.venv-intraday` from official PyPI, then repeated the frozen 42-file Python / 3-script Node regression. The lock covers 46 implementation files and 45 test files (91 hashed paths). The run performed no market collection, production access, or service startup.

- Python: **434 passed, 0 skipped, 0 failed; 14 subtests passed**. JUnit reports 448 cases including subtests, with 0 failures/errors/skips.
- Node: **3/3 scripts exit 0**, covering 23 scenarios (9 + 10 + 4).
- Run directory: `E:\lumo-trade\lab_tmp\c6_final_regression_20261105\run-12\full-regression`.
- Manifest / pytest log / JUnit / execution record SHA-256: `9ee7df65fd5f7590eea7587846303a6186e01295dcfb5d81a4f1351b519bed55` / `81ee5be63559a0d28c8bcc9db679622b12ea3e514d15ccc41f56817018c6d0e9` / `b55e0a2944a724a8675ee436cfe7b6a1570dd54f45e8b8f0b445d3a64b22d60b` / `eac6a3ad534e1bc875b0cfb39b8b42c43a18c02710603cfbe28ae3e573c47e74`.
- Dependency install log / pip report SHA-256: `b4bd17b587e6336c1bef2b8258a8cd6116115c918dea139de8ff336e32b9ac60` / `7544bfc2664ebfc678d43c6785eab4b31142fead4b6ec78f219cf9ca77bdf905`.

This supersedes run-10's three environment-only skips. The current development snapshot passes local deterministic regressions. Overall C6 remains `not_accepted`; F3 rights/PIT evidence and F4 actual synchronized forecasts, matured outcomes, and the full 252-session confirmation period remain outstanding, so forecast effect remains `not_confirmed`.

## 2026-11-05 prospective timestamp integrity fix and regression

A source audit found that the formal daily forecast application passed `decision_cutoff` directly as `generated_at`, backdating the output timestamp to the input boundary even though inference happened afterward. The application now captures timezone-aware generation-start and generation-completion timestamps separately from the signed input cutoff. The final immutable snapshot records completion time; if the host clock is naive, moves backward, the completion is not strictly after cutoff, or the three target sessions are no longer future sessions at completion, the forecast is not archived. The evaluator now also rejects equality (`generated_at == decision_cutoff`) as insufficient temporal ordering. Added regression assertions for completion-after-cutoff and an equality rejection; no test denominator was reduced.

- Targeted application/evaluator tests: **23 passed, 10 subtests passed**, exit 0. Run: `E:\lumo-trade\lab_tmp\c6_generation_timestamp_fix_20261105\run-01`.
- Current application service SHA-256: `7916648769b8ecd69217a1fecce1037b909bd82ed857c2d5953c8cd0bf1a626e`.
- Current F4 evaluator SHA-256: `67bbd1957937f308bcfb6a298b192d9d8a9f9542ecccb5a56da8b8ea12214636`.
- Updated application/evaluator test SHA-256: `4e83c448df928332d91be57d0eed08dca23c938987ef411ee2823621f39a1aa1` / `4c3d45575d140c48d43cd429618bb0aa15c30bbcd9bd733925fd82eb7a67d370`.

The post-fix full regression used the current 42 Python test files, 3 Node UI scripts, and 46 implementation sources, with hashes for all 91 test/source paths. Python: **434 passed, 0 skipped, 0 failed, 15 subtests passed** (JUnit: 449 total, 0 failures/errors/skips). Node: **23/23 scenarios passed**; all scripts and the combined run exited 0. Run: `E:\lumo-trade\lab_tmp\c6_final_regression_20261105\run-13\full-regression`.

- Manifest / pytest log / JUnit / execution JSON SHA-256: `5017a8a8c040e754b3ce80d4312839051ffc16b0b8d4d258a1163114d87f2105` / `84a13d5e9e234b792b1b7263bd12068a630afd27f6224bef54f79810c3755efb` / `497e043307c9c52dc0acb8c8475834021f2c0af3f873809a44f7ce1ca1a05b3a` / `a0efc77fe462b8b93d3cb6429d68d619a13d4b52a421d5cc98b126c34294a220`.

A read-only count of the development workspace SQLite found 0 rows in its three forecast/candidate snapshot tables. The filesystem search found only isolated route-smoke forecast archives, not production/account data. Per-user archive roots were not inspected. Therefore no real prospective forecast cohort is evidenced by this check, and the 252-session confirmation period is still not underway/proven. This change repairs timestamp honesty for future runs; it does not create real prediction samples or close F3 provenance/rights gates. Overall C6 remains `not_accepted` and real forecast effect remains `not_confirmed`.

## 2026-11-05 prospective archive start preflight

Read-only source inspection confirmed that `webui/robyn_app.py` already lazily calls `configured_daily_evidence_resolver()` when no test/application resolver is injected. The route wiring is present; the blocker is not a missing API connection. The resolver is Linux-only and only activates when the administrator-protected files exist at `/etc/lumo/c6/daily-evidence/approved-signer.sha256`, `approved-signer.pem`, `source-bundle.json`, and `source-bundle.sig`; each request still verifies ownership, permissions, signer pin, signature, expiry, scope, calendar and source contract.

A fresh read-only query against the **development** `data/lumo_data.sqlite` found 0 rows in `intraday_forecast_snapshot`, `multi_day_decision_snapshot`, and `hot_sector_snapshot`. This does not establish that every account-scoped JSON archive is empty; those per-user roots were not inspected. No service was started and no test was run in this preflight. Therefore there is no current development-DB prospective cohort evidenced here. Before the 252-session clock can be claimed as started, the Linux evidence bundle must be provisioned from a source approved for this project, and real forecast snapshots must be appended with the complete preregistered slot denominator. Until then keep F3 source acceptance `not_accepted`, F4 effect `not_confirmed`, and overall C6 `not_accepted`.

## 2026-11-05 F4 data-package preflight and streamed JSON strictness

Added a read-only CLI for validating the prospective dataset manifest and ordered JSONL denominator: `scripts/research_c6_prospective_dataset_preflight.py`. It streams rows, verifies source hashes remain stable during validation, rejects links/reparse points and malformed ambiguous JSON, and never upgrades status beyond `not_accepted` / `not_confirmed`. Final focused contract/CLI regression: 36 passed, 0 failed; log SHA-256 `966F14E523C48EE3B874196CA85278B3F23809277AE5EEC0DB4E881128195147`. Full details and source hashes: [F4 dataset preflight CLI report](C6_F4_DATASET_PREFLIGHT_CLI_20261105.md).

This makes future F4 evidence intake executable but does not supply or admit real data, generate contemporaneous forecasts, or begin the 252-session confirmation period. F3 source rights/PIT provenance and F4 real-effect evidence remain open; overall C6 remains `not_accepted` and effect remains `not_confirmed`.

## 2026-11-05 Qlib dependency/image and native provider smoke

The isolated Linux Qlib image already had the required packages, so no duplicate installation or host-environment change was made. Python 3.10.22 / pyqlib 0.9.7 / LightGBM 4.7.0 / MLflow 3.12.0 / NumPy 2.2.6 / pandas 2.3.3 were verified in image sha256:6d92ddeabd3c46d1d6fa4e7c549a70bfdd1aedb866d8c165e8304fb8c374cab1.

A public Qlib community archive (release tag 2026-11-04) was downloaded and matched its manifest SHA-256. Its tar contents passed a streaming safety scan and were extracted into an isolated lab_tmp directory using 1 MiB buffers. With a read-only data mount, no network, non-root UID, and 2 GiB memory limit, native Qlib provider initialization/readback passed for four sessions × four securities (16 rows, 32 non-null $close/$volume cells). Evidence and exact hashes are recorded in docs/research/c6/C6_F3_QLIB_NATIVE_PROVIDER_SMOKE_20261105.md.

This is a dependency/provider integration smoke only; it does not establish source rights, historical PIT eligibility, forecast effectiveness, or C6 acceptance. F3 source/data acceptance remains not_accepted; F4 effect remains not_confirmed.

## 2026-11-05 repeatable Qlib TAR.GZ preflight

Added `research/c6_qlib_tar_audit.py` and a CLI for bounded, non-extracting TAR.GZ verification. The isolated 2026-11-04 community package was checked against its manifest: structural status `consistent`, 67,926 entries, 731,885,763 uncompressed bytes, 6,174 instrument intervals, calendar through 2026-11-04, and matching `close`/`volume` files for all 6,174 instruments. The 9 focused security/contract tests pass. Detailed receipt, source hashes, and retained first failed test iteration are in [the F3 TAR streaming audit](C6_F3_QLIB_TAR_STREAM_AUDIT_20261105.md).

This closes a reproducible local archive-layout preflight only. The tool deliberately emits `not_accepted` / `not_confirmed`; public package hash and structural consistency do not establish project data rights or historical PIT provenance. This new auditor still needs separate independent review. F3 source acceptance, F4 real-effect confirmation, and overall C6 acceptance remain open.

## 2026-11-05 Qlib TAR.GZ preflight — v2 correction

Version 2 now checks the publisher manifest's pinned Qlib commit, exact release tag when supplied, required calendar/index files, target and future-calendar boundaries, and instrument end dates. It accepts the upstream `SHT00018` symbol format, and reports symbols present in `csi300.txt` but absent from `all.txt` as a coverage discrepancy rather than a fatal format error. The superseded v1 receipt's `consistent` result was too broad because it omitted these manifest and index checks.

The current real-package receipt is `lab_tmp/c6_public_data_intake_20261105/qlib_bin_2026-11-04/qlib-bin-tar-structural-audit-r08.json`. It contains 0 validation errors and one coverage discrepancy: `SHT00018` is in `csi300.txt` but not `all.txt`. The CLI exits 3 for this disclosed discrepancy, so this run is **not a clean pass**. The unchanged source/rights/PIT/effect statuses remain `not_accepted` / `not_confirmed` / `not_proven`.

The updated focused suite passed **16/16**; log SHA-256 `6142074183c9eb637ad5acf1de695d92493dff56a40182bd46d9099b3c2a133c`. Updated module, CLI, and test hashes are recorded in [the detailed TAR audit report](C6_F3_QLIB_TAR_STREAM_AUDIT_20261105.md). First failed runs and all intermediate receipts remain in `lab_tmp`; they have not been deleted or overwritten.

## 2026-11-05 full C6 regression including Qlib TAR auditor v2

The frozen run `c6-final-regression-run-16-qlib-tar-audit-v2-tests-path-fix` completed with Python exit code 0: **43 Python test files, 452 passed, 15 subtests passed, 0 failures/errors/skips** (467 JUnit testcase records). The three browser-contract Node scripts exited 0 with **23 scenarios total** (candidate pool 9, daily forecast 10, quote snapshot 4). The run manifest pins 48 implementation files and 94 source/test hashes; an independent comparison against the current workspace found **0 missing or changed files**.

Evidence is retained under `lab_tmp/c6_final_regression_20261105/run-16/full-regression/`. Manifest SHA-256: `6e5b43ce5b80bffddbb17802ec932b1526187c385972f0684d805fc325076e24`; execution record: `2674497fd0dadc1f5a966c2e23f5b1bb334a66c39681c0a98b8d3571d0da0efc`; pytest log: `62093431b6d60199a881309c453ec0a0b52e20d3a452af374a6251fbc53635ac`; JUnit XML: `12f06362578e3554e0c6a0c32e25548d78fcdc027acb3c0a58b589de70102276`.

This is a source-pinned code regression, not a clean F3 data acceptance: the current public Qlib archive audit still reports one index-membership discrepancy (`SHT00018` is in `csi300.txt` but absent from `all.txt`) and exits 3. Source rights and point-in-time eligibility remain unproven; real prospective Lumo forecast effect remains `not_confirmed`, and the 252-session confirmation clock has not been evidenced as started. Overall C6 remains `not_accepted`.

## 2026-11-05 Qlib index-discrepancy follow-up

An evidence follow-up found that `SHT00018` is consistent with the old `T00018` ticker for 上港集箱, a predecessor involved in the 2006 1:4.5 share-exchange merger into the Shanghai International Port Group successor. The archive retains the old security in CSI300 membership through 2007-01-03 but supplies no `SHT00018` feature series; successor `SH600018` features begin 2006-10-26. This is a corporate-action lineage/coverage gap, not a safe string-normalization opportunity. The cross-check and direct references are recorded in [the F3 discrepancy review](C6_F3_QLIB_INDEX_DISCREPANCY_REVIEW_20261105.md). The v2 alert and exit code 3 remain correct until the source provides predecessor prices and a verifiable mapping, or the project explicitly scopes out the affected dates. No archive contents or prior receipts were changed.

## 2026-11-05 Qlib TAR path-type collision fix and run-17 regression

The bounded TAR auditor now detects a regular-file member used as another member's parent, in either archive order; it also applies bounded path length/depth and aggregate-prefix limits. Focused suite: **20 passed, 0 failed**. The full source-pinned regression completed: **43 Python test files, 456 passed, 15 passing subtests, 0 failures/errors/skips; 3 Node scripts / 23 UI scenarios passed; 94 hashed paths, zero post-run drift**. Manifest SHA-256 `488a110de72b4be7065f6f5bdac630a4f722e9b5e066b588b6014ec48927ae5a`; execution SHA-256 `617e49a672577519045a6ceb5e7000efa2c62f52e19bb44db3d4b8080ad53875`. Details, source hashes, retained before copies, and log/JUnit hashes: [F3 TAR path-collision fix report](C6_F3_QLIB_TAR_PREFIX_COLLISION_FIX_20261105.md).

The read-only r09 scan of the unchanged real archive reports zero structural validation errors but still exits 3 with the known `SHT00018` index-member coverage discrepancy. Source rights and PIT remain unproven; forecast effect remains `not_confirmed`; independent review of this revision remains open. This hardening does not change F3 or overall C6 acceptance: both remain `not_accepted`.

## 2026-11-05 BaoStock 100-security sample cross-audit

The existing 100-code BaoStock sample passed local receipt/hash/schema, duplicate-key, positive-value and cross-table checks. It contains 47,439 daily-bar rows across 485 observed sessions; per-code bar history ranges 55–485 rows and 5 codes have fewer rows than the observed session set. Factor/dividend join reports 11 factor dates without dividend rows (no rows were removed or inferred). This is an isolated data-integrity result only. The sample is survivorship-conditioned from the 2026-10-30 snapshot; provider knowledge-time history and data-use rights remain unproven, so F3 stays `not_accepted`, F4 `not_confirmed`, and no accuracy figure is claimed. Exact manifest/receipt hashes and limitations: [BaoStock cross-audit report](C6_F3_BAOSTOCK_RANDOM100_CROSS_AUDIT_20261105.md). Audit receipt SHA-256 `2f50942c326e4dd18547100b4b9e814461e6930393af038084b48f5622400607`.

## 2026-11-05 BaoStock API reference correction

Updated the collector and README to use the current official BaoStock API-guide URL: `https://www.baostock.com/mainContent?file=pythonAPI.md`; the old GitHub `docs/pythonAPI.md` reference was stale. Added a static contract test. Focused intake suite: **21 passed, 0 failed**, run `lab_tmp/c6_baostock_docref_fix_20261105/run-01`; pytest log SHA-256 `E9C7043FA80F5A071539DD5CDF9CD53E7685BC0B5C3546EE539B48DAFEE70AC7`.

- Collector SHA-256: `80A88C4D9D592059D91BE5D2BCD7BA3DF45A3B81E1F086ECB2B19A4E64B00300`.
- Receipt-lineage test SHA-256: `22FCA28D2601F09E4BE951769659EC28E3B5680959A7B66AE71D2405C0F471A5`.
- README SHA-256: `AF0184E55D2BF6CE8C3DC461055AFB839A3EACBCCB40C52D777C80C55570D65E`.

This changes no historical data receipt and does not satisfy provider-rights or point-in-time provenance gates. A future execution approval pinned to the prior collector source hash must be regenerated.

## 2026-11-05 current-source full regression — run-17

Revalidated the full C6 Python/Node source set after discovering that the prior run-16 manifest was stale for the two Qlib TAR auditor files. The rerun covered 43 Python test files and all 3 Node UI contract scripts, pinning **94 current source/test hashes**. Result: **456 passed, 15 subtests passed, 0 failures/errors/skips**; Node: **23/23 scenarios passed**. Hash comparison after the run: 0 drift and 0 missing paths. The raw run-17 JUnit XML contains 456 testcase elements; an earlier 471-case statement incorrectly added the 15 subtests to the XML count and is superseded by this raw-file check and run-19.

- Run: `lab_tmp/c6_final_regression_20261105/run-17/full-regression/`.
- Manifest / execution JSON SHA-256: `6eb73cd7235a61cab4d675704c7ec3ff987058157395cb01393feb6ff78af2d4` / `376739b78fb507fb66d99ec9be67d454b7ac36ae22eb85c0cf1c5ce6ded75d0c`.
- Pytest log / JUnit SHA-256: `91040de900e19f87ef99077b9091a4be1f79fe6f9197d0465beb2c000da80032` / `4fef5000746051a3e57d6d23f9dc1b502bc28b6805d7e0989861b8bd3d3b3600`.

This is a current-source code/contract regression only. F3 source rights/PIT remain unaccepted, no qualifying contemporaneous Lumo cohort is evidenced, and the 252-session effect confirmation remains not started/proven. Overall C6 remains `not_accepted`; effect remains `not_confirmed`. A concise five-requirement gate map is in `C6_CURRENT_CHECKPOINT_20261105.md`.

## 2026-11-05 BaoStock / AlphaDojo close-overlap diagnostic

Added a bounded Arrow-batch audit and compared two already-downloaded, hash-pinned public samples without selecting either as canonical. All 100 sampled symbols had AlphaDojo daily rows; 43,407 exact symbol/date keys overlapped, with 3,975 BaoStock active keys lacking an exact AlphaDojo match and no duplicate matched AlphaDojo keys. Raw-close median absolute relative error was 0.4698%, but p95 was 29.5654% and maximum 56.7269%; only 36,743/43,407 were within 5%. Dividing or multiplying AlphaDojo `close` by `adj_factor_cum` was substantially worse, so adjustment semantics remain unresolved.

The scanner used 32,768-row Arrow batches and completed in 4 seconds; it did not materialize the full 333 MB Parquet in memory. Script SHA-256 `EB2D5685AFB4C7D7546BEB2CE988D53BCD63D1D3F02E560D4D7AFEBC5D061D6C`; r02 aggregate receipt SHA-256 `C8A1F1040497B00BD8BC4426A9CB26315E458C871BEE5810EFE5ACBB528423B2`; log SHA-256 `125850EE6631F70DC6F293F593F494F40B211CA2E121838FA06809A6155489C5`. r01 was retained; its matched-session field was mislabeled and r02 separates the two session counts. The detailed report records the correction and initial shell preflight error.

This is reconciliation evidence only. It establishes neither provider rights, PIT lineage, nor forecast performance. F3 stays `not_accepted`; F4 effect stays `not_confirmed`; no public feed was admitted to product scoring.

### r05 daily-movement and source-independence follow-up

Extended the same bounded 32,768-row Arrow scan with adjacent-common-date close-return comparison and per-security close-ratio stability. Of 43,294 adjacent-date pairs, median absolute return difference was 0 pp, p95 `2.22e-14` pp, and sign agreement 99.889%; 49/100 sample securities had a within-1% p95 variation in the per-security AlphaDojo/BaoStock close ratio. The stored `change_p` / `pctChg` fields were also nearly identical on most of 43,407 keys, with a large maximum outlier. Because the two feeds' provider independence and field semantics are unknown, these similarities are a warning against calling the cross-check independent; they do not validate either feed. The price-level tail, unmatched dates, rights/PIT/knowledge-time and event coverage remain unresolved. AlphaDojo's current card declares `apache-2.0` and now displays approximately 9.41M rows through 2026-11-04, but the upstream provider remains unnamed. No source admitted; F3 `not_accepted`, F4 `not_confirmed`.

Final audit r05: script SHA-256 `3B07FB2508B2A19AE4FCF2268E890A05CA9F7FD06E2094E10B6D49252871D6E0`; receipt SHA-256 `90A3AF2F6FA46DA23EADC773F801CB6524BE0A1D59DC21C2BB6A26E092D128D9`; log SHA-256 `7B1F2FDD5DE176BE6A996D4EF823BBB378E6B55A7EE96CB8AFCBD02838916868`. See `C6_F3_BAOSTOCK_ALPHADOJO_OVERLAP_AUDIT_20261105.md` and the current [AlphaDojo dataset card](https://huggingface.co/datasets/AlphaDojo/dojo_stock_kline).

## 2026-11-05 C6 focused Chromium visual/interaction smoke

The Playwright Chromium/Robyn TestClient smoke passed 12 API route requests, desktop/mobile layout assertions, account-scoped evaluation flow, quote/input separation, fail-closed formal-run behavior, and logout. It ran with synthetic fixtures; all page requests were intercepted and the Python process made zero non-loopback socket attempts. A first mobile measurement found the chart grid forced C6 controls to 533 px at a 390 px viewport; the template grid now constrains the track and children, yielding 306 px controls with no document overflow. The final screenshot run is `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-135555/`; final log is `run-final-20261105-135555.log` (SHA-256 `D4A7C9DDA808278CE6CD9933E6F824514D6E2CF3FDF76C8943A463CAB793DDC3`). Result JSON SHA-256 `EA30AAAB812610520B07A46F2C9937AF048EB27276D2A18FF23331B58D52B0FC`. The failed 533 px run `135016` and intermediates remain preserved. Full details and current source/screenshot hashes: `C6_DAILY_FORECAST_VISUAL_REVIEW_20261105.md`.

This focused test does not validate the user's existing Chrome tab, deployed browser/gateway/auth session, real model output, trusted market-data lineage, or forecast effect. Run-17 predates this visual patch; the subsequent run-19 full regression includes the changed template, browser harness, icon, and updated option-copy assertion. C6 remains `not_accepted`; forecast effect remains `not_confirmed`.

## 2026-11-05 current-source full regression after visual fix — run-19

Run-19 rebuilt the source-pinned manifest after the mobile CSS fix, browser-harness local-icon correction, and a stale exact-copy assertion correction in `tests/test_robyn_app.py`. Run-18's full regression is retained with its single stale-copy assertion failure; the corrected assertion passed a focused 1/1 run before this full rerun.

- Run: `lab_tmp/c6_final_regression_20261105/run-19/full-regression/`.
- 43 Python test files: **456 passed, 15 pytest subtests, 0 failures/errors/skips**; duration 268.09 seconds.
- Raw JUnit: **456 testcase elements**, 0 failures/errors/skips; subtests are reported separately.
- 3 Node scripts: **23 scenarios passed**.
- Frozen source/test manifest: **96 paths**, 0 missing, 0 post-run drift. Manifest SHA-256 `590a6d11e083405861837df0993fd43045aec1701c6b58cf0f2930c374d4f0b6`; execution JSON SHA-256 `1d45f6f094d26aa2c00eefd734f4317092a0ef1dcc5a17bd97facf659df6e057`.
- Pytest/JUnit SHA-256: `159934f8b419a9e7b87606bf9ce823fb2f7437adfeee32771b0f201becda7c85` / `e8a40c7fcf23152ed9a70ff9c364504f4c5c878373de965473f0a14fc5fa9db8`.
- Environment boundary: no production data access, live-service start, or market collection. The isolated browser smoke intercepted page requests and recorded zero non-loopback Python socket attempts.

This is the latest full deterministic code/UI-contract regression, not acceptance of real market-data lineage, deployed authenticated Chrome/browser behavior, real model output, or prospective forecast effectiveness. C6 remains `not_accepted`; effect remains `not_confirmed`.
