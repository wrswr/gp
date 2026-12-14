# Lumo Trade 研判后续路线与未接通环节

2026-12-04。以当前工作区源码、已有任务卡和验收存档为依据。文中分别标明已实现、尚待接线/验收，以及基于原契约提出的新方案。测试名称是后续回归入口，本轮未执行测试、线上请求、采集或训练。

## 1. 批量 B0/B1 与 KG 的解耦

### 为什么当前没有模型就两列都不出结果

`DailyReviewBatchService.run()` 先冻结完整名单、可执行名单、原始提交 token 和候选模型绑定，然后为每股写 started 和 terminal。候选模型 ID 为 None 时构造 `candidate_diagnostics.status=not_configured`，内层 `factor_model_score.status=unavailable`、`reason=candidate_model_not_supplied`，直接跳过 runner。注释明确指出目的是省掉只为比较基线而获取/重算约 500 根 bar 的成本，因为基线不会改页面研判分或同身份五日频率。这是目前批量候选编排的取舍。P3/P4 合同没有规定确定性 B0/B1 依赖 KG，亦没有找到把 B0/B1 永久限定在单股 preview 的条款。

`webui/core.py` 注入的是 `ReviewOrchestrationService.run_review`。该服务在生成、验证和保存正式预测后才进入候选模型加载、诊断和候选归档分支。无模型时它可以照常跑正式计算，并跳过 KG 模型归档。单股 preview、正式应用路径、批量共用的编排要分别看，避免把 preview 返回的临时情景等同于已经写入正式仓储的快照。批量默认只生成所选模型的正式输出，B0 和 B1 都要生成时应以独立模型身份归档。B0 的零收益是基线定义，B1 是未校准情景。

页面 `build_daily_candidate_slot()` 已独立抽取 `daily_forecast`、第三期限 point_return、预测保存状态和候选状态。跳过 runner 后没有 `daily_forecast`，因此显示 `no_output/daily_forecast_not_generated`。另外，当前候选页面优先取内层 `factor_model_score.status`，所以即使外层是 `not_configured`，内层仍可能令 UI 显示 `unavailable`。若要准确展示，应显式保留「未配置」和「已配置但加载/准入失败」两个状态。

### 可落地的解耦方案与验收

1. 给批量 runner 受控的正式预测计算意图。正常可执行的当前股票，无论是否绑定候选均可尝试从**同一冻结本地输入**运行基线。分别记录行情资格、基线计算、正式保存和 KG 模型的状态。可先复用现有 runner，显式关闭缺模型时无必要的 KG 工作。若吞吐不足，使用已有 P1 快照/hash 复用、预读和限额，有单独的未调度原因。不要以模型配置作为算力开关。
2. 进入正式基线前重核主板非 ST、正式本地 P1、已完成 QFQ、已知复权基准、源的实际许可、带时区时点、目标日历与可得时间。现有 `run_review` 还有候选专属的 scheduled snapshot 可得时间检查。拆分后应明确哪一层验证正式输入截断，不能依赖候选分支碰巧才检查。市场数据缺口应返回具体 data reason。隔离上一轮发现的 `LUMO_ON_DEMAND_ADAPTER_REFRESH` 预采集分支，否则 cohort 的 `scheduled_local_snapshot_only` 仍不成立。
3. 保留 `_terminal()` 的候选语义。它校验候选诊断、候选归档持久化回执、forecast/event ID、摘要和 request_id 绑定。正式有输出、候选未配置时，正式状态可用而候选 terminal 仍为 no_output；不能把正式成功计入候选命中分母。为正式链另记状态/原因/模型/forecast ID/hash/保存回执。候选异常不可抹掉已生成的正式结果。计算成功、存储失败须分别展示。
4. 保留唯一执行 roster、原始 token、cap 排除、不可变事件及幂等/重试。当前调用方的 executable list 来自实际结果表，若要求「评分失败但正式 P1 合格也能生成」则需明确由独立资格谓词形成基线执行 roster，不能利用得分、推荐名单筛掉下跌或低分股，也不能静默扩大历史/仅采集请求范围。历史批量现有短路继续要求显式 PIT，不能用当前行情套历史参数。
5. 单测矩阵：无 KG + 可信输入 → 基线有 ID 并可读回，候选未配置；无 KG + P1/日历缺失 → 结构化拒绝且无伪造值；已配置但 loader/归档失败 → 基线结果保留；B0/B1 同输入引用一致、各自模型身份不同；cap、历史、仅采集、ST 和迟到快照 → 明确原因且无隐式联网；写失败、重试、事件篡改和重复请求 → 保持不可变；渲染时低分与下跌可见并清旧状态。回归入口包括 `test_daily_review_batch_service.py`（名单、历史、事件、local-only）、`test_daily_forecast_*service.py`、`test_daily_forecast_repo.py`、`test_daily_forecast_api_contract.py`、`review_home_regression.cjs`。重点补一条真实 core 装配的无模型路径，不能只测注入 stub。
6. P4a 历史任务卡的“当前富客户端强刷新”是当时单独 API 的入口约束，不能套用到后来冻结的批量 local-only cohort。两类请求的输入政策须分别持久化。同批基线输出只会完善三日状态，不会同步解除五日或正式推荐拦截。

## 2. 待开发、待接线和待验收的全景

### 优先顺序与交付标准

| 阶段 | 工程状态与目标 | 输入 → 输出 | 准入及验收 |
| --- | --- | --- | --- |
| 1. 恢复数据边界（W0/W1、P1） | 权限、行情契约、PIT 和本地快照已有实现；收口按需补采、板块实时回退和未核验观察 | 授权证据、交易日历、目标日身份、QFQ/raw 观测 → 完整性、时点、源合同、hash、原因 | 权限以实际用例核对，迟到/未知/未来/冲突拒绝；盘后由适配器写、页面由同一快照读。还须真实样本核验数据边界和速率 |
| 2. 盘后任务与可观测（W2 的运行验收原则、P4） | 实现已有调度/状态；恢复经批准的正式运行，记录批次缺口、自动重试与恢复 | roster、锚时点、源配置 → 逐股/来源终态、快照与分母 | 单股到小批再扩大，验证连续运行、任务重入、超时、重复和崩溃恢复。W2 文档的 200 股/连续五交易日是原盘中采集专项外部门槛，不能宣称本页面三股验收已经覆盖 |
| 3. 共用因子与正式三日（P2–P4） | P0 共用计算、P3 B0/B1 和不可变仓储、P4 编排、页面已有；待完成本轮建议的无候选批量解耦及统一展示 | 同一合格 P1 日线、可信日历 → P0、三期限价情景、forecast ID、标签/事件 | 计算/读回相同，缺日历不猜日期，读取原档不联网重算，页面所有真实入口校验状态/迟到响应。B1 区间仍未校准 |
| 4. `input_model_admission`（建议新增的输入契约） | 上轮审计提出的命名，未找到同名权威已落地合同。用版本化接口取代 `_p0_evidence` 重推准入 | P1 hash 和来源引用、已核实 QFQ 锚、分析/训练用途权限、PIT、完整因子窗、特征版本、模型身份 → eligible + 逐项原因 + 冻结证据 | 任何许可/时钟/特征身份无证据即拒绝。计算可得、研究可展示、可训练、候选推断分别授权；按场景核验来源合同。负向覆盖 missing/false/provisional/late/hash mismatch 等，旧输出默认拒绝 |
| 5. T0–T3 真实档案与检索 | T0 盘点、T1 权限/时点/仓储、T2 事件证据链、T3 双路检索有隔离实现；缺逐行来源时间、修订链、完整官方文本和目标日行业/证券池 | 公司/板块关系、原文、行情及修订 → PIT 查询、证据 ID、出处、冲突及检索快照 | 允许历史截断内容、片段能回链原文、展示/训练权限对应。从旧档数量和隔离 fixtures 无法推断真实覆盖 |
| 6. T4 账本与自动化 | `freeze_trial`、`freeze_universe_roster`、预测/因子/运行账本、`fit_trial_candidate()` 与试验 API 已具备；待做合规的无人值守编排。解除有问题的旁路模型绑定，原纪录保留 | 冻结 trial/roster/code manifest，因子观察、forecast_snapshot、到期 label_event 的精确 revision/hash → 训练装配报告、排除分母、trial 权重快照 | 以已有 Fit API/服务为唯一训练入口，拒绝时间、权限、目标、ID 或 revision 不符者。先只读判断充分性，再离线幂等 fit，审批前不自动改运行绑定。以重复触发、样本不足和素材篡改测试。120 股/10402 行直接 OHLC 拟合旁路不算合格 |
| 7. T5、T6 与 T7 | T5 负责成熟实绩与配对评价，T6 负责统计方法/证据与晋升门，T7 负责研究 API/UI、灰度和运行接入；概率校准是独立研究工作 | 同一批 B0/B1/候选和成熟标签、固定日期块、预注册指标、阈值、独立确认集 → 配对报告、覆盖/拒判、方向误差、校准诊断、晋升证据 | 记录缺失/未成熟/中性/拒判和全分母，禁用同样本反复择参。概率发布还要独立校准与确认（如可靠度、Brier/log loss）。已有 `get_factor_promotion_evidence` / `record_factor_promotion_approval` 和研究端点，审批必须绑定实验、版本、评价及证据。早期隔离档案的 N=0 是其记录范围，不能直接当当前库实时计数 |
| 8. 70/20/10 样本外验证和榜单 | `decision_framework.py` 当前研究身份。该项与 KG T4/T5 各自验收 | 冻结评分 manifest、目标日非 ST roster、完整五日及有效对照 → 同日同池排序/收益、覆盖和完整分母、独立确认报告 | 按 W4 保留历史股票池与覆盖，固定 baseline、时间分割、成本假设及批准身份。有证据后才版本化设置 `validated_oos`。榜单同时要求原筛选、完整、默认分数≥70、风险≤60、加权覆盖≥60%、短线退潮不拦截，证据政策 v1 还需五条有效支持。研究候选或一次历史收益不能替代 |
| 9. 历史列表索引化（性能后续方案） | 摘要与按 ID 详情已接入，mtime miss 仍整文件解析。索引化属于建议，未核实有已冻结迁移合同 | 已存 JSON、id/排序键、行摘要和独立详情 → 稳定游标、按 ID 寻址、可重建索引 | 保留旧记录、身份、排序和反馈/删除行为。考虑 SQLite 索引或独立物化摘要，迁移对账总数、hash、并发写读、损坏恢复和回滚。用冷/热路径分别测体积和耗时。P3/KG 原账本继续独立 |

W3 侧重预测及标签的证据；用于本页面时承接其时间分割和成熟评价思想。W5/W6 的交易执行、库存与成本/退出，W7 的迁移构建上线归属相邻工作包。它们可提供成本或发布验收证据，不能借研判页面批次开通交易。五日合法回放与结构因子路线见第 4、5 节。以上是该页面和直接支撑链的库存盘点，不把仓库里每份研究备选都列为承诺上线项。

## 3. 信息组已实现工具和真正缺口

| 维度 | 已有入口 | 尚需证明或补写的环节 |
| --- | --- | --- |
| 官方公告（事件 35%） | `scripts/backfill_eastmoney_review_announcements.py` 把东财发行人列表写入资讯观察/缓存。 `data_store/public_news_adapter.py::_cninfo_announcements` 调 `webui/services/platform_rating_service.py::_fetch_cninfo`，验证净证券代码、披露日期和官方 PDF 域 `static.cninfo.com.cn`，并行用 `pypdf` 提正文，正文证券代码匹配后标记。聚合层可合并同事件，`NewsSentimentCollector` 透传官方文本，`news_verification.py` / `_score_events` / `review_evidence.py` 再处理方向、时效及支持计数 | 文本抽取空、扫描 PDF、发行代码只在附件/版面、公告主体/联署对象冲突、正文仅提及本股、只有标题、原文时间/接收时间缺失应各有原因。「正文含证券代码」是当前一个筛选门，不能自动证明发布主体或方向。建议录入公告 ID、发行人身份、官方来源、PDF/hash、正文证据段、发布时间、首次接收、修订及判定结果，按实际授权采集和保留可重放证据。对无时间的日期级记录只用适用的盘后截断策略 |
| 目标日行业（板块 15%） | `scripts/import_pingan_industry_mapping.py` 导入行业映射观察；`scripts/backfill_verified_sector_metrics.py` 用目标日映射、前一交易日、可核对 QFQ 成员对、资金及覆盖构建并发布 `sector_daily_metrics`/lineage；旧 `backfill_sector_series.py` 提供序列入口。评分 `_score_sector_sentiment` 优先本地 verified 结果，另有当前东财板块分页 | 先核每个目标日行业成员、样本数、可比交易状态和观测时点。新下载的一张行业关系不能回填所有历史。补录生效范围、可得时钟、前日/当日对齐及覆盖分母。行情适配分页校验总页/总行/去重，上游断页不缓存为完整。历史禁用没有 PIT 的实时回退。板块截面和行业成分各自可过门 |
| 龙虎榜（10%） | `data_store/dragon_tiger_adapter.py` 有东财按页和新浪按日两条源，统一采集 merge_all；`dragon_tiger_list_repo.py` 为全榜事实表，`dragon_tiger_repo.py` 为机构详情；`analysis/institutional/dragon_tiger_list_provider.py` 有 Tushare 回填；`InvestorSentimentAnalyzer` 和 `_score_dragon_tiger` 区分 `verified_empty`/partial/失效 | 已有源返回状态和 verified_empty 分支仍需核真实性：东财有页数上限和提前退出，不能仅凭 adapter 成功或个股过滤后零行宣布全国全榜完整。建议逐日持久化 receipt（交易所/市场范围、预期与实际页/条、分页最终水位、市场日历、发布时间+接收、source/hash），覆盖全榜、已验证真空、断页、限流及源冲突。先验全榜再按证券过滤，已证实未上榜与抓取失败分开。是否将已证实无上榜计中性应以评分契约中 verified_empty 分支为准，不凭状态名加分 |
| 情绪代理（30%） | `investor_sentiment.py` 做多源观测、`score_base_basis` 和 `partial/unavailable`。评分接受真实基线且有限分值的 partial | 补接目标日起可审计的输入，如资金代理或同期交易上下文。每项携带来源、原单位、时钟和可用窗口，重复消息/资金线索的权重相关性需评估。仅默认、陈旧或聚合全市场值不能为个股增加有效权重 |
| 基本面（10%） | 旧三股样例有可计分分项 | 保持估值日期与财报披露时点校验，不将 10% 当固定底分 |

**为何旧批只有 10%。** 12 月 3 日三股报告显示基本面一项通过；聚合公告约十条但方向原文/主体核验后为零，板块、情绪、龙虎榜在当次截止未命中可用输入。这个结果可以解释旧批，不能拿来判断 12 月 4 日全部供应商或本地库实时状态。应针对每个锚点记录到源、整理、原文、PIT、方向、实际计分的分阶段计数，明确是哪一环掉数。

**达到 40% 的可计算路径。** 有效基本面 10% + 真实情绪 30% 正好到门。真实事件 35% + 基本面 10% 到 45%。板块、龙虎榜和基本面相加只有 35%。因此先打通可连续交付的官方公告证据和真实情绪代理，板块和龙虎榜并行补覆盖。资讯入库有真实材料也可能无可评分方向，五条推荐支持、信息覆盖、总覆盖 60% 和研究验证是独立门。验收应以多日固定股票池的合规覆盖比例、分项拒绝原因和允许为空的表现为准。不能承诺每股每天发生足量公告。

## 4. 五日同身份频率的积累与 PIT 回放

### 当前已有哪一种，以及缺哪一种

- **真实保存 + 标签结算已存在。** `multi_day_decision_repo.py::save_decision_snapshot` 冻结批次、成员、输入和 assessment；`record_outcome` 追加收益修订。 `scripts/backfill_matured_decision_snapshot_outcomes.py` 顶部明确是 outcome backfill。要求已有完整研判和核验过的 scorer manifest、可配对 QFQ 基准、实际同口径行情及官方其后五个交易 session。它读已有研判，补真实结算，不生成缺失历史分。EOD 调度已有调用该脚本的代码路径。
- **当前统计入口已有同身份过滤。** `ScoringHealthService.load_matured_research_direction_history` 和 `directional_forecast` 核对成熟标签、`score_contract_version`、`scorer_manifest_hash`，再按有效可比 cohort/覆盖与档位筛选。锚点、结束日和接收/可用时间应符合 as_of。优先同股 20 条，否则同档至少 30 条；记录身份不匹配、还未成熟和缺标签分母。旧报表导入或历史统计服务常见 return_5d 字段，不能凭列名绕过同身份或源核验。
- **有 PIT 回放协议和其他实验，未发现当前完整版五日评分回放已接入。** `analysis/point_in_time_contract.py` 定义历史锚点输入与不可评估状态。 `analysis/batch_processor.py::_build_non_evaluable_pit_result` 对未接通历史数据返回 `historical_replay_sources_not_connected`，并不调用当前评分器。 `docs/acceptance/pit_historical_replay_contract_2026-10-22.md` 记录原则。 `scripts/research_c6_f4_extended_p3_replay.py` 是三日 P3 研究回放，明确标记 retrospectively reconstructed。旧技术回测、历史报表和 H3 研究 replay 都不能直接生产同身份 70/20/10 H5 样本。

### 怎样合规实现以及可否混算

冻结历史目标日的主板身份与可执行名单、目标日日历和当时已可得的 QFQ/资讯/板块/龙虎榜/风险输入。历史重建要求来源/公司行动版本可核验，写清 `decision_at`、`feature_cutoff_at`、源可用/收到时刻及**真实重放生成时刻**。使用相同版本的纯计算接口重算且冻结代码、评分策略和有效因子覆盖，缺失则写不合格槽，禁止联网用当前结果补。有同一 score hash 仍必须保留研究来源身份，例如 `origin=retrospective_replay`、reconstruction/roster/输入 hash 和资格说明；prospective 则保留真实发出时间、当时观察、预测快照和后到标签。第 5 个官方交易 session 或其他目标版本必须写清停牌、缺 bar 和未成熟分别怎么计入。仅用到期以前知道的资料重算分数，在锁分后独立附标签。未来 bar 可以用来结算，不能参与特征或样本挑选。

默认分别报告、分别计 20/30，研究回放可以有单独频率和敏感性报告。即使公式和身份相同，回放仍面对档案幸存者、来源历史修订、运行时配置/选择偏差。未来只有经过明确批准的共享分母协议及版本、证明两域可比、保留各自分子分母并去重同一 code/anchor 时，才可以另报混合研究结果。实时前瞻、独立确认和晋升分母仍依据其原协议，回放不得冒充当时在线生成。

## 5. W 哥结构因子如何进入 KG 或正式研判

### 当前真实接线和影响

`analysis/factors/daily_structure.py` 是 `daily-p1-structure-v1`。原评分器计算结构数据，经 `webui/core.py` 透传给 Card 5B；保存结果缺这些旧字段时 UI 明示。 `analysis/short_heat_assessment.py` 已读取 TPO 上沿偏离、缩量受阻和顶部钝化/确认，将它们加入过热/转弱线索。由于短线热度可影响风控或推荐，此链在行为上可能改变结果，即使 70/20/10 主公式及 P0 注册表原封未动。需要单独测短线门的增量和重复计票。 `scripts/eval_daily_structure_candidates.py` 提供只读历史关联评估入口，文件存在及正向样本结果均不能证明有独立样本外增量。日线 TPO 由日线价格范围等构造，须标为日线近似，除非另有真实分时价位停留分布来定义 Market Profile。`daily-p1-v1` 在本问题中是示例版本名，需先确认版本注册并避免与 P1 输入合同、已有 `daily-p1-structure-v1` 混淆。

### 开发、研究和批准

1. **冻结因子定义。** 每个因子单一公式和版本，登记输入频率/字段、复权基准、窗口、量比单位和异常政策。TPO 说明价格分箱、区间/价值区、并列 POC、无量及边界；TD9 说明 C[t] 与回看收盘比较规则、平手/中断、钝化和确认条件、右侧确认可知时间；缩量滞涨区分单日未完 bar、停牌、极低成交及压力位。分钟版必须独立合同。
2. **实现证据和共享计算。** 保持纯函数输入与输出，测试窗口、边界、长短序列、重复日期、冲突、未确认 bar、非有限数和 future mutation。因子 observation 带定义版本、输入记录哈希、锚、来源、发布时间/接收及可用性。沿 P0、P1 及 KG 已有 registry 和账本方法扩展，用明确的新 factor set 版本与可见缺项，旧 P0 权重不能兼容填新字段。
3. **先做同输入消融。** 在同一日期与证券池比较基线、单因子、组合、仅退潮门、完整新集，报告相关性、覆盖变化、相同市场样本的方向/排序/风险误差、拒判和有效交易成本。分开 H3 与 H5 目标。预登记窗口/阈值和分母，用时间顺序训练/验证/隔离确认并处理标签窗重叠，按日期块及风格报告增量，避免在已看过的样本反复择参。
4. **进入 KG 路线。** 注册因子定义后，冻结 trial/spec/roster、代码哈希、特征集、缺失政策及候选目标；使用 T4 权威精确装配与训练，随后按 T5/T6 做成熟标签配对、校准及审批。在候选有效观察期保持独立候选输出，校准未知时仅出分/方向或拒判。已有 promotion-evidence/approval 针对绑定身份，审批与运行 release 是两件事。
5. **进入正式研判路线。** 先明确变更位置是诊断、风控、某个技术分项或改组权重。后两类需要版本化评分合同、manifest、同身份频率分组及推荐更改审批；风控变更也应冻结门版本并做假阳性和排除统计。对 70/20/10 的正式分保留同一旧版对照，跑真实 PIT 历史和未见日期确认。灰度双轨时只对照，不覆写旧快照；通过拟定的样本外门和人工批准后绑定发布版本，可回滚到原绑定。不能将 KG 候选晋升直接传递到正式分或推荐，反向同理。

### 主要核对资料

- [批量服务](E:/lumo-trade/webui/services/daily_review_batch_service.py)、[研判编排](E:/lumo-trade/webui/services/review_orchestration_service.py)、[页面槽位状态](E:/lumo-trade/webui/services/daily_candidate_slot_service.py)、[批量服务单测](E:/lumo-trade/tests/test_daily_review_batch_service.py)。
- [P1 输入](E:/lumo-trade/docs/implementation/INTEGRATION_P1_TASK_CARD_20261027.md)、[P2 因子](E:/lumo-trade/docs/implementation/INTEGRATION_P2_TASK_CARD_20261027.md)、[P3 库与基线](E:/lumo-trade/docs/implementation/INTEGRATION_P3_TASK_CARD_20261027.md)、[P4 页面编排](E:/lumo-trade/docs/implementation/INTEGRATION_P4_TASK_CARD_20261027.md)、[W0–W7 真实验收边界](E:/lumo-trade/docs/implementation/W0-W7_EXTERNAL_ACCEPTANCE_GATES_2026-10-26.md)。
- [KG 执行计划](E:/lumo-trade/docs/implementation/LUMO_KG_MULTIFACTOR_EXECUTION_PLAN_20261108.md)、[KG 进度与隔离证据](E:/lumo-trade/docs/implementation/LUMO_KG_MULTIFACTOR_PROGRESS_20261108.md)、[KG fit/晋升服务](E:/lumo-trade/research/knowledge_graph/service.py)、[KG 试验 API](E:/lumo-trade/research/knowledge_graph/api.py)。
- [官方新闻适配](E:/lumo-trade/data_store/public_news_adapter.py)、[板块指标构建](E:/lumo-trade/scripts/backfill_verified_sector_metrics.py)、[龙虎榜适配](E:/lumo-trade/data_store/dragon_tiger_adapter.py)、[12/03 三股验收](E:/lumo-trade/docs/acceptance/e2e_self_test_and_data_gaps_2026-12-03.md)。
- [历史回放 PIT 口径](E:/lumo-trade/docs/acceptance/pit_historical_replay_contract_2026-10-22.md)、[补已存研判的五日结果](E:/lumo-trade/scripts/backfill_matured_decision_snapshot_outcomes.py)、[五日同身份统计](E:/lumo-trade/webui/services/scoring_health_service.py)。
- [结构因子代码](E:/lumo-trade/analysis/factors/daily_structure.py)、[短线热度使用方](E:/lumo-trade/analysis/short_heat_assessment.py)、[结构研究评估](E:/lumo-trade/scripts/eval_daily_structure_candidates.py)、[12/04 A–F 审计](E:/lumo-trade/docs/acceptance/codex_audit_reply_2026-12-04.md)。
