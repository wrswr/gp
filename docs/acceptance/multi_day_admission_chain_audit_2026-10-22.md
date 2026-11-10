# 多日研判准入链路只读审计（2026-10-22）

## 结论

当前链路不能从留存产物重建某个历史决策时点的完整候选池、逐项准入状态、当时可得的输入版本以及已成熟的多日标签。因此，现有历史记录不足以证明“通过准入的推荐”相对同一时点基线具有无偏的多日预测表现。用当前股票池、当前证据或只有已通过项的结果补算历史表现，会产生幸存者筛选、条件于准入结果的分母偏差，且可能把决策后才可得的信息带回历史。

这是可审计性缺口结论，不是“模型一定无效”的实证结论。现有 fail-closed 推荐门和 PIT 安全分支降低了误把未经验证分数当正式推荐的风险；但它们不能替代历史重放所需的数据。现有 NO-GO 证据仍成立，详见“与既有多日 NO-GO 的一致性”。

## 审计范围和证据等级

- 只读检查多日候选生成、准入、结果落盘和 forward-return 回填实现，以及隔离实验室已有的 NO-GO/契约报告。此项没有读取或修改生产 SQLite、WAL、运行中采集/评分进程，也没有触碰 5 分钟 UI、生产模型或冻结协议。
- 代码引用指向当前实验室工作副本 E:\lumo-trade-lab-20261022。数据库存量数字只引用既有审计报告，不是本次读取数据库所得。
- 以下区分“代码直接显示”“既有报告记载”和“根据机制推断”。合成反例只用于展示偏差路径，不代表项目观测值。

## 沿链路的审计发现

| 环节 | 代码证据 | 可重建性与风险 |
|---|---|---|
| 候选池生成 | [webui/core.py:816-849](../../webui/core.py#L816)：watchlist 与当前 _market_cloud_payload(limit=6000) 组合，并按当前代码前缀、当前 ST/涨停排除规则筛选；[webui/core.py:854-905](../../webui/core.py#L854)：按当前资金流排序、补充候选，并把至多 100 个代码送入批处理。 | 这是扫描时的快照，不是历史 decision_at 的点时股票池。既往退市证券、当时尚未上市/不合规则证券、当时属于研究池但今天不再入池的证券，无法从今天的候选列表重建。当前 ST/涨停筛选也不能直接当作历史资格。 |
| 每证券决策身份与池快照 | [analysis/point_in_time_contract.py:68-107](../../analysis/point_in_time_contract.py#L68)：decision_id 由合约版本、证券代码、决策时点、特征截点和输入哈希构成。 | 该身份能标识已给定证券的输入信息集；没有包含全池快照哈希，也没有为未进入 stock_codes 的证券留下“曾属于/不属于研究池”的行。因此它不能证明候选池完整，也无法区分“当时不合格”与“从未送进来”。 |
| PIT 安全路径 | [webui/core.py:4698-4714](../../webui/core.py#L4698)：历史模式显式给出 historical_pit_data_provider_not_connected，然后调用批处理；[webui/core.py:4716-4742](../../webui/core.py#L4716) 记录所有行 non_evaluable、不更新推荐；[analysis/batch_processor.py:164-168](../../analysis/batch_processor.py#L164) 明确避免当前采集器/评分器用于旧时点；[analysis/batch_processor.py:227-290](../../analysis/batch_processor.py#L227) 只为调用方传入的代码生成不可评估台账。 | 当前行为对误用历史当前数据是安全的，但只覆盖调用方提供的代码，不会发现未传入的证券，也不会补齐历史池。报告中的 non_evaluable 是正确阻断信号，不是历史预测结果。 |
| 输入版本与可得时间 | [analysis/point_in_time_contract.py:110-163](../../analysis/point_in_time_contract.py#L110) 为输入来源、版本、哈希和 first_available_at 建哈希/执行截点检查；[analysis/point_in_time_contract.py:166-230](../../analysis/point_in_time_contract.py#L166) 分开处理证券状态、池资格和可交易性。 | 这些是有用的合同工具，但依赖调用方提供的逐项元数据和状态。单独存在并不证明真实输入完整或已接到多日回放链路。对资讯尤其要使用“本系统当时首次可得时间”，不能用事后整理的发布日期替代。 |
| 当前证据与特征 | [analysis/review_evidence.py:68-90](../../analysis/review_evidence.py#L68)：point_in_time 默认关闭；没有 PIT 或显式 as_of 时使用当前日期。[analysis/review_evidence.py:102-133](../../analysis/review_evidence.py#L102) 只有显式启用 PIT 时才检查来源/版本/哈希/首次可得时间；[analysis/batch_processor.py:363-454](../../analysis/batch_processor.py#L363) 常规批处理会聚合当前采集结果及相关资讯。 | 当前研判证据可用于当前扫描，但不能自动回填成旧决策时点证据。若把常规当前路径的分数/证据配上旧报告日期，就存在决策后输入泄漏风险。PIT 模式目前因历史源未连接而停止评分，正是需要保留的边界。 |
| 准入规则和淘汰理由 | [webui/services/stock_push_service.py:58-100](../../webui/services/stock_push_service.py#L58)：门槛检查沪深范围、原筛选通过、完成状态、分数、样本外验证状态、风险、覆盖和证据，并返回 reasons/checks；[webui/core.py:4975-5019](../../webui/core.py#L4975) 把原筛选通过者作为 push_candidates，并把扫描行另存为候选/回退列表。 | 门槛适合阻断当前正式推荐，但不检查历史池成员关系、决策截点、特征哈希或标签成熟度。全量批次 CSV/JSON 能保留当批行和准入结果的部分上下文，但其范围仍是本次输入池，而非历史完整池。 |
| 推荐状态落盘 | [webui/services/stock_push_service.py:234-251](../../webui/services/stock_push_service.py#L234)：未通过者只增加 skipped 计数后跳过；[webui/services/stock_push_service.py:253-341](../../webui/services/stock_push_service.py#L253) 对通过者去重、限制槽位，对 fallback 也限制 MAX_SLOTS，保存扫描数/筛选通过数/合格数等汇总，不保存每个淘汰项的完整原因台账。 | 推荐榜是展示/运营状态，不是研究评估分母。由榜单或 pending/fallback 重建历史失败率会丢弃被拒绝行，且分母经过 top-K、去重和覆盖规则筛选。 |
| 历史展示快照 | [webui/core.py:4503-4557](../../webui/core.py#L4503) _stocks_from_result_df 默认 limit=50 并遍历 head(limit)；[webui/core.py:5121-5151](../../webui/core.py#L5121) 从结果表构建预测历史快照。 | 快照默认有截断标记/上限，适合快速展示，不等于完整候选台账。完整批次文件和预测历史快照必须区分使用。 |
| 回测推荐入库 | [scripts/auto_backtest.py:185-237](../../scripts/auto_backtest.py#L185)：save_recommendations 输入 passed_stocks，仅写入通过筛选的项；[data_store/backtest_recommendation_repo.py:20-29](../../data_store/backtest_recommendation_repo.py#L20) 列没有 decision ID、历史池资格、准入理由、源版本或成熟状态；[data_store/backtest_recommendation_repo.py:80-129](../../data_store/backtest_recommendation_repo.py#L80) 以日期/代码替换或 upsert，冲突时覆盖。 | 这条历史推荐表适合回填已入库推荐收益，无法恢复失败项、当时池外项、候选模型/基线配对关系或每次独立运行。重复同日运行还会覆盖同一日期/代码值，无法作为不可变的实验运行账本。 |
| 多日标签回填 | [scripts/auto_backtest.py:140-182](../../scripts/auto_backtest.py#L140)：按报告日期之后第一交易日开盘买入、第 N 个交易日收盘卖出；不足 N 根未来日线时不产生该期限字段。[scripts/auto_backtest.py:240-331](../../scripts/auto_backtest.py#L240) 用当前 OHLCV 取数层回填，缺数/少 bar/接口错误时跳过或保持空值。 | 未来行情用作未来结果标签本身是合理的；风险在于缺少成熟水位、供应商版本/hash、缺失原因、停牌/涨跌停可执行性和退市处理状态。空值不能区分“尚未成熟”“应当有但缺数据”“不可交易”“证券退市”或“源不完整”，只统计已有返回值会造成标签可得性偏差。当前标签是毛收益计算，不能直接解释为含成本且可成交的收益。 |
| 模型/基线配对 | [analysis/point_in_time_contract.py:282-314](../../analysis/point_in_time_contract.py#L282) 的 pair_mature_outcomes 要求同 decision/horizon、相同结果定义和成本版本、双方均成熟且有净收益。 | 搜索代码调用只找到本文件定义和 tests/test_point_in_time_contract.py 中单元测试；没发现生产/回测执行链路的调用。因此该 helper 目前不能保证既有历史评估已经按相同行配对；且还需将标签目标时点、成熟水位及来源完整性纳入证据。 |

## 一个最小反例（合成数据）

假设周五决策时点的完整、合格研究池只有 A、B 两只：

- 预先定义的 5 日结果中，A 为 −80%（例如已按明确退市回收规则计算），B 为 +10%。完整样本平均为 −35%，上涨命中率为 1/2。
- 决策之后 A 退市，今天的当前股票池只剩 B。如果历史评估用今天的池重建候选，A 没有行；若同时只入库通过项/可回填项，就会看到 B 的 +10%，上涨命中率显示 1/1。

这不是“使用未来价格当标签”导致的问题；未来价格应当用于计算结果。偏差来自用今天的成员关系代替当时成员关系，以及分母只包含仍存在/已过门槛/有可回填标签的样本。真实项目中 A 的退市价值、交易可执行性和数据完整性都需来源确认，本例的 −80% 是人为示例值。

## 建议的最小修复合同（不改当前冻结实验）

1. **不可变决策运行清单**：每次独立 run_id 固定 decision_at、feature_cutoff_at、研究池规则/版本、全池快照及其 hash、供应商/版本；对池中每个代码落一行，包括通过、不通过、未知及明确原因。保留被拒、重复和未入前 K 项，不用推荐榜替代评估台账。
2. **点时证券状态和输入**：每条状态/特征/资讯保存来源、版本、内容 hash、首次可得时间、有效区间及状态。只在 first_available_at <= feature_cutoff_at 且有效区间覆盖截点时可参与历史评分；历史证券池未知或输入缺失时输出 non_evaluable，不能默认为合格或静默删除。公告/新闻应使用系统首次可得时点，而非只用发布时间。
3. **版本化结果标签**：按 (decision_id, code, horizon) 保存 target_at、maturity_at、数据完整水位、来源/版本/hash、结果定义和成本模型版本、毛/净收益及状态/缺失原因。建议状态至少区分 pending、mature、halted、limit_locked、no_trade、delisted、source_incomplete、invalid；只有有证据证明目标窗口已完整且结果有效时才从 pending 转成终态。退市处理必须是明示规则，不能把无价格行删除。
4. **分阶段分母与准入审计**：保存输入池数、已评估数、各准入失败原因数、未知数、可评分数、结果成熟数和可成交数；这些计数应能回溯到逐代码行。top-K 仅用于展示或预先规定的组合策略，不能缩小模型评估分母。
5. **公平配对**：候选与冻结基线在同一决策 ID、证券、期限、标签定义和成本版本上比较；公布未配对原因与行数。pair_mature_outcomes 可作为合同基础，但必须接入有完整 provenance/maturity 验证的结果表后才可用于汇总。

## 可执行验收条件（规格，不是本次运行的测试）

- 用隔离的合成 fixture 注入一只决策时在池、之后退市的证券和一只存续证券；逐代码台账必须仍有两行，池快照 hash 固定，退市行不得因今天不在池中消失。
- 任何 first_available_at 晚于截点的价格以外特征/资讯均应拒绝；时点/来源/hash 缺失或历史证券状态未知均应为 non_evaluable，不得被解释成 universe_eligible=True。
- 结果缺未来 bar 但没有完整数据水位证明时须为 pending/source_incomplete，不得因为日期已经过去就自动视为成熟；达到完整水位后仍需显式处理停牌、涨跌停、无成交和退市状态。
- 只有 decision ID、证券、期限、目标定义、成本版本均一致，且双方标签成熟有效时才允许配对；拒绝行须给稳定原因码。
- top-K、去重、准入失败不能改变研究评估的全池分母；各流程阶段数与逐代码明细汇总一致。
- 性能验收使用此前未查看且按预注册锁定的时间窗；已查看的历史标签只能作为探索性诊断，不可作为盲测或据此调阈值晋级。

## 与既有多日 NO-GO 的一致性

- 实验室 [hour1_multiday_review_2026-10-22.md](hour1_multiday_review_2026-10-22.md#L15) 已记录：当前资格门 fail-closed，但没有可复原历史输入；当前数据链仍缺 1/3/5 日成熟标签及同样本冻结基线。报告还引用 R2 既有快照统计：batch_analysis 和 stock_push_scan 的历史候选资格/缺失计数，以及 backtest_recommendation 旧记录主要只有 1 日毛收益、没有有效 decision ID/3 日/5 日结果。这些数字属于既有报告记载，本次没有复查数据库。
- [round4_multiday_readiness_crossaudit_2026-10-21.md](../../../lumo-trade/docs/acceptance/round4_multiday_readiness_crossaudit_2026-10-21.md#L8) 将回放准备/账本设计评为 GO，将历史收益、准确率、正式推荐评估评为 NO-GO；另指出 PIT 股票池/状态、公司行动、成本及日历仍是硬缺口。[pit_historical_replay_contract_2026-10-22.md](pit_historical_replay_contract_2026-10-22.md#L8) 说明现有 history_start/end 只是请求元数据，真正历史源尚未接通，当前 PIT 模式应该保持 non-evaluable。
- 本审计与这些结论一致，并补充了代码路径：回测推荐写入只接收 passed_stocks；当前推荐服务不保存逐候选失败原因；PIT 合约的配对 helper 尚未接入生产/回测调用链。没有发现证据能把既有 NO-GO 改成历史验证 GO。
- R3 的独立 5 日反转候选与 70/20/10 多日准入评分不是同一研究问题；既有报告允许其继续做数据/协议准备，不代表该推荐链已经通过预测效果验收。

## 本轮边界

本报告只增加该文档。未修改代码、协议、模型、数据库、冻结实验和既有测试结果；未运行测试。历史预测率/研判率仍不可由当前留存链路无偏估计。以上修复项是下一次独立历史研究的准入/验收规格，不是对当前模型结论的追调建议。

