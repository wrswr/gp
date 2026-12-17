# 2026-12-16 QFQ、日期绑定与目标日行情验收

## 范围和安全边界

本轮只改工作区代码、运行隔离回归，并通过 `mode=ro`/只读行情读取器查看已有证据。没有触发采集或重试，没有写生产 SQLite，没有重启、构建或部署，也没有请求第三方 AI。

工作区已有大量其他未提交改动；本轮只在下述相关文件上增量修改，未暂存或回滚其他改动。

## 1. 17:11 前瞻账本日期断链

只读状态文件 `runtime/config/eod_collector_status.json` 记录：

- `last_run_at=2026-12-16T09:13:27.189668+00:00`（北京时间 17:13:27），`attempt_count=2`、`state=attempts_exhausted`；EOD 行情结果仍是 `ready`。
- 同一任务的 `last_result_detail.trade_date` 为空；manifest `anchor_date=20261216`，request `params.trade_date=20261216`，manifest `snapshot_id=27e4799b…`，冻结时间为 `2026-12-16T08:38:19.369727Z`。
- 之前前瞻账本因日期字段为空而返回 `frozen_eod_trade_date_mismatch`、`inserted=0`。严格校验本身正确，缺陷在正常 `run_once()` 结果没有从一致的冻结 manifest/request 绑定交易日。

修复在 `scripts/eod_collector_scheduler.py`：新增严格日期规范化和 `_bind_frozen_trade_date()`。只有调度目标日、manifest 锚点、request 参数三者一致，且结果中已有日期（如存在）也一致时，才将日期绑定到结果。缺失或冲突不会覆盖原字段；正常路径冲突时标记 `blocked_data`，跳过 KG/前瞻账本消费并保留冲突原因。晚到新冻结路径也使用同一校验，不再直接把调度日写入结果。worker 结果明细持久化 `trade_date_binding`，便于复查。

隔离回归覆盖：正常日期绑定并传入账本写入器；manifest 错日不写账本、不发布 KG；结果已有冲突日期不被覆盖；request 日期缺失/格式错误被拒；晚到新批仍通过一致性校验。未触发真实 worker。

## 2. 52 只 QFQ 的真实阻断分布

同一只读状态快照记录 52 只目标名单，QFQ `active_codes_checked=52`、`complete_codes=[]`、`available_for_next_freeze_codes=[]`、`blocked_codes=52`、`frozen_cutoff_missing_codes=52`。52/52 的聚合原因都是 `qfq_source_contract_unverified`。因此 12/16 的 raw EOD `ready` 不能视为 12/16 QFQ 已归档或可研判。

截止时点对应的 486 根窗口覆盖：45 股为 485/486、2 股为 484/486；其余 5 股中，2 股为 475/476，另分别有 1 股为 480/481、482/486、474/475。目标日完整同锚 QFQ 证据不满足，既有冻结批次也不具备 `available_for_next_freeze` 条件。

辅助 QFQ 回退逐股结果为 11 股 `written`、41 股 `qfq_source_unavailable`；“written”只表示该回退路径有写入回执，不代表它通过原冻结截止、同锚合同和完整历史窗验收。逐源拒绝/失败记录分布如下（不同类别可能落在同一股票）：

| 来源记录 | 数量 | 含义 |
| --- | ---: | --- |
| 东财 `missing_or_unverified_target_trade_status` | 52 | 目标日身份/交易状态凭据不满足回退要求 |
| 东财 `skipped_exact_day_non_st_evidence_required` | 41 | 因缺精确日非 ST 证据而跳过 |
| BaoStock `anchor_not_verified_as_traded_non_st` | 31 | 缺少目标日已交易且非 ST 的可核凭据 |
| BaoStock `request_error` | 10 | 请求失败，不能据此认定数据为空 |
| 腾讯 `historical_qfq_mismatch` | 22 | 与已验证历史复权序列不一致 |
| 腾讯 `qfq_range_raw_turnover_session_mismatch` | 11 | QFQ 与原始换手率交易日集合不匹配 |
| 腾讯 `qfq_range_has_unverified_missing_sessions` | 4 | 历史区间缺日未获核验 |
| 腾讯 `raw_anchor_mismatch` | 4 | 原始锚点交叉核验不一致 |
| Tushare `empty_or_invalid` | 41 | 未取得可用候选；不能当作通过 |

另一次对 52 股的只读本地 QFQ 读取检查（2026-12-16 09:39 UTC）仅选出 3 条历史流，且均为旧锚点：002617、600418 为腾讯 `2026-12-02` 锚，窗口各缺 10 日；600460 为平安 `2026-12-09` 锚，窗口缺 5 日；其余 49 股没有可选流。52 股中没有该检查时点可验证的 `2026-12-16` 同锚完整流。该后续读取用于定位当前合同缺口，不回填或改变 16:38 的冻结状态。

结论：阻断不是“日期字段修好即可归档”。需分别解决目标日可核身份、QFQ 锚点/来源合同、完整交易日窗口和原冻结 cutoff；不能用跨源拼接、旧锚点或 late arrival 改写原批次。

## 3. Tushare 限流分类修复

此前运行日志已显示 Tushare `adj_factor` 触发 1 次/分钟或 1 次/小时限流；`pro_bar` 会重试并把最终异常折叠为 `ERROR.`，使适配器丢失限流原因。`data_store/ohlcv_fetch.py` 改用可分类的 `daily`、`adj_factor` 调用，保留明确限流状态，并按接口共享冷却，避免下一只股票立即重复撞同一配额。普通 `ERROR.` 不会被误标限流。OHLC 仍需逐日复权因子覆盖且无冲突才生成 QFQ；源链可以继续尝试已授权的其他来源。

只用 mock SDK/离线单测验证分类、分钟/小时冷却、非限流异常和适配器回退；本轮未真实请求 Tushare 或其他行情源。

## 4. 目标日只读行情路由

新增 `get_verified_qfq_target_observation()` 并将其接到 `webui/core.py` 与 `/api/stock-kline/<code>` 的 `purpose=verified_target_outcome` 路径。它只读本地不可变观测，要求盘后核验时点、同股同日精确 batch/hash 引用、QFQ 已知且验证通过、锚点等于目标日、唯一合法 OHLC；不在线补采、不跨源拼接。

以真实库 `runtime/data/lumo_data.sqlite` 只读调用，600171、600460、600576、601375 的 `2026-12-15` 目标日行情均返回单条带批次摘要引用的真实 bar。601375 为腾讯批次 `54668c46-cd4a-4393-8706-20160b36ae27`，接收时间 `2026-12-15T08:40:25.105136+00:00`，OHLC `3.57/3.61/3.56/3.59`。这是目标日只读服务验证，不是已部署页面验收。

## 5. 验证结果

- `tests/test_eod_scheduler_persistence.py` + `tests/test_eod_late_qfq_refreeze_worker.py`：50 passed。
- `tests/test_daily_source_priority.py -k 'tushare_daily_adapter or tushare_rate_limit or generic_error_is_not or source_chain_keeps_tushare'`：5 passed。
- `tests/test_daily_market_data_service.py -k verified_qfq_target_observation`：2 passed。
- `tests/test_robyn_app.py -k verified_target_outcome_route`：1 passed。
- `node tests/conditional_scenarios_ui_regression.cjs`：通过；使用合成 UI fixture。
- `py_compile` 覆盖 scheduler、行情适配器、QFQ 服务、core 与 Robyn route：通过。

## 6. 仍未验收

- 本次未重启生产服务，页面完整浏览器验收和 51 股完整页面核对尚未进行。
- 12/16 QFQ 52 股仍为 0/52 原冻结合格、0/52 下一冻结可用；没有执行人工或自动补采。
- 全套 `tests/test_daily_source_priority.py` 曾出现 3 个既有断言失败：来源优先级断言与当前配置（包含 Tencent）不一致；一条 Efinance 测试也未考虑 current_review 对原始价格锚的独立 Sina 核验。限流相关的 5 个定向测试通过；本轮未重写这些与本修复无关的合同断言。
- 工作区仍有其他未提交变更；未暂存、未提交、未构建、未部署。
