# 盘中预测服务确认性准入 R5

日期：2026-10-22（Asia/Shanghai）  
范围：隔离副本 `E:\lumo-trade-lab-20261022`；只改 journal/provenance、预测服务的 receipt 来源元数据、复盘路由/监控器的 bar provenance 附加与隔离测试。未读取或修改生产目录、生产数据库及服务；未访问网络或使用真实数据。

## 裁定

确认了一个**成绩口径门控缺口**，但这不是模型预测错误的证据：旧 `review_day()` 在目标价格存在时，直接增加 `scored` / `probability_n` 并写入 `matured`，没有要求预测输入来源、历史接收时刻、bar 时间戳口径或快照哈希充分。隔离重放中，源未知、`received_at` 为空的预测仍进入观察方向分母和概率 Brier 分母。

补丁保留这些可观察到目标价的统计，明确标为 `diagnostic_only`，并另设 `confirmatory` 成绩分母与逐项拒绝原因。没有来源时间语义的注册来源不会通过确认性准入。目前合法来源时间口径注册表为空，所以本轮真实服务记录的确认性成绩仍为 0；不会把这个工程准入改善写成预测准确率提升。当前结论为：**隔离环境下新增 9 项元数据回归通过；真实供应方来源注册、服务/HTTP 整体联调和市场效果仍待验证**。本报告末尾记录本次运行。

## 调用链核查

1. `webui/robyn_app.py` 的复盘接口读取冻结预测，再调用 `_get_stock_kline_payload()` 获取后续 5 分钟 K 线，仅附加 `_data_source` 和 `_received_at`，然后调用 `intraday_forecast_journal.review_day()`。
2. `review_day()` 对缺失的目标 K 线使用完整性水位门；但目标价存在时，原实现只验证快照早于目标，随后直接累计 `scored`、价格误差、Brier、区间覆盖，并写入 `maturity_state="matured"`。
3. 旧汇总只有一套成绩字段；当前页面把这套字段显示为日复盘统计。没有另一个 Python 下游再对来源/历史接收/时间语义做确认性过滤。因此这里是确认性分母缺位，而非证明实际市场预测错误。
4. `intraday_data_provenance.py` 的完整性水位来源注册表为空；完整性水位只决定“目标 bar 缺失”能否被确认，并未覆盖“目标 bar 存在但来源不可审计”的场景。

页面消费者仍使用原有汇总观察字段。本补丁在响应中添加 `metric_scope="diagnostic_only"`、独立 `confirmatory` 汇总以及说明文字，避免把观察数直接解释为验收成绩。生产页面尚未单独排版展示确认性字段；生产未改动。

## 最小改动

- `webui/services/intraday_forecast_journal.py`
  - 新快照没有明确 `received_at` 时保存 `NULL`，不再用写库时刻填成接收时间。
  - 目标价、方向、概率、区间的原观察统计继续保留；汇总明示为诊断口径。
  - 每条已观察目标增加 `confirmatory_admission` 状态及原因；确认性汇总只统计准入通过记录。
  - 核验预测目标时钟与固定交易槽位一致，并保留原预测/目标不可变语义。
- `webui/services/intraday_data_provenance.py`
  - 增加来源级 bar 时间戳语义注册表，默认空；只有已登记为 bar end 的来源才可能进入确认性分母。
  - 确认性门检查来源、bar 时间口径、目标时间映射、明确来源的预测 receipt 不晚于 as-of、输入至少观测到锚点、目标 bar 在收盘后收到、检查截止时间及输入/特征/模型哈希。
  - 不推断、回填或修改旧记录的历史 receipt。
- 后续 R5 元数据补丁（当前尚未测试）
  - `intraday_prediction_service.py` 将 receipt 分类为 `source_reported`、`collection_event`、`local_fallback` 或 `unknown`，同时保留兼容字段的时间字符串；快照 JSON 和数据审计输出记录 origin。复盘准入允许带明示 origin 的同秒 receipt，拒绝 fallback 或未知来源。
  - 复盘路由和监控器把采集事件时间来源及 bar 时间戳口径附到实际 K 线上；journal 保存已评分 `actual_bar` 的来源、receipt 与时间口径元数据，供数据源暂时为空时重复复盘稳定复用。
  - 新增用例覆盖两次复盘、同秒但有/无来源状态、来源时间分类；这些新增用例尚未执行，不算通过。
- 原版本 `tests/test_intraday_confirmatory_admission_r5.py` 的 4 个用例：未知来源拒绝但保留诊断、充分证据正例通过、无来源标签的同秒 receipt 拒绝、缺失 receipt 保存为 NULL 且不改旧预测。该 4 passed 结果仅对应记录的旧文件哈希。

未修改 schema、共享 `conftest.py`、模型、评分阈值、UI 或生产目录。隔离监控器/复盘路由的修改只传递元数据，不改变行情数据和预测逻辑。

## 同输入基线与复测

使用同一单行内存 SQLite 冻结快照和同一目标 bar：预测锚点 `10:35`、目标 `10:40`、实际收盘价 `10.02`、锚点价 `10.00`、概率 `(down=.2, neutral=.2, up=.6)`。基线快照的来源为 `unknown`，没有 receipt 或模型/特征/输入哈希；实际 bar 也没有可核验来源/接收时间/时间口径。

| 同输入场景 | 指标域 | `scored` | 概率分母 | Brier | 确认性 `scored` | 确认性概率分母 | 裁定 |
|---|---|---:|---:|---:|---:|---:|---|
| 补丁前：目标价存在但来源/receipt/哈希缺失 | 旧唯一汇总 | 1 | 1 | 0.24 | 无独立字段 | 无独立字段 | 被混入普通 scored/Brier |
| 补丁后：同一缺证输入 | 诊断汇总 | 1 | 1 | 0.24 | 0 | 0 | 保留观察值，拒绝确认；输出逐项原因 |
| 补丁后：合成可信来源，时间口径=end，receipt/锚点/哈希齐全 | 诊断与确认性 | 1 | 1 | 0.24 | 1 | 1 | 确认性正例通过 |
| 补丁后：合成可信来源，但 forecast receipt 与 as-of 同时刻 | 诊断与确认性 | 1 | 1 | 0.24 | 0 | 0 | 拒绝，`forecast_receipt_not_proven_before_as_of` |

旧记录回归：测试预置一条已评分快照后复盘；`predictions_json`、原 `target_at`、`created_at` 与原空 `received_at` 均未被补造或改写。复盘评价 JSON 可追加当前准入诊断，不能反向给旧预测生成历史输入证据。

## 执行记录

- 唯一成功测试命令：

  ```powershell
  python -m pytest -p no:cacheprovider --basetemp "E:\lumo-trade-lab-20261022\lab_tmp\r5_intraday_admission_20261022\pytest-basetemp" tests/test_intraday_confirmatory_admission_r5.py -q
  ```

- Python：隔离工作区现有 Codex runtime Python 3.12.14；pytest 8.4.2；NumPy 2.3.4、pandas 3.0.1、SciPy 1.15.3。`PYTHONPATH` 使用工作区和现有隔离包目录；未安装依赖。
- 隔离环境：`KRONOS_USER_DIR/CONFIG_DIR/DATA_DIR/RESULTS_DIR/LOGS_DIR/MODELS_DIR/SQLITE_PATH` 全部指向 `lab_tmp/r5_intraday_admission_20261022`；内存 SQLite 用于确定性测试；`TUSHARE_TOKEN` 为空；OMP/OpenBLAS/MKL/NumExpr 线程限制为 1。
- 结果：**4 passed**（pytest 报 2.16 秒）。单 Python 测试进程；外层墙钟 4.889 秒；进程 CPU 3.203 秒；观测峰值工作集 85,950,464 字节；进程 Python 线程 1。测试结束已检查，没有遗留测试进程；**测试窗口现已释放给组领导，再由其决定是否授权一线2**。
- 运行环境排错记录：首次 runtime 缺 pytest；尝试现有 Python 3.11 venv 时，隔离 NumPy 二进制为 CPython 3.12 ABI，收集测试失败。改用现有 Python 3.12 runtime，并将现有 `target-clock-ui` pytest 工具目录加入 `PYTHONPATH` 后测试通过。没有重复空跑、联网或安装包。失败尝试均未进入测试主体。
- 日志：`lab_tmp/r5_intraday_admission_20261022/pytest_r5.stdout.log`、`pytest_r5.stderr.log`。

### 文件哈希

| 文件 | R5 开始版本 SHA-256 | R5 结束版本 SHA-256 |
|---|---|---|
| `webui/services/intraday_forecast_journal.py` | `e4a058edd2cfc8355a8e02770fbf2789235a61b407ea6b60f9c554b404d7e1a9` | `6922146d1631e1d5cc047429f6083ce6ce59f09ea104306d558c91d26342a17d` |
| `webui/services/intraday_data_provenance.py` | `b7e39ab3929cece68a17350c49f37c826afbf8fe4765bf97b3b7ea70e929b201` | `2e5e98c1260d7d0d6c8daaa1a64a40cdf375889a1dd23ce3d317bbaedbb6eac54` |
| `tests/test_intraday_confirmatory_admission_r5.py` | 新文件 | `f155ca773487d07f86c3624be99b736917cdb64b1254a35ba91116e7af4a8556` |

## 市场效果与未决限制

- 工程上改善的是记录口径隔离、确认性拒绝原因可追踪、缺失 receipt 不再由 journal 层伪造，以及有完整合成证据时不会一律拒绝。
- **没有新增任何市场数据、预测指标、准确率、收益或发布资格证据。**本测试只证明服务准入逻辑在合成数据上的行为。
- 正式来源时间口径注册表目前为空，真实适配器还不能确认性入分。R4 证据指出现有 BaoStock 时间戳边界/历史可得语义未证；这种输入必须继续被排除。
- 修订前 `intraday_prediction_service._received()` 会把当前刷新时刻作为接收时间传下，且没有记录来源标签；详见后续 R5 定向元数据补丁准备记录。
- 实际复盘 HTTP 路由没有把顶层 bar convention 显式附到每根 bar；来源级注册表可声明受信产品时间语义，但注册前不能准入。当前 K 线适配器没有完成该来源注册。
- 哈希/receipt/时间口径是工程证据门，不证明数据拥有训练/留存许可，也不证明经济预测有效。多日、未查看、来源完整的确认性样本和策略执行成本仍需独立验证。

## 初次主管补充复核（修订前静态状态）

按主管补充检查点复核 A/B/C；遵照组领导“不要再启动额外测试或采集”的指令，本节只做静态检查和报告修订，不改代码、不重跑测试：

### A. 运行器 ABI

已解除测试收集环境阻塞：本轮最终成功命令使用匹配的 Python 3.12.14 与 CPython 3.12 NumPy 扩展，得到 4 passed。先前 Python 3.11 ABI 不匹配收集错误仍保留为排错记录，不计业务测试失败。

### B. 重复复盘元数据稳定性未验（修订前）

静态代码确认 `review_day()` 首次写入 `actual_bar` 时只保留日期、OHLCV、成交量和成交额，不保留 `_data_source`、`_received_at` 或 bar 时间口径。随后若目标 bar 数据源空返回，第二次复盘优先复用已存 `actual_bar`，但该对象已经没有确认性门所需来源元数据。因而首次可信合成样本准入后，重复复盘的确认性分母可能下降、原因码改变。

这项在主管检查点中被要求增加“两次 review，第二次源空返回”的回归；本轮最终测试只覆盖单次正例、单次负例和旧预测不改写，**没有覆盖连续复盘**。未测试的稳定性不作通过声明；修复与验证需要授权在 `actual_bar` 审计字段内保存必要来源元数据，并保留源修订证据。

### C. receipt 来源状态与秒级同刻歧义未闭环（修订前）

`intraday_prediction_service._received()` 及调用点仍会把当前刷新时刻当作 `received_at` fallback，再传给 `save_snapshot()`。本轮仅修复 journal 在直接收到 `None` 时不自行回填；没有修改这个上游文件。因此，NULL 语义还未贯通真实服务入口。

当 receipt 与 as-of 同秒时，当前准入原因 `forecast_receipt_not_proven_before_as_of` 表示“在留存精度下无法证明先后顺序”，**不代表已证明其为伪造或 fallback**。秒级相等可以来自合法同刻接收；要判断是否可信，需要独立留存 receipt 来源状态（例如源显式时间、当前采集事件、本地 fallback、未知）。R5 当前数据模型/真实调用链没有该来源状态，故这项仍未闭环。需由组领导先明确是否允许只扩展 `intraday_prediction_service.py` 的来源元数据传递范围，再进行端到端验收；不应改模型或阈值。

### R5 定向元数据补丁准备（提交时状态）

按组领导授权，只在隔离副本准备最小来源元数据修订和回归用例；本节记录补丁内容，具体运行结果见后文 run02。

- `intraday_prediction_service._received_metadata()` 区分显式供应方时间、当前采集事件、本地回退和未知；模型样本状态、快照的预测 JSON 与数据审计响应带有来源标签。仍为兼容旧数据库时间列而保存的 fallback 时间会标成 `local_fallback`，不能进入确认性分母。
- `review_day()` 第一次评分时随 `actual_bar` 留存来源、receipt、来源状态和时间戳口径；第二次源返回空行时复用同一份 bar 证据。复盘路由与隔离监控采集路径只补充这些元数据。
- 准入门依据明确来源判断同秒 receipt：显式 `source_reported` / `collection_event` 且不晚于 as-of 可以通过这一项；`local_fallback` 和缺少 origin 的旧记录明确拒绝。时间相等仅在秒级留存精度下不再单独作为否决，origin 缺失仍会被拒绝。
- 新测试把原 4 个测试扩展为 9 个：补充无 origin 的同秒拒绝、明示采集事件同秒正例、本地 fallback 的预测/目标 receipt 拒绝、连续两次复盘在第二次无 bar 时来源不丢失，以及 receipt 分类边界。运行结论见后文 run02。
- 不改数据库 schema、模型、概率、阈值、方向门槛或市场数据；这是元数据门控改动，不能作为精度提升或市场效果证据。

本次测试文件 SHA-256（内容快照）：

| 文件 | SHA-256 |
|---|---|
| `webui/services/intraday_prediction_service.py` | `1624c9619a38002c77a84cbfe70b3dcab26e375e4779a2065f9216bc640cf3c9` |
| `webui/services/intraday_forecast_journal.py` | `cdb94795a3c8685cfa572c3a0230494f86240c405692d5c64b6ca456ff438a83` |
| `webui/services/intraday_data_provenance.py` | `052ea80cdbec005bc212f2ad5720e4eb0c910397cfa7a497f437546b26ecdb24` |
| `webui/robyn_app.py` | `86526fc430ef91c481fc33efa0fa4a0f6ebde43798c6aacbf107e1d5192f38ea` |
| `scripts/intraday_forecast_monitor.py` | `0b2f16b222503f4bad43a6c060bf9fe66491421a8147a89a25211e64043261db` |
| `tests/test_intraday_confirmatory_admission_r5.py` | `a83b40a332cd2d45a6b96ab9068485e7e2756faf9fcf7950f12b7656878e11d5` |

当前裁定：原版本 4 项测试记录保留；当前 9 项补充测试在 run02 执行。真实供应方时间语义、历史水位及当前空的可信来源注册表限制仍然存在。

### 当前结论

已通过的是**当前版本 9 个隔离合成用例**，覆盖 journal 重复复盘证据稳定性、receipt 来源门控和元数据分类；未覆盖真实供应方时间语义及完整 HTTP 端到端调用。确认性来源注册仍为空，当前没有市场效果提升证据。

### run02 隔离定向补测

- 运行目录：`E:\lumo-trade-lab-20261022\lab_tmp\r5_intraday_admission_20261022_run02`。
- 执行命令：`C:\Users\Admin123\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe -m pytest -p no:cacheprovider --basetemp "E:\lumo-trade-lab-20261022\lab_tmp\r5_intraday_admission_20261022_run02\pytest-basetemp" "E:\lumo-trade-lab-20261022\tests\test_intraday_confirmatory_admission_r5.py" -q`。
- 环境：隔离 Codex Python 3.12.14、pytest 8.4.2；数据库和运行目录均置于本次 run02；线程限制为 1；未安装依赖、未连接生产数据库、未获取网络行情。
- 结果：**9 passed in 1.80s，exit code 0**；标准错误为空。结束后检查无残留 Python/pytest 进程，测试窗口已释放。
- 独立记录：`manifest.json`、`pytest_r5_run02.stdout.log`、`pytest_r5_run02.stderr.log`、`exit_code.txt`。旧版 4 passed 日志未覆盖。
- 本次测试确认的是隔离合成元数据路径的预期行为，不是来源供应方认证、预测能力或投资收益验证。

R5 仍不是完整发布验收：真实 K 线 adapter 的供应方可得时间语义尚未证实、可信来源时间口径注册表为空，且本次没有验证真实 HTTP/行情适配器端到端链路。未证明市场准确率提升；未启动 R6。
