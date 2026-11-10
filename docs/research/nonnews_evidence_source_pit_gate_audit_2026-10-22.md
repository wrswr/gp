# 财报、资金流与龙虎榜证据来源/PIT准入只读审查（2026-10-22）

## 审查范围与结论

本审查只读检查隔离副本 `E:\lumo-trade-lab-20261022` 的源码、数据结构和现有验收文档；没有访问生产数据库，没有修改源码，也没有运行测试。相关业务采集器与通用来源分类器和生产基线一致；`analysis/review_evidence.py` 在实验副本有 PIT 扩展，生产基线尚无该扩展。`analysis/point_in_time_contract.py` 在生产路径没有对应文件。

**结论：存在一个来源类别准入不一致，以及一个当前调用链未启用 PIT 的数据接入缺口。** 非新闻三类记录有来源标签、链接和日期时，可在普通模式被计入支持依据；即使被新闻分类器标记为“未识别/待交叉核实、`is_verified=false`”，也不会自动成为排除原因。PIT 校验在实验副本中会对显式启用 PIT 的 bundle fail-closed，但当前直接调用 `build_review_evidence()` 的调用点都使用默认 `point_in_time=False`，没有把该 PIT 约束接到当前页面和批处理证据。不能据此说已发生预测泄漏或所有记录都不真实；能确定的是目前的证据计数不足以证明来源类别有效，也无法证明历史决策时已可得。

源码指纹：实验副本 `analysis/review_evidence.py` 为 `57e8993c7ee7dbc25ee849b5facbc1ce613fb4a0b10571964f748bf70f04791e`；生产基线及 `LAB_BASELINE_SHA256.csv` 初始拷贝为 `5cf13683409a05d71cf7938aed1ee2093aa4bdc40c2151f80d435f7e59bcfb1b`。差异是实验副本加入 PIT 参数、可得性元数据、PIT 支持重验；本审查不把它误报成生产逻辑。`news_verification.py`、`stock_push_service.py`、财报和情绪采集器的实验副本与基线哈希一致。

## 三类非新闻输入的实际字段

| 类型 | 采集/构造字段（隔离副本源码） | 可见时间与关联情况 | PIT缺口 |
|---|---|---|---|
| 财报 | `analysis/fundamental_data_collector.py:487-538`：从东方财富接口取最新报表；输出 `data_source`、`source_url`、`published_at`（`NOTICE_DATE`/`NOTICE_DATE_NEW`）、`report_date` 和指标。`analysis/review_evidence.py:219-229` 用报告期/同比值构成一条记录，来源标签为 `financial_report`。 | 报告期与公告日期均可能存在；链接按当前代码生成个股页。输出中未见系统采集时间、供应商数据版本、响应体哈希、逐行证券代码/原始披露ID。若公告日期缺失，证据构造会退回 `report_date`，而报告期不是披露/首次可得时间。 | 未见 `first_available_at`、`received_at`、`source_version`、`content_sha256`。普通模式可能用报告期通过新鲜度判断；这不证明当时已披露或系统当时已获得。 |
| 资金流 | `analysis/investor_sentiment.py:265-288`：从日频行情串取日期及大小单分组金额，输出 `date`、`data_source='东方财富日频资金流（订单大小估算）'`、个股网页链接、`main_inflow` 等。`analysis/review_evidence.py:231-240` 将正净流入标作支持、负净流入标作反驳。 | 仅有交易日期；没有披露时刻/采集时刻。页面与代码相连，但数值是供应商按订单大小估算的口径，不是可识别账户的“主力资金”事实。 | 未见供应商/算法版本、`first_available_at`、接收时间、内容哈希及逐行代码字段；交易日不能替代首次可得时间。 |
| 龙虎榜 | `analysis/investor_sentiment.py:381-425`：记录含日期、上榜原因、类型、净买入、成交额、席位；摘要含 `data_source='东方财富龙虎榜'`、个股页面链接、最近日期和记录列表。`analysis/review_evidence.py:242-252` 最多取最近一条，以净买入正负定方向。 | 有交易/榜单日期，链接按当前股票生成；记录本身不证明全部机构持仓，更不能推断“庄家潜伏”。 | 未见数据首次可得/抓取时间、供应商版本、响应哈希、公告原文ID/逐行证券代码。 |

这三类字段在正常实时采集中足以显示“数据供应商及口径”，不等于足以回放过去某个决策时点。源码检查未统计运行数据库中的实际记录数量，因此本报告不声称当前真实推荐里有多少条因此被计入。

## 来源分类与计数链路

1. `analysis/review_evidence.py:102-132` 的 `add()` 为未显式传入的项目统一调用 `classify_news_evidence(title, original_text, source, url)`；该分类函数定义在 `analysis/news_verification.py:22-85`，文档和规则面向新闻来源。对不在公告/交易所/媒体标记内的 Eastmoney 数据页，分类结果是 `单一/未识别来源`、`待交叉核实`、`is_verified=false`、`can_drive_directional_conclusion=false`。
2. 新闻路径 `news_item()` 在 `analysis/review_evidence.py:135-168` 会将 `can_drive_directional_conclusion=false` 对应原因加入 `exclusion_reasons`。财报、资金流和龙虎榜路径 `219-252` 只传了 `source_kind`/`availability_meta`，没有为它们执行这项拒绝处理，也没有对应的来源类别专属验证器。
3. 计数在 `analysis/review_evidence.py:267-310`：通用失败列表检查标题、来源是否空、URL、股票关联、日期/新鲜度和多空方向；`item['counted'] = not failures`（295）。这里不检查 `is_verified`、`verification_status` 或 `can_drive_directional_conclusion`，`recommendation_eligible` 直接按 counted 支持条数 `support >= MIN_EVIDENCE`（309）。所以未识别供应商的非新闻条目可能被标为“待交叉核实”同时 `counted=true`，这在来源分类状态与支持条数之间形成可复现的代码契约不一致。

## PIT 与消费者是否共用门槛

- 实验副本 PIT 合同 `analysis/point_in_time_contract.py:129-163` 要求 `source`、`source_version`、合法 `content_sha256` 和 `first_available_at <= feature_cutoff_at`。`add()` 在 `review_evidence.py:106-132` 收到 `point_in_time=True` 时调用它；缺字段会加排除原因。`has_minimum_support()` 在 `313-332` 对 PIT bundle 再次调用 `assess_input_availability()`，这条显式 PIT 路径是 fail-closed 的。
- 非新闻的元数据形状尚未归一：财报/资金流把 `data_source`、`source_url` 原样传给 PIT 检查，而合同读 `source`；即便把别名映射，三类采集器当前仍没有版本、哈希和首次可得时间。龙虎榜构造只覆盖了 `source`/`url`（250-252），其余 PIT 必需字段仍缺。
- 调用点搜索：`analysis/batch_processor.py:387`、`analysis/decision_framework.py:111`、`webui/core.py:4568` 均调用默认参数 `build_review_evidence()`；实验副本没有发现显式 `point_in_time=True` 调用。`batch_processor.py:389-403` 读取 bundle 的 `recommendation_eligible` 生成结果文本。`webui/services/stock_push_service.py:58-66` 会用 `has_minimum_support()`，并另要求 `score_validation_status == 'validated_oos'`；它依赖 bundle 预先生成的 `counted` 字段，普通 bundle 不会检查 PIT 可得性或 `is_verified`。当前代码搜索中没有发现历史回放路径将非新闻证据构建器以 PIT 模式接入；有 PIT 回放能力不等于该证据字段已被 PIT 回放。
- 因而，“非新闻来源可被普通模式计入”是当前代码行为；“历史决策时已可得”则未被证实。实验副本的 PIT helper 存在不等于生产已有 PIT 证据准入。生产 `review_evidence.py` 还是无 PIT 扩展的旧基线。

## 最小静态反例（未运行）

给 `build_review_evidence()` 一个当前日期、代码 `600000` 的合成输入：

- 财报：营收和利润同比均正；`data_source='测试未识别供应商'`、`source_url='https://example.invalid/report'`、`published_at=当前日期`；
- 资金流：正 `main_inflow`、`date=当前日期`，同一未知测试来源和有效 `.invalid` URL；
- 龙虎榜：最新记录正 `net_buy_amount`、`date=当前日期`，摘要来源/链接为同一未知测试供应商。

依据静态控制流，三个项目均有非空来源、URL、个股关系、有效日期和支持方向；它们的新闻分类状态会是“待交叉核实 / false”，但此状态不会加入排除原因，故三条可成为 `counted=true`，最多占五条支持门槛中的三条。再有两条合格且独立的其他支持依据，普通模式即可到五条。这个反例说明“可计数”没有按来源类别复核；**不是**证明五条推荐门槛可仅凭这三种数据绕过，也不是实际数据库样例。若用 PIT 模式且不补来源版本、首次可得时间和哈希，这三类记录应因 `non_evaluable` 被排除。

## 规格缺口、实现缺口与安全验证条件

| 判断 | 结论 | 安全处理方向 |
|---|---|---|
| 把新闻分类器当作非新闻审核器 | **实现/契约不一致**：状态标成未核实，但普通模式计数不消费此状态。 | 定义按 `source_kind` 的策略，不把 Eastmoney 全盘等同官方或虚假：财报验证供应商字段与可追溯披露；资金流标为有算法口径的供应商估算；龙虎榜与交易所公告核对；未识别源不计数或明确只作探索显示。 |
| 普通推荐没有首次可得/版本/内容哈希 | **数据未接入 + 当前调用默认非 PIT**，不是 PIT helper 自身漏洞。 | 采集快照保留 provider/source ID、endpoint/产品版本、披露/交易日、系统首收时间、原文/响应哈希、证券代码、指标口径和修订ID；历史回放传显式 cutoff 并通过 PIT builder。 |
| `recommendation_eligible` 与 `has_minimum_support` | **门控复用不完整**：builder 直接按 `counted` 数量给结果；push service 再验证基本字段，但不复算来源可信状态，普通模式无 PIT。 | 仅保留一个共享的按类别 admission 函数；builder、页面、批处理、推荐写入与回放都用同一门控，并返回逐条拒绝原因。 |

若后续获准改代码，隔离验证采用唯一处理因子：现有计数器作 control；新增 source-kind-specific gate 作 treatment；输入为完全相同且哈希冻结的证据快照，保持股票/日期、评分、其他门槛、结果标签和分母不变。先报每类证据通过/拒绝数、五条门槛命中率和覆盖变化；若评价预测效果，再只用 PIT 完整且已成熟的同一 +3 交易日标签作配对结果，按日期成块报告差异与区间，不能把被拒记录从分母静默删除。真实历史包不完整或日期已看过时只做合成准入单测，不报告预测率。回滚条件：可信来源被错误拒绝、同一输入两条消费路径给出不同准入、分母/去重发生无法解释变化、或处理组恶化预登记 +3 指标；不改权重或阈值来挽救结果。

## 最终状态

这是源码准入审查，不运行测试、不算历史命中、不读生产DB。PIT contract 本身对显式 PIT bundle fail-closed；当前风险来自非新闻普通模式的来源状态未参与计数和调用链没有显式 PIT 模式。建议先修正来源类型契约和元数据字段，再补数据；目前没有证据说明这会提升股票预测率，只能说能减少无来源/不可回放的依据误计数，改善研判证据的可信度与审计性。
