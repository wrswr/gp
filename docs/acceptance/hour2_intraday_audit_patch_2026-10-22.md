# 5分钟可审计性补丁与探索性复核（2026-10-22）

## 范围与隔离

- 仅修改 `E:\lumo-trade-lab-20261022` 实验副本；生产 `E:\lumo-trade` 代码、配置、模型和数据库均未修改。本轮没有连接或查询生产 SQLite。
- 测试数据库、临时文件、pytest 工作目录均放在 `lab_tmp`；使用隔离副本源码和现有 Python 虚拟环境执行。
- 不改模型权重、评分阈值、neutral band、方向门槛；没有训练新模型，也没有把候选方法接入正式输出。

## 本轮变更

1. `data_store/schema.py` 增加 schema migration 24，为盘中快照和样本补充 `data_source`、`received_at`、`input_sha256`、`feature_sha256`、`model_sha256`、`observed_through_at`、`watermark_state`；特征样本另存 `label_status_json` 和状态更新时间。二次复核新增 migration 25 保存 `complete_through_at` 与 `completeness_evidence`。旧记录保留 `unknown`，没有伪造历史来源。
2. `analysis/intraday_calibrated_model.py` 增加模型文件内容 SHA-256。
3. `webui/services/intraday_prediction_service.py` 对锚点以前的规范化 OHLCV 输入及特征向量做稳定 SHA-256；记录数据源、接收时间、模型文件哈希和本次观测到的最晚bar。每个期限分别记录 `pending`、`matured`、`actual_bar_missing`、`source_incomplete`、`outside_session`；旧有标签缺少来源信息时标为 `matured_legacy`，不冒认来源。
4. `webui/services/intraday_forecast_journal.py` 将审计元数据随不可变预测快照留存；复盘评价逐期限带成熟状态和实际数据水位。首次实现曾把更晚可见bar当成目标bar完整缺失的证据；复核后已纠正：只有 `complete_verified` 水位连同可审计证据及覆盖时间到达目标，才记 `actual_bar_missing`；其余缺bar情形均为 `source_incomplete`。
5. `webui/services/kline_service.py` 提供 Sina 缓存/新取、efinance回退和本地回退的来源接收时间；`webui/core.py`、`scripts/intraday_forecast_monitor.py`、`webui/robyn_app.py` 将来源元数据送到采集和复盘路径。
6. 新增候选实验预登记：[intraday_candidate_preregistration_2026-10-22.md](../research/intraday_candidate_preregistration_2026-10-22.md)。旧外部方法备忘录追加了数据包到达后的状态更正。

`observed_through_at` 只表示这次响应中看到的最晚bar；本项目当前行情源没有提供可验证的连续性承诺，正常记录为 `observed_only`。新增 `complete_through_at` 和 `completeness_evidence` 字段用于保留上游明确提供的完整性证明；缺字段、缺证据、状态不符或水位未覆盖目标时，程序强制降级并留在 `source_incomplete`。当前没有任何行情适配器提供这种证明，因此实际运行时不会把缺bar计为已确认缺失。

## 验证

- 错峰基线由组领导确认：模型13项、入场审查2项、市场迁移6项，共21项通过。
- 审计补丁初版后串行复测 `test_intraday_calibrated_model.py`、`test_intraday_entry_review_validation_gate.py`、`test_intraday_regime_transfer.py` 和 `test_kline_service.py`：**40 passed**。之后独立复核发现“较晚bar可见就判目标bar缺失”的水位语义错误；二次补丁添加显式完整水位与证据字段，并将无证明缺bar降为 `source_incomplete`。本报告最终验收以二次修复后的复测结果为准，见末尾补充记录。
- 对本轮修改的 10 个 Python 文件执行无写入的 `compile()` 语法检查，全部通过。
- 没有运行模型训练、历史扫参或生产服务。

## 已查看历史导出的探索性读数

只读使用协调线程放入 `lab_tmp` 的快照和样本 JSONL。后续组领导提供的生产库只读聚合盘点确认，这些数据来自 `E:\lumo-trade\runtime\data\lumo_data.sqlite`，并非 `E:\lumo-trade\data\lumo_data.sqlite`（其行情/日线/样本相关表为空）。运行库包含 476 条预测快照、282 条特征/标签样本，5/15/30/60分钟非空标签分别260/220/160/40条；其中443条 `evaluation_json` 和260条 `labels_json` 非空。来源时点和逐期限成熟状态未保存；运行库只有日线、没有连续5分钟 OHLCV；运行库的 `sync_log`、`trade_calendar` 均为0行，无法由库表确认行情源版本或交易日历谱系。所有导出行和已有结果此前已被查看。以下仅是描述统计，不能作为独立样本外验收或1d PIT/完整性证明：

| 周期 | 有Brier的记录 | 平均三分类Brier | 有方向判断的分母 | 方向命中率 | 点预测MAE vs 零变化基准（百分点） |
|---|---:|---:|---:|---:|---:|
| 5分钟 | 260 | 0.6242 | 0 | 不适用 | 无点误差记录 |
| 15分钟 | 220 | 0.6508 | 140 | 22.14% | 0.2643 vs 0.2338，模型更差 |
| 30分钟 | 160 | 0.6463 | 80 | 15.00% | 0.4047 vs 0.2941，模型更差 |
| 60分钟 | 40 | 0.5891 | 0 | 不适用 | 无点误差记录 |

三分类均匀概率的 Brier 基准为 0.6667，但它不是基于训练段的类别频率先验；不能替代预登记的 B1。方向覆盖有限，15/30分钟方向统计分别只有140/80条，且存在重叠时间窗；没有按日区块置信区间。来源完整性与成熟分母未知，因此这些数值不能证明未来表现，也不能据此调阈值。现有探索性结果反而提示：15/30分钟点估计在已保存样本上没有优于零变化基准，需在真正未查看且来源完整的数据上重新验证；5/60分钟当前没有可计方向命中的样本。

## 模型和旧测试的防泄漏处理

隔离模型元数据：artifact `mainboard-calibrated-forest-v2-5402190dcf`，SHA-256 `348ed327db6315352a776772b8a6d8b6cd3b3aa8290f8db99c37dc15def30856`；validation 类型为 `retrospective_chronological_and_stock_holdout`，数据来源为 BaoStock 未复权5分钟bar，评估截止 2026-10-19。训练/校准/验证/测试计数为350,400/73,000/87,600/162,000。模型说明最终门槛是在查看初始复合结果后形成，既有证据均属回顾性；10月20日以来已查看的快照也不能当盲测。原始特征集不在实验包内，旧指标不可独立复现。

## 阻塞与下一步

- **性能对比仍阻塞。** 当前只读包不足以复算连续5分钟OHLCV，也不能确证标签当时已成熟或数据源完整。固定HGB、时段先验、Logistic诊断均已预登记，但没有运行候选优劣测试。
- 下一数据包必须包含连续沪深主板1分钟或5分钟OHLCV、bar区间及 `available_at`/`received_at`、来源/修订哈希、复权口径、停牌/证券状态、点时股票池、逐期限目标bar和成熟/缺失状态、当时交易规则版本；训练/验证/确认性测试的时间边界需在读标签前冻结。
- 若不能取得合格且此前未查看的历史测试段，结论保持“样本外证据不足”；不从已查看历史继续调参，也不宣称准确率提升。

## 二次复核更正

- 修复了前述初版把 `observed_through_at >= target` 当作完整缺失证明的缺陷。仅当上游明确标记 `complete_verified`，同时携带 `complete_through_at >= target` 和非空 `completeness_evidence` 时，才允许 `actual_bar_missing`；其他缺bar统一记 `source_incomplete`，不进入任何命中率、误差或概率分母。
- `actual_bar_missing` 虽然是已确认的数据完整性事件，仍不代表模型预测失败，也不计入成熟预测分数；该状态单独显示在成熟度计数中。
- `webui/services/intraday_data_provenance.py` 建立完整性水位可信来源白名单，当前白名单为空，因为现有 Sina 与 efinance 适配器没有连续性承诺。它们即使附带 `complete_verified` 字段也会被降级；只有未来经审核登记的可信适配器可提交完整性证据。单测用 `verified_test_feed` 临时覆盖白名单，不改变项目配置。
- 新增用例覆盖：更晚bar可见但没有证明、Sina/efinance冒称完整水位被拒绝、可信测试源水位覆盖目标时确认缺bar、缺bar不进入成熟预测分母。
- 按审查要求，二次修复后的测试尚未运行；待只读代码审查后，由根线程串行重跑原40项和新增用例。

## 相邻工作流风险（延后，不属于本次补丁）

2026-10-22 多日研判只读审查另发现：历史 `history_start` 仅约束市场周期上下文，逐股行情/证券状态和资讯仍取当前快照或本地最新记录；资讯发布时间不能证明系统当时已取得该信息。多日候选与基线也没有贯穿批处理的唯一 `decision_id`，因此旧日期回放存在未来信息/幸存者偏差，1/3/5日标签不能保证同样本配对。即使本次5分钟完整性水位补丁通过，也不会修复这些多日问题。

后续最小方案仅记录为独立工作项：统一 `decision_at`/`feature_cutoff_at`，每项输入携带可审计 `first_available_at` 与源版本；按 `decision_id × horizon` 保留不可变预测/基线快照和 `pending`、`mature`、`no_trade`、`missing_data` 等状态，并从同一键重算标签分母。来源无法证明首次可得时间的历史样本标为 `non_evaluable`，不回填、不计预测率。对应合成测试至少覆盖未来输入拒绝、未成熟标签不评分、候选/基线键不一致拒绝配对。该方案本轮不实现、不加测试、不改批处理；须待本次5分钟水位补丁独立审查和串行验收完成后另行排期。

## 最终复测补记（2026-10-22）

独立只读复核通过后，隔离副本四个定向测试文件从头串行复测，全部通过：

| 测试文件 | 结果 | 用时 |
|---|---:|---:|
| `tests/test_intraday_calibrated_model.py` | 16 passed | 3.80s |
| `tests/test_intraday_entry_review_validation_gate.py` | 2 passed | 0.26s |
| `tests/test_intraday_regime_transfer.py` | 6 passed | 6.37s |
| `tests/test_kline_service.py` | 16 passed | 2.52s |
| **合计** | **40 passed** | 串行执行 |

测试环境关闭 pytest cache 和插件自动加载；`KRONOS_*`、`TEMP`、`TMP` 均指向 `E:\lumo-trade-lab-20261022\lab_tmp`，`TUSHARE_TOKEN` 为空；每个文件使用唯一 basetemp，均位于 `lab_tmp\pytest_intraday_verified_watermark_verified_20261022\<test-name>`。完整日志：`E:\lumo-trade-lab-20261022\lab_tmp\pytest_intraday_verified_watermark_verified_20261022\serial_test_results.log`。

此前的 3 个失败和后续单个失败均为乱码提示文本或时区后缀断言过时；仅调整了隔离副本中的测试期望，服务逻辑未为测试结果而改变。本次通过只验收完整性水位、来源可信门控及标签成熟状态的代码行为，**不代表 5 分钟预测率提升或模型通过市场有效性验收**。真实行情完整性来源白名单仍为空；未来登记 provider 前，必须证明 completeness claim 与实际行情来自同一 source/batch，并经独立审核。

## 最终基线与计时口径补记

相对 `LAB_BASELINE_SHA256.csv`，隔离副本现有的 10 个原始文件变化为：

- `analysis/intraday_calibrated_model.py`
- `data_store/schema.py`
- `webui/core.py`
- `webui/robyn_app.py`
- `webui/services/intraday_forecast_journal.py`
- `webui/services/intraday_prediction_service.py`
- `webui/services/kline_service.py`
- `scripts/intraday_forecast_monitor.py`
- `tests/test_intraday_calibrated_model.py`
- `tests/test_kline_service.py`

另新增 `webui/services/intraday_data_provenance.py`。这份清单记录实验副本相对最初复制基线的全部既有盘中工作，不表示这些文件均由水位补丁本轮改动。生产 `E:\lumo-trade` 的 495/495 个源文件哈希与复制基线一致；生产目录、数据库和服务均未触碰。

四个定向测试为 `40 passed, 0 failed`。每个文件用独立 `python -B -m pytest -p no:cacheprovider --basetemp <unique-lab-temp> -q <file>` 命令、单一进程顺序执行。日志记录的各文件运行时长为 5.20、1.53、7.91、3.92 秒，合计 18.56 秒；pytest 内部显示的测试时长合计 12.95 秒。两者分别是外层逐文件运行时间与 pytest 内部用时，不能混为一项。CPU 和内存未采样。

40/40 是**代码状态行为单测**的验收分母；真实前瞻/样本外预测准确率的有效新增样本分母目前为 **0/不可验证**。因此本次只确认完整性水位和成熟状态机回归行为通过，不能宣称模型准确率改善。后续多日 PIT 补丁必须继续在隔离副本落实；遇到上述共享文件重叠时先按负责人安排顺序，不并行覆盖。
