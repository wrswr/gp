# P3 三日预测后端范围核对（组长）

日期：2026-10-27（Asia/Shanghai）  
状态：只读范围审查完成；未实施 P3、未运行测试、未访问线上行情/模型/服务。  
唯一写入：本文件。

## 结论

当前三日预测尚无服务端预测入口或日线预测账本。页面从日 K 接口取数后，在 `stock_analysis_home.html` 的 `renderThreeDayScenario` 中计算历史频率、逐点回放、漂移中线及上下行情景；已有“预测历史”保存的是快速研判结果快照，不能满足三期限原预测不可变、请求幂等和逐期限标签修订要求。

P3 应只交付**可直接调用的三日预测服务 + 独立日线预测仓储 + 两者的隔离测试**。页面切换到该服务属于 P4 页面与编排，不应在 P3 另抄一份前端模型。若 P3 必须先提供 HTTP 接口，应沿用现有 Robyn 入口，接口范围要在任务卡明确；目前没有三日预测 API，不能把 `/api/stock-kline` 误当作预测 API。

## 现行调用链（静态核对）

1. K 线面板在 `webui/templates/stock_analysis_home.html:2581-2614` 请求 `/api/stock-kline/{code}`，日线默认 limit=120；`webui/robyn_app.py:612-621` 将请求转到 `webui/core.py:4311-4318` 的 `_get_stock_kline_payload`，再调用 `STOCK_KLINE_SERVICE.get_payload`。该接口只返回行情 payload，不计算三日预测。
2. 研判结果行的“三日走势/查看”按钮在 `webui/templates/stock_analysis_home.html:4587-4615` 展开后单独请求同一个 K 线 API，limit=500，然后直接调用 `renderThreeDayScenario`。
3. `renderThreeDayScenario` 位于 `webui/templates/stock_analysis_home.html:3093` 起。它在 `3119-3131` 固定预测锚点并限制模型输入到锚点当日；`3137-3179` 计算不重叠历史三日频率和逐点回放；`3180-3205` 用近 5/20 日收益漂移、收盘波动及 OHLC 高低价波动生成中线/上下界；之后同函数组装表格、证据、图表和结果说明（约 `3210-3355`）。计算和呈现现在耦合在一个浏览器函数内。
4. 已有 `tests/review_home_regression.cjs:25-55` 覆盖当前前端六日窗口/历史覆盖展示的一部分；没有发现针对三日期限服务合同、forecast repo、请求级幂等和标签修订的既有测试。

## 可复用设施及不可混用处

- **输入和因素：**P1 `analysis/quant_contracts.py` 与 `webui/services/kline_service.py` 已形成 K 线输入合同/服务；P2 `analysis/factors/daily.py:208` 提供 `compute_daily_factors`，`analysis/factors/registry.py:59` 提供注册信息。P3 预测可引用这些标准输入和 P2 因子；所有因子须按已有 mask/缺失语义处理，不在预测服务里重算一套 P2 公式。
- **最接近的留档原语：**`data_store/decision_snapshot_repo.py:18-58,77-171,173-235` 有规范 JSON、SHA-256、跨进程文件锁、JSONL fsync 追加、精确重放去重和冲突拒绝。但其 `w4-decision-ledger-v1`、W4 roster/outcome 身份和净收益语义属于决策账本；可抽用底层序列化/哈希/锁/追加原语，不能把日线预测记录直接塞入 W4 流，也不能用 W4 `net_return` 评分价格预测。
- **已有预测历史：**`webui/services/prediction_history_service.py:11-89` 是有上限的 JSON 数组，允许修改评分/删除记录；其记录是整份快速研判 job 结果，不能作为不可变预测审计账本。
- **盘中留档：**`webui/services/intraday_forecast_journal.py` 和 `data_store/prediction_input_ref.py` 是分钟级、SQLite 专属合同。可参考 provenance/重复写处理思路，但其分钟锚点和现有评价更新语义不能直接复用为日线三期限 repo。

## P3 最小文件所有权建议

| 文件 | 所有权 | 理由 |
|---|---|---|
| `analysis/daily_forecast_service.py` | 新建，P3 单一负责人 | 纯服务入口；接收通过 P1 合同校验的 as-of 输入快照和模型引用，输出 B0/B1 三期限结果及显式 unavailable/abstain 状态。B1 逐数复现当前漂移公式；不读取锚点之后行情作输入。 |
| `data_store/daily_forecast_repo.py` | 新建，P3 存储负责人 | 独立 `daily-forecast-v1` 流；冻结 manifest/完整三期限结果，状态、成熟标签及更正只追加；request_id+合同哈希幂等，哈希和来源引用可核验。不得复用 W4 领域字段。 |
| `tests/test_daily_forecast_service.py` | 新建，服务合同测试 | 合成日线覆盖 as-of 截止、B0/B1、期限累计收益/价格、缺数和高开低走等状态；不得连真实行情/模型。 |
| `tests/test_daily_forecast_repo.py` | 新建，仓储合同测试 | 临时目录覆盖不可覆盖、精确重放、冲突请求、并发幂等、pending→mature、修订链、哈希/来源水位及崩溃部分写可见性。 |
| `analysis/quant_contracts.py`、`webui/services/kline_service.py`、`analysis/factors/daily.py`、`analysis/factors/registry.py` | P3 只读依赖 | 使用既有合同与因子接口，不改 P1/P2 冻结文件。 |
| `webui/robyn_app.py`、`webui/core.py`、`webui/templates/stock_analysis_home.html` | P3 暂不归属；P4 接线 | 当前只读核对已确认不存在三日预测 API。P4 将页面计算改为展示服务返回值；若 P3 实施期间确需 HTTP 暴露，先将同入口路由、请求合同、路由测试加进 P3 任务卡并单独冻结，避免实现者临时发明 URL/存储路径。 |

通用 JSONL 原语若需要抽取，须作为明确的小范围依赖任务冻结文件归属；不要由 P3 仓储直接复制另一份锁/追加实现，也不要擅自改动 `decision_snapshot_repo.py` 的 W4 行为。

## 尚需任务卡冻结的关键接口条件

1. 预测目标固定为收盘累计收益 `C[t+h]/C[t]-1`，h=1/2/3；每期单独记录 `target_at`、目标定义版本、point_return、point_price、区间（缺校准证据则明确未校准）和 label_state。日线目标不是 OHLC 或未来日内路径。
2. request_id 与 forecast_id 的生成/复用规则、合同哈希字段清单和时区必须确定。相同 request_id + 相同合同精确重放返回旧记录；相同 request_id + 不同合同不得悄悄覆盖或随机新建两份。
3. 完整记录不可用/弃权的期限，避免只存成功项而改变评价分母。预测 manifest 和原始结果永不回写；pending/matured/修订标签及评估记录使用稳定事件 ID 追加，修订通过 supersedes 关系表达。
4. 标签成熟必须有明确目标时间、来源引用和覆盖水位；迟到行情、来源修订、未复权/复权口径变化要保留可审计来源，不得把尚未发生的目标数据当预测输入。
5. B1 需要与当前前端公式的计算结果对照到容差；B0 是零收益基准。历史回放的每个锚点必须严格 as-of，后续三日只作为标签。此阶段的工程测试不等于预测准确率确认。

## P1/P2 runner 复用说明

复用 P2 的**验收方法**：冻结输入与测试 hash；同一隔离 runner 串行跑 before/processed 配对回归；禁网络、真实提供商、模型和生产路径；记录 guard 计数、精确命令、stdout、退出码与耗时。P2 的测试清单及 guard 只针对日因子合同，不能直接充当 P3 测试；P3 要新增上述两个测试模块和保护范围/SQLite/文件系统/子进程 guard 覆盖。

P2 的配对运行记录在 `lab_tmp/p2_integration_20261027/P2_ACCEPTANCE_LEADER_20261027.md` 的“Paired business test results — final run”段及同目录 `before_paired_run_3.log`、`processed_paired_run_3.log`。最终记录分别为 before 11 passed/14 skipped，processed 25 passed，退出码均为 0、guard 计数为 0；before 的 skipped 是新增 P2 接口在基线不存在，不是通过。注意该报告开头旧状态仍写着“NOT ACCEPTED”，与末尾 paired results 及 final scope 文字不一致；P3 不应只依赖该头部状态，应由主管确认 P2 最终验收状态或更新报告封面。P2 runner manifest 文件 `lab_tmp/p2_integration_20261027/FROZEN_TEST_MANIFEST_P2.txt` 也仍有“Not executed yet”旧说明，与最终日志冲突，不能原样复制为 P3 状态证据。

## 边界

本报告只确认代码落点、调用链、可复用/不可混用接口和实施文件所有权。未创建 P3 源码、未改变现有三日计算、未调用在线数据/AI 模型、未运行测试。P3 完成、工程验收和准确率提升仍是三个独立结论。
