# Round 2：SQLite 研判与历史标签增量盘点

盘点时间：2026-10-21（Asia/Shanghai）  
范围：只读统计本地既有 SQLite 中的正式研判任务快照、机会挖掘记录与收益标签。没有启动采集、联网、回测、训练或代码测试；没有修改数据库、生产代码、模型及参数。只保留聚合数量和日期，不摘录股票代码、新闻正文、用户数据或密钥。

## 结论

- 当前 Compose 配置映射到 `runtime/data/lumo_data.sqlite` 与 `runtime/data/webui_jobs.sqlite`；前者有历史行情和旧机会挖掘记录，后者有正式研判类任务的 JSON 快照。由于 Docker daemon 当时不可用，无法确认浏览器当前连接的服务进程实际使用哪一份库。仓库开发库 `data/lumo_data.sqlite` 的相关表为空，不能把两份库混在一起。
- 正式研判快照中，`batch_analysis` 有 89 条股票结果、24 个不同代码；其中 54 条带准入对象，54 条明确未通过，35 条缺少准入对象，**没有明确通过记录**。`stock_push_scan` 有 484 条结果、174 个不同代码；84 条明确未通过、400 条缺少准入对象，同样**没有明确通过记录**。这只能说明现有快照里没有可用的通过组，不能解释成市场上没有合格股票，也不能计算通过率或预测准确率。
- `backtest_recommendation` 有 12 条记录，但代码路径表明它是旧机会挖掘每日 Top10，不是 `batch_analysis` / `stock_push_scan` 的正式准入结果。它与正式研判快照没有可靠的决策 ID 关联，不能按“股票代码相同”拼成验证样本。12 条中 11 条有 1 日收益字段，3 日和 5 日收益字段均为空；这仍不是模型准确率。
- 因而当前最有效的下一步不是继续加大采集，而是先修复“正式研判结果的可验证落盘”：每只股票保存决策时点、输入/覆盖状态、规则版本、准入结论和失败原因，并以唯一 decision ID 连接成熟标签。没有这条关联，继续调分数或阈值无法证明改善。

## 数据库身份与边界

| 候选库 | 只读盘点结果 | 解释 |
|---|---:|---|
| `runtime/data/lumo_data.sqlite` | 约 167.9 MB；schema v23 | Compose 的 `KRONOS_SQLITE_PATH` 指向 `/data/user/data/lumo_data.sqlite`，并把 `/data/user` 映射到 `./runtime`，因此这是 Compose 配置所指的主数据文件。 |
| `runtime/data/webui_jobs.sqlite` | 约 5.6 MB | 保存任务状态和 `result_json` 快照，是正式研判结果盘点的来源。 |
| `data/lumo_data.sqlite` | 约 0.43 MB；schema v23 | 开发默认库；`opportunity_run/item`、`backtest_recommendation`、`market_daily`、`ohlcv` 和 `trade_calendar` 在此库中均为 0 行。 |

应用路径解析会优先考虑 `KRONOS_SQLITE_PATH`，其次是 `KRONOS_DATA_DIR`，最后才是开发默认相对路径。[数据库路径解析](E:/lumo-trade/data_store/connection.py:42) Compose 文件配置了运行库路径及 `./runtime:/data/user` 卷映射。[Compose 主服务配置](E:/lumo-trade/compose.yaml:18) [Compose 数据卷](E:/lumo-trade/compose.yaml:28) 但本次无法检查 Docker 运行状态，所以报告不把 Compose 配置等同于“当前浏览器实际连接证明”。

任务库结构是 `webui_jobs`：包含任务类型、状态、时间戳和 JSON 参数/结果，没有将每一只股票的决策结果规范化到独立关系表。[任务库 schema](E:/lumo-trade/webui/services/job_store.py:30) 这使当前统计能盘点任务快照，却无法可靠地用外键把一个正式研判结果追溯到收益回填记录。

## 正式研判任务快照

任务状态统计来自 `webui_jobs`，股票级计数仅对 `result_json.$.stocks` 做 JSON 聚合。统计没有打印任何原始股票或资讯内容。

| 任务类型 | 任务状态 | 数量 | 日期范围 / 说明 |
|---|---|---:|---|
| `batch_analysis` | finished | 88 | 2026-10-16 至 2026-10-19 |
| `batch_analysis` | failed | 1 | 无结果快照 |
| `stock_push_scan` | finished | 14 | 2026-10-16 至 2026-10-18 |
| `stock_push_scan` | failed | 17 | 无结果快照 |
| `stock_push_scan` | running | 1 | 创建于 2026-10-21 09:31；快照没有结果。当前是否仍运行无法由这份历史数据库快照确认。 |

| 结果快照类型 | 股票结果行 | 不同代码数 | 有准入对象 | 明确 eligible=true | 明确 eligible=false | 缺少 eligible |
|---|---:|---:|---:|---:|---:|---:|
| `batch_analysis` | 89 | 24 | 54 | 0 | 54 | 35 |
| `stock_push_scan` | 484 | 174 | 84 | 0 | 84 | 400 |

所有可见的快照行都有风险字段与筛选状态字段，但这两项不能代替准入结论；仅 43/89 条 `batch_analysis` 结果、334/484 条 `stock_push_scan` 结果带数值型 `decision_score`。准入字段不齐时，不能将缺失解释为通过或失败。现有任务快照也没有可用的 `score_validation_status`，所以不能声称这些分数已通过历史校准。

## 旧机会挖掘链路与收益回填

运行库中的 `opportunity_run` 有 5 次运行，日期为 2026-10-16 至 2026-10-19，分布于 3 个日期；5/5 有规则版本及配置哈希。对应 `opportunity_item` 有 282 行，且每行都有总分、分项 JSON 和信号 JSON；189 行有行业字段。它记录的是机会挖掘的候选评分，不是正式 70/20/10 研判准入快照。[机会挖掘表结构](E:/lumo-trade/data_store/schema.py:342)

`run_opportunity_discovery.py` 把 `top_stocks[:10]` 写进每日推荐回测表，因此 `backtest_recommendation` 应按旧版机会挖掘 Top10 解释。[Top10 写入路径](E:/lumo-trade/scripts/run_opportunity_discovery.py:2141)

| 表 | 行数 | 日期范围 | 标签字段完整度 |
|---|---:|---|---|
| `backtest_recommendation` | 12 | 2026-10-16 至 2026-10-19（3 个日期） | 12/12 有评分和买入价；11/12 有 `return_1d`；0/12 有 `return_3d`；0/12 有 `return_5d`。 |

这张表没有正式准入状态、未通过对照组、精确决策时刻、风险/覆盖率字段或决策 ID。即使某一行有收益，也不能证明 70/20/10 正式研判有效，更不能和任务 JSON 仅按代码与日期近似拼接。

收益回填函数定义的是“报告日之后第一条日线开盘买入，第 N 条日线收盘卖出”的毛收益，不扣交易费用和滑点，也不检查涨跌停、停牌或实际成交条件。[前向收益口径](E:/lumo-trade/scripts/auto_backtest.py:140) 缺失的收益字段可能是标签尚未成熟、行情缺失或其它无记录原因，不能统一解释为零收益或失败；现有回填逻辑会增量补充未完整的期限字段。[收益增量回填](E:/lumo-trade/scripts/auto_backtest.py:240)

## 可用于后续工作的行情范围

主运行库的 `ohlcv` 有 1,081,038 行，全部是 `1d` 日线，涉及 2,321 个代码、520 个日期，日期范围 2024-09-26 至 2026-10-21；该表在本库中没有 5 分钟频率记录。`market_daily` 有 8,566 行、7 个代码、2,602 个日期，范围 2016-01-28 至 2026-10-20；表中没有资产类别字段，不能仅凭表名断言这 7 个代码都是指数或可直接充当基准。`trade_calendar` 为空。

因此，已有日线可以用于规划后续时间序列验证，但仅凭这些数据不能还原历史沪深全市场股票池、退市/停牌/ST 状态、当时可见新闻，也不能完成正式研判的通过组与未通过组比较。不要将“有两千多个代码的行情”误读为具备无幸存者偏差的历史全市场样本。

## 对优化工作的直接含义

1. **先停止把采集进度当成准确率进度。** 本次盘点没有启动采集；已有正式研判快照的可计算通过组为 0。
2. **补决策快照的完整性和唯一关联。** 对每个任务/股票落盘唯一 `decision_id`、准确决策时点、候选来源、信息/技术/周期分项、覆盖/新鲜度、规则版本、明确的 eligible 状态、失败原因及输入摘要哈希；允许未通过样本保留。
3. **标签成熟后再评估。** 用 `decision_id` 绑定 1/3/5 日标签及状态；标签同时注明不可交易、缺行情、未成熟，并记录可成交性、成本、行业/指数基准。先报告样本覆盖和缺失原因，再比较规则与简单基准。
4. **把旧机会挖掘结果留在它自己的口径里。** 既有 `opportunity_run/item` 和 Top10 回填可作为机会挖掘旧链路的研究数据；不能当作正式 70/20/10 模型的训练标签或准确率证明。

本报告是 R2 数据库行数/字段完整度增量审计，不重复 R1 的通用点时回测与防过拟合验收方案；本轮没有对评分逻辑作参数优化，也没有宣称准确率提高。
