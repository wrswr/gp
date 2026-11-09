
# R3：A股 T+1 下 5 分钟退出风险标签与验收规格（只研究，不实施）

日期：2026-10-21  
状态：规格草案；当前退出信号维持关闭。  
范围：只依据 R2 已确认的 SQLite 行结构/汇总、仓库代码与交易所一手规则，制定可否评估的退出风险标签。未查询数据库、未重算任何指标，未训练、回测、采集、请求行情 API、写数据库、改代码或改冻结协议。

## 1. 相对 R2 的增量

R2 已确认 runtime 库中有 476 条盘中预测快照（42 个代码、2 个日期）和 282 条特征样本（22 个代码、1 个日期）。现代模型 +5/+15/+30/+60 分钟的已存概率评分行分别为 260/220/160/40，具有已存 Brier/区间覆盖；现代方向获准输出与方向命中分母均为 0，点位预测/MAE 分母也为 0。legacy v4 +15/+30 分钟分别有 140/80 条旧方向命中与点误差字段，不能与 modern 合并，也不是退出事件或可成交回放。

本报告不重复 R2 的盘点；增量是明确区分：

1. 预测快照及其价格方向标签；
2. 一条退出告警对应的“持仓—可卖数量—决策时点”事件；
3. 告警后能否实际申报、成交及成本后风险变化。

现有 +5/+15/+30/+60 预测标签是锚点至固定目标 K 线收盘的端点结果。它们不说明目标窗口内的下行路径，也没有持仓和可卖数量，因此不能直接当作止损或退出告警标签。modern 的 Brier、区间覆盖只说明概率预测的已存评分；modern 方向及 MAE 的 0 分母都不能替代风险事件评估。legacy 结果属于另一模型版本和口径。

## 2. 代码与数据结构核对

| 位置 | 已有字段/行为 | 对退出验收的限制 |
|---|---|---|
| data_store/schema.py:730-750，intraday_forecast_snapshot | trade_date、code、anchor_bar_at、as_of、anchor_price、direction、predictions_json、model_version、created_at、evaluation_json/evaluated_at | 没有 position/lot ID、持仓与可卖数量、退出告警、订单资格、成交/拒单结果，也没有逐条行情首次到达时间与输入哈希。 |
| data_store/schema.py:754-767，intraday_prediction_sample | anchor、features_json、labels_json、model_version、created_at、单个 labeled_at | labels_json 是未来固定期限收益，不含下行路径、最大不利变动、告警事件、T+1 可卖性或执行状态；没有逐期限 label_status。 |
| webui/services/intraday_prediction_service.py:_label_mature_samples | 目标精确 K 线存在且不晚于成熟观测时点时写入标签；否则跳过 | 空标签不能判定为 pending、到期缺行情、盘后目标或不可交易。标签落库不代表产生退出告警。 |
| analysis/intraday_calibrated_model.py:170-218 | 未批准方向输出为 uncertain；配置中的沪深方向审批关闭 | 不允许把方向头临时改成退出头，也不能通过放宽门槛制造退出覆盖率。 |
| analysis/intraday_entry_review.py:267-315 | 有弱收盘、日内走弱、回吐、量价背离等文字风险；trade_levels 的 stop_reference=None、exit_signal=False、actionable=False | 这些是诊断文字，尚不是经过标签和可执行回放验收的退出信号。 |
| data_store/schema.py:268-326，paper_order/position/trade/equity_curve | 有模拟账户订单、聚合持仓 qty/avg_cost/opened_at、模拟成交 qty/price/fee/traded_at/realized_pnl 和日权益 | 结构上可记录纸面订单结果，但没有 lot-level settled/sellable_qty、风险告警关联、拒绝/部分成交原因、行情版本，也不能据此假定存在真实券商成交回报。 |
| scripts/auto_backtest.py 与 backtest_recommendation | 日线收益回填和每日推荐记录 | 不含盘中风险事件路径，不与持仓批次及退出执行配对。 |

项目已有技术分析报告《5分钟盘中预测与风险预警可行性分析-2026-10-21.md》提出过风险预警方向。R3 将其收窄为逐条可编码、可审计的标签/分母和 T+1 约束，并把 no-go 条件与 R2 的实际零分母相连；不是新的模型方案或现成效果证据。

## 3. 目标对象与决策时钟

### 3.1 持仓对象必须分开

每个决策样本至少区分：

- **已有可卖持仓**：预测时点账户/模拟账户中确实持有且可卖的数量。标签单位为 position episode × security × decision time × horizon；重复告警按预先冻结的 episode/cooldown 合并，避免把同一持仓的每根 5 分钟 bar 当独立告警。
- **当日新买入数量**：单独标识其买入成交时点与未交收数量。同日新买入的普通 A 股不能因为告警而被记作“已成功卖出”；当日提示可以用于阻止继续加仓、降低新增风险或提示次日计划。若同一证券还持有前一交易日的可卖份额，只能对当时真实可卖数量评估卖出效果，不得把聚合持仓总量全部视为可卖。
- **未持仓候选/新开仓意向**：不是退出样本，只可评价“风险提示是否阻止新增买入”的独立任务，不能与持仓退出 precision/recall 混算。

上海、深圳 2026 年修订交易规则文本的 3.1.4 均写明：买入证券在交收前不得卖出，但实行回转交易的品种除外。上交所发布通知写明新规则自 2026-07-06 起施行，但同一官方页面的元数据仍显示“尚未施行”；因此逐日期回放必须核对该日实际有效版本、暂缓实施条款和证券品种，不能只依据页面状态标签。无论如何，退出规格必须以账户可卖数量及证券品种为准；具体账户还应核实券商返回的可卖数量。

### 3.2 预测、告警、委托、成交的时间顺序

每个样本冻结：

1. decision_at / forecast_at：完整特征已可见且模型输出的时间；
2. bar_end_at 与 bar_first_seen_at：构成决策的 K 线结束及首次收到时刻；
3. alert_at 与 alert_version：告警实际生成时间、风险概率/理由和冻结阈值版本；
4. order_eligible_at：持仓数量可卖、市场处于有效申报时段且告警/系统延迟已过去的最早时间；
5. order_at、fill_at、fill_price、filled_qty：委托和成交；未成交、部分成交、撤单、拒绝均保留原因；
6. event_target_at 与 observed_through_at：固定风险观察期限及标签实际完整观测的时间。

同一根 5 分钟 K 的收盘价若用于生成告警，不可同时作为告警后的卖出价。最早成交必须从告警信息实际可用后的可交易报价/成交开始。仅有 OHLCV 时，用下一可交易 bar 开盘价做敏感性模拟也只能标为粗略模拟；它不是实际 fill，也不能估计队列、买卖价差或冲击。收盘后告警没有当日卖出机会；下一交易日开盘跳空和开盘是否可卖必须保留。

### 3.3 午休、收盘、目标期与未来路径

- horizon 必须以交易所日历和可交易分钟定义，并保存精确 target_at；午休不算作可交易分钟。
- 不把越过午休/收盘的固定期限静默顺延到下一根 K。若目标超出本交易日，分成“同日盘中风险”与单独预注册的隔夜风险任务；缺少对应定义时记为 outside_session/协议不适用。
- 风险事件标签窗口从预测可用时点 `forecast_at` 开始，至预先固定的 `event_target_at`；不得把标签起点推迟至 `order_eligible_at`，否则预测/告警后、可委托前发生的风险会从风险分母中消失。执行窗口另从 `order_eligible_at` 起算。若事件发生在预测/告警可用之后但早于最早可委托时点，仍保留 `adverse_event`，另标 `event_before_eligibility`，不计可行动提前量或已避免损失。若研究目标确实是“可委托时点之后的剩余风险”，须将其作为独立条件目标预注册，并单独披露 eligibility 之前的风险事件。未来 OHLC 只用来生成已成熟结果标签，不进入告警特征。
- 若用下行障碍/固定观察期限，障碍阈值和风险预算须在独立开发/校准期或产品风险政策中预先定下；本报告不发明百分比阈值。未来路径先触及下行风险障碍、先触及上行/恢复障碍、期限内均未触及要分别编码。5 分钟同一根 K 同时触及上下障碍时，OHLC 无法确定先后，标记 ambiguous_bar_path 或用预先冻结的保守规则，不能事后挑对策略有利的一边。
- 目标 bar 缺失时不以相邻 bar 替代；若目标时刻尚未到是 pending，到期后行情不可得是 matured_missing，并记录行情源/原因。pending 不能进成熟分母，也不能当作成功或失败。

## 4. 标签和执行状态的双层定义

不要把市场风险事件和“能否卖出”压成同一标签。

### 风险事件标签

每个持仓 episode × 决策时点 × horizon 有独立状态：

- pending：事件窗口尚未成熟；
- adverse_event：成熟窗口内按冻结障碍规则发生目标下行风险事件；
- no_adverse_event：完整窗口已观察、没有目标风险事件；
- matured_missing：窗口已过但所需目标行情缺失；
- outside_session：预先定义的期限不落在该任务允许的交易时段；
- ambiguous_path：bar 内障碍先后不可辨认，未采用预先规定的保守标签。

只有 adverse_event/no_adverse_event 是该期限的二元成熟标签。其他状态需要按原因披露，不得编码为中性、无风险或预测错误。

### 执行状态（与风险事件正交）

记录 sellable / blocked_T1 / suspended / limit_locked / quote_missing / order_rejected / partial_fill / filled 等执行状态、数量与时间。若触发了风险事件但持仓无法卖出，仍保留“风险事件”标签；不过该条不能计为已避免损失。跌停封单、停牌、无可执行报价、账户无可卖数量等只能成为不可成交原因，不可假设按理论止损价成交。涨跌幅限制须按交易日、板块、风险警示状态及规则生效期确定，不可把固定比例套用全部历史证券。

## 5. 固定比较方案与报告指标

### 基准

主比较固定为同一持仓 episode 在相同观察期的**无告警继续持有**。候选告警必须与该持有基线在完全相同的持仓、决策时刻、可卖数量和成熟标签上配对。若加入简单固定风险规则，应在新评估窗开启前预注册为单独基线；不得看锁定窗结果后补充或替换。

新买入意向另以“无告警新增买入/不作退出”作为不同基线，报告是否避免新增仓位；它不能与已持仓退出效果共用分母。

### 必报指标

- **数据与覆盖**：eligible position episodes、unique securities、unique trading days、可卖持仓数量、告警数、pending/matured_missing/outside_session/ambiguous 分母、T+1 阻塞比例、停牌/涨跌停/缺报价比例、每种执行状态的成交数量。分母按 horizon 和市场分别列出。
- **风险识别**：风险事件发生率、episode-level precision/recall、漏报事件数/比例、误报告警数、每个 eligible position-day 的告警数与覆盖率；同一事件连续告警去重规则须预先冻结。
- **提前量**：分别报告从 `forecast_at` / `alert_at` 到首个目标事件的检测提前量，以及从 `order_eligible_at` 到事件的可行动提前量。若事件先于 `order_eligible_at`，保留事件标签并标 `event_before_eligibility`，可行动提前量记为不可行动（不得当成正提前量），该记录的已避免损失为零。无事件的 false alarm 不应虚构 lead time。
- **避免损失与机会成本**：在真实/模拟成交价格、可卖数量、费用和滑点后，比较告警策略与持有基线的净 P&L、最大不利变动/回撤及尾部损失。另报提前退出后至同一固定 horizon 的反弹/机会成本。仅在可执行 fill 的数量上计算“已避免损失”；未成交部位按仍持有处理。
- **概率质量**：若告警输出概率，对成熟的同一 position-decision 行报告 Brier/LogLoss、可靠性分箱及箱内样本数；概率分数不能替代识别指标或成本后效用。
- **不确定性**：对按日期配对的差值按整交易日作区块/聚类不确定性；持仓重复和同日横截面相关不能按 bar 行独立处理。按市场、持仓类别和主要风险场景分层，但稀疏组标 N/A/样本不足。

## 6. 预注册、最低样本与失败退出

### 分割和冻结

- 生产方向、点位门控继续冻结；本报告不授权上线退出信号。
- 新研究须先冻结风险事件定义、告警逻辑/阈值、成本、委托时序、去重窗口、持仓范围、主指标、固定基线、缺失规则、代码/规则/模型哈希和数据 manifest。
- 按日期时间顺序分训练、校准和最终锁定验收。校准期只确定一次概率变换/阈值；最终期不能改阈值。所有事件标签需按 target_at purge 跨越分界的样本。
- 已查看过的 2025–2026 历史窗口只作探索/数据契约核查，不能称新盲测。最终确认需未来未查看日期；滚动开发结果若用于选规则，后续仍需新的锁定窗。

### 最低样本不能从现有行数直接设定

现有 modern 只有一个交易日的 260/220/160/40 个概率评分行，modern 方向、点位、持仓退出、成交结果的可用分母为 0；这不足以估计下行事件率、告警 precision/recall、日期方差或成本后差值。旧模型 +15/+30 的 140/80 个方向/点误差行不是风险事件分母。

因此不把选股报告中的“300 事件/60 日”或预测校准计划中的日数直接移植为退出策略门槛。新窗最低事件数和交易日数需在看最终结果前，根据独立校准期估计的风险事件发生率、日期聚类和预先声明的最小有价值风险下降幅度，完成配对效能/区间精度计算并冻结。当前缺基线事件率、日期级方差、真实持仓 episode 和独立风险样本，现阶段不能给出有依据的固定数字。数据完整性最低条件则可确定：每个入组 episode 和每个 horizon 必须有明确状态；成熟分母只能含 adverse_event/no_adverse_event，无法审计状态的记录不能进入确认验收。

### 失败/停止条件

出现以下任一情况即为 NO-GO/停止晋级：

1. 风险事件阈值、观察期、是否适用于已有持仓/新买仓位或告警去重规则在看锁定结果后才确定；
2. 预测时间晚于特征可用时间，目标窗口不完整，或者 pending、成熟缺失、盘后目标、bar 内路径歧义被混为普通无风险/失败；
3. 只有现代 Brier/区间分数或旧方向 hit，没有持仓—告警—可卖数量—成交/未成交的逐条连接；
4. 结果依赖不可成交价、跌停/停牌期间假想成交，或将当天新买入普通 A 股记为同日成功退出；
5. 相对无告警持有的成本后净风险下降不为正，或日期配对区间不能排除零/无改善；收益改善仅来自极少覆盖、过多误报、漏掉重大风险或不可成交样本；
6. 标签成熟分母或独立交易日/事件样本未达到预先通过功效/精度计算冻结的最低要求；
7. 最终锁定窗被用于继续改阈值/特征。此后只能另等新未来窗口，不能把重用窗口重新称为样本外。

## 7. 最小新增字段与当前 no-go 条件

### 需新增或外部取得的最小字段

- 运行/决策：run_id、decision_id、position_episode_id、模型/规则版本及 hash、预测/告警时间、alert_reason、风险概率、阈值版本；
- 点时输入：bar_end_at、bar_first_seen_at/available_at、source/cache/stale、输入行/特征 hash、feature_asof_at；
- 持仓：position/lot 标识、证券类别、opened_at、qty、当时 sellable_qty/未交收数量、成本基准、账户/模拟账户类型；
- 目标：horizon、固定 target_at、观察完整到 observed_through_at、adverse/no-event/missing/outside/ambiguous 状态、障碍/事件定义版本、目标 bar source/version；
- 执行：order_eligible_at、order_at、order_type/price、requested_qty、filled_qty、fill_at/price、fee、slippage、撤单/拒绝/锁板/停牌/无报价原因；
- 结果：相同持仓基线与告警政策的净 P&L、MAE/MDD/尾部损失，以及退出后固定期限的反弹机会成本；指标由同一冻结执行口径派生，不覆盖原始快照。

### 当前结论

**策略信号：NO-GO。** 当前项目能显示风险诊断文字，但显式 exit_signal=false、stop_reference=None；modern 方向/价格输出分母为 0，现有持仓结构也没有可卖数量或告警到成交的连接。不得让当前 5 分钟模块生成真实卖出指令或宣称减少回撤。

**隔离研究：有条件 GO。** 只有先具备逐条点时输入、持仓及可卖数量、成熟风险事件状态和可执行报价/成交（或明确降级为 bar 级模拟），并在锁定新日期前预注册所有门槛，才可以启动影子标签观察。该报告本身没有启动此流程，也没有新增授权数据。

## 一手依据与适用边界

- [上海证券交易所《交易规则（2026年修订）》](https://www.sse.com.cn/lawandrules/sselawsrules2025/fund/trading/c/c_20260424_10817739.shtml)：发布通知载明自 2026-07-06 起施行，附件 3.1.4 写明交收前卖出限制（回转交易品种除外）；但该页元数据同时显示“尚未施行”，故报告保留该状态冲突，要求验收前核对当期有效版本及暂缓实施条款。
- [深圳证券交易所《交易规则（2026年修订）》PDF](https://docs.static.szse.cn/www/lawrules/rule/trade/current/W020260424690713155663.pdf)：3.1.4 有相同交收前卖出限制；2.3.2 规定交易时段，且 2.3.3 说明交易时间内停市不顺延。按交易日有效版本和个股实际状态建模。
- 仓库代码定位：data_store/schema.py 的 paper_order/paper_position/paper_trade/paper_equity_curve 与 intraday_forecast_snapshot/intraday_prediction_sample；webui/services/intraday_prediction_service.py::_label_mature_samples；analysis/intraday_entry_review.py 的 trade_levels 输出；analysis/intraday_calibrated_model.py 的 exchange direction gate。规则状态与来源时间需以运行日期的交易所正式文件核验。

## 完成说明

本报告只补充 R3 的退出标签与可执行验收规格；没有执行评分、回测、训练、采集、数据库查询或代码变更。R2 的 0 分母与已有存值都沿用原报告，未重算。

