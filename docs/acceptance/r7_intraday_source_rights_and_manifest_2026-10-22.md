# R7：日内数据来源权利与 manifest 规格

**日期：** 2026-10-22  
**范围：** 仅审阅隔离实验室内已有的代码、清单和验收文档；整理候选 A 股行情来源的授权证据状态，以及未来 5 分钟数据包的 manifest 要求。本文不申请授权、不联系供应商、不调用网络/API，也不准入任何来源。

## 1. 结论与状态口径

目前在本地材料中没有找到能按供应商、产品、账户主体、数据类型和具体用途确认权利范围的完整书面证据。下表中的用途均记为 **未确认**。这表示本地证据不足，**不等同于供应商已拒绝授权，也不是法律结论**。

本地任务允许查看隔离实验室已有文件，仅说明本次审计的操作范围；不能据此推断供应商允许读取、长期保存、离线研究、训练模型或对外展示行情。客户端代码的开源许可证也不能替代行情数据许可。现有准入门将用途权限未知的数据判为 `NON_EVALUABLE`，不得进入相应研究用途。

**当前决定：** 候选来源不具备足够的本地书面权利证据，不能据此扩大采集、持久化、训练、展示或转发范围。既有本地样本只可按其隔离审计约束处理；本报告不把它们转化为训练或生产准入。

## 2. 候选来源及权利证据清单

权限列分别记录，不把一种用途推及另一种用途：

- **访问/读取**：账户是否可调用、是否允许该用户类型和研究环境访问。
- **留存/缓存**：本地存储、缓存、备份、保留期限及删除要求。
- **研究**：人工检查、离线统计、历史回放或研究使用。
- **训练/派生**：用于拟合模型、保留衍生特征/参数/内部结果的许可范围。
- **展示/转发**：内部显示、对客户/公众服务或转发派生结果的许可范围。
- **原始再分发**：行情原始行、文件或 API 内容转交第三方。

| 候选来源 | 本地实现/证据 | 访问/读取 | 留存/缓存 | 研究 | 训练/派生 | 展示/转发 | 原始再分发 | 当前处理 |
|---|---|---|---|---|---|---|---|---|
| 新浪行情（Sina） | 日内图表服务的主来源之一；本地代码将 5 分钟时间戳标成 `end`，但该赋值不是供应商的区间语义证明。历史快照无法逐行确认实际来源。 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 仅记作当前代码候选；不得由代码标签推定权利或 PIT 可得性。 |
| efinance | 新浪失败后的图表备用路径；日线采集审计指出 efinance 与东方财富公共 K 线接口可能是不同客户端路径，不能当作独立验证来源。 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 需分别核实产品、底层端点和条款；不得与 Eastmoney 静默混源。 |
| 东方财富（Eastmoney） | 日线抓取路径；现有数据库行不保留每行实际 provider、来源版本或获取时间。 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 公共端点可访问不构成留存/模型使用许可。 |
| Tushare Pro | 日线/采集脚本中存在 token 接口路径；本地材料未提供适用于本研究主体和用途的已固定条款证据。 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 账户接口可用性和数据权利需分别证明。 |
| BaoStock | 隔离目录存在历史 5 分钟样本探针。其 manifest 记录供应商条款未定位，且本地任务限制要求只在隔离实验室保留，不用于训练/生产/原始再分发，直至条款确认。客户端包元数据中的 BSD 仅针对客户端代码。 | 未确认（本地文件只读审计范围除外） | 未确认（本地仅按隔离审计限制） | 未确认（本地仅按隔离审计限制） | 未确认；本地明确不用于训练 | 未确认；本地明确不用于展示/转发 | 未确认；本地明确不再分发 | 不把本地隔离限制描述为供应商法律拒绝；不得将客户端许可证当作行情许可。 |
| 同花顺 / 雪球爬取路径 | `scripts/fetch_data.py` 将其列为可选 crawler 来源；没有本地、已固定的逐产品权利证据。 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | crawler 能取得数据不证明获准用途。 |
| 继承的本地 OHLCV、K 线缓存或混源记录 | 数据库 schema/写入路径未保存完整 provider、复权、版本、修订、首次可得时间和来源哈希；日内缓存可能来自主源、备用源或旧本地文件。 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 未确认 | 先做逐文件/逐行来源盘点；未知来源不得冒充可追溯数据。 |

**依据：** [数据准入门](source_admission_gate_r2_2026-10-22.md)、[BaoStock 样本来源审计](baostock_sample_source_audit_2026-10-22.md)、[日线 OHLCV 来源审计](../research/daily_ohlcv_source_and_three_day_exploration_audit_2026-10-22.md)、[R6 日内数据门](r6_intraday_data_gate_2026-10-22.md)。相关代码位置包括 `webui/services/kline_service.py`（Sina 主路径、efinance fallback 与本地 fallback）、`data_store/ohlcv_fetch.py`（日线来源顺序）和 `scripts/fetch_data.py`（可选来源列表）。

## 3. 证据负责人

本地证据没有识别出实际获授权的自然人或法人负责人姓名，以下是**待落实的责任角色**，不是已确认的任命：

| 责任角色 | 应提供/核对的证据 | 当前状态 |
|---|---|---|
| 项目权利审批人（姓名/主体待确认） | 针对实际 licensee、账户、产品、数据字段、地区/用户类型、环境和用途签署或确认的有效书面条款；逐项确认留存、研究、训练、衍生结果、显示/转发和原始再分发。 | 未识别；不可用口头答复、沉默、登录能力替代。 |
| 来源适配器负责人（建议由分支1承担核查，实际人名待确认） | 供应商/产品/API、字段说明、时间戳边界、首次可得时间定义、修订/撤回行为、最终化/完整水位说明，以及文件/文档版本与哈希。 | 未确认具体责任人或来源书面证据。 |
| 采集与数据台账负责人（待确认） | 采集器和客户端版本、请求参数、交易日历/证券池版本、原始响应哈希、逐行来源标识、实际 `received_at` 与其来源。 | 现有数据库无法还原上述逐行血缘。 |
| 研究/标签负责人（建议由分支2承担，实际人名待确认） | 预注册决策键、特征 cutoff、标签定义/来源/版本、期限终点、成熟状态、未知/缺失原因及未查看日期隔离。 | 既有 R6 快照没有完整逐期限成熟状态和来源可得证据。 |
| 独立准入复核人/组负责人 | 按用途检查书面授权、manifest、哈希和 PIT 字段，批准或拒绝各个用途门。 | 未确认具体人名；不得由实现人员自行推断许可。 |

在责任人姓名、审批路径和授权文件未补齐前，manifest 中 `evidence_owner`、`rights_approver` 应显式写 `unknown/unassigned`，不可填入猜测姓名或默认值。

## 4. 未来 5 分钟 manifest 最小字段

manifest 应随不可变数据包保存；缺失或未知字段保留为 `null`/`unknown` 并记录原因，禁止用本次回补时间伪造历史时点。

### 4.1 数据包与来源身份

- `manifest_version`、`package_id`、`created_at_utc`、`research_scope`、申请用途、数据包状态。
- `provider_id`、`product_id`、`endpoint_or_feed`、`account_scope`；`api_version`、`client_version`、`server_data_version`、`schema_version`。
- 每份供应商/产品/字段/时间语义/条款文档的 `document_ref`、版本/生效日期、获取日期、SHA-256；条款引用应指向原始文件或可审计的正式记录。
- `rights` 按权限分别记录 `allowed / denied / unknown`、适用主体/账户、用途、期限、地域、环境、有效起止日、证据引用与审批人。至少覆盖 `read_access`、`local_storage`、`cache_backup`、`offline_research`、`model_training`、`derived_internal_use`、`derived_output_display`、`external_forwarding`、`public_service`、`raw_redistribution`。
- 文件清单：相对路径、字节数、行数、列/schema 版本、SHA-256、生成/采集时间；每行保留稳定 `source_record_id` 和 `row_hash`。

### 4.2 时间、5 分钟 bar 与 PIT 可得性

- `timezone` 固定为 IANA 时区 `Asia/Shanghai`；所有时间字段须含时区偏移，另存 UTC 标准化值。
- `interval`（如 `5m`）、`exchange`、`code`、交易日、交易时段/日历版本及证券池版本。
- `bar_timestamp_basis` 必须取 `bar_start / bar_end / instant / session_date_only / unknown`；同时保存原始时间戳、规范化 `bar_start_at` 与 `bar_end_at`。区间起止边界的闭开语义也须说明。供应商文档、产品版本或可信响应证据须支持映射；应用代码硬编码不能单独证明来源语义。
- `provider_event_at`（若来源提供，及其语义）、`first_available_at`（该行/该修订首次可从来源取得的时刻）、`received_at`（本系统首次完整收到该版本的真实时刻）、`retrieved_at`（本次重新读取时刻）及各自 `time_origin`。这些字段不可互相代填。
- `revision_id`、`supersedes_revision_id`、`revision_available_at`、`retraction_at`/撤回状态、修订原因和原始修订链。保留按决策时点 `as_known_snapshot_at` 重建当时版本的能力。
- 每个预测/特征窗口记录 `decision_id`、`forecast_at`、`feature_cutoff_at`、输入行/版本/hash。历史 PIT 输入只有在可证明 `first_available_at <= feature_cutoff_at` 且真实 `received_at <= feature_cutoff_at` 时，才可用于“本系统当时可见”回放；否则标记不可评估或未来输入。

### 4.3 完整性水位与缺失

- 对 `exchange + code/universe_version + trade_date + session_id + interval + adjustment_basis` 给出 `expected_count`、`observed_count`、去重后数量、`missing_count`，以及每个缺口的 `known_reason / unknown_reason`。
- `completeness_status` 取 `complete / incomplete / pending / unknown`；注明 `watermark_kind`（供应商、采集器或本地校验）、`complete_through_at`、水位来源/版本、`watermark_published_at`、`watermark_received_at`、核验时间和证据 hash。对 10:00 输入准入，水位发布和本系统收到时间都必须有逐事件证据，且不晚于 feature cutoff；事后生成的完整水位只能支持结构审计，不能追认当时 eligible。
- 完整性声明须绑定相同日历/证券池版本与数据包 hash。数量相等是必要但不充分条件；仍需查时间戳映射、重复/额外槽位、修订最终化及缺 bar 原因。
- 不把“没有记录”自动解释为停牌、零成交或休市；未知缺失必须留在分母/覆盖台账并有明确状态。

### 4.4 标签来源与成熟

- 每个期限单独记录 `target_definition_id/version`、方向/收益 outcome 定义、`decision_id`、`forecast_at`、精确 `target_start_at`、`target_end_at`、目标 bar 及复权/价格口径。
- `label_source_id/product/version`、目标来源文档/条款引用、原始目标记录 hash、输入来源和 target manifest hash。
- `label_maturity` 与输入资格、模型是否弃权分轴记录。标签状态枚举与 R7 PIT 捕获合同对齐：`pending / matured / actual_bar_missing / source_incomplete / outside_session / no_trade / unknown`；另记录真实 `maturity_at`、成熟判据、目标窗口完整性水位及 `missing_reason`。输入资格使用 `eligible / not_evaluable / rejected / rejected_future`，模型弃权单列 `model_abstain`。目标 bar 的结束时间不能自动充当标签成熟/可见时间。
- 冻结模型/基线的共同配对需按 R7 PIT 捕获合同定义的同一 `observation_key = (exchange, code, trade_date, anchor_at, target_definition, target_at, label_version)`，并另行保存各自模型的 `decision_id`；标签口径还须同一 `target_definition_version + outcome_definition_version`。不得要求 B0/B1 两个模型的 `decision_id` 相同。保留被剔除和未成熟标签的原因。来源授权门与标签成熟门分开验收。

### 4.5 试验与审计关联

- 预注册文件 hash/时间、模型与基线版本 hash、日历/证券池版本 hash、输入 manifest hash、决策 cutoff、`previously_viewed` 标志和试验隔离说明。
- 记录每项准入判断、审核者、时间、理由；任何权利状态变更都生成新版本，不覆盖旧记录。

以上结构与 [数据摄取 manifest 规范](data_intake_manifest_spec_2026-10-22.md)、[BaoStock 5 分钟输入契约](baostock_5m_bar_input_contract_r2_2026-10-22.md)及 [R7 PIT 捕获契约](r7_intraday_pit_capture_contract_2026-10-22.md)对齐。

## 5. 补证与准入步骤

1. **识别主体和产品：** 确认实际供应商、产品、账户/主体、接口版本、字段和历史/实时数据类型；对 efinance 与其底层接口分别记录，不把不同客户端当作独立来源。
2. **取得用途明确的书面条款：** 逐项询问并留存访问、缓存/备份/保留、离线研究、模型训练、内部衍生使用、输出显示、对外服务/转发和原始再分发的允许/禁止及限制；记录有效版本、生效日、主体、环境和授权范围。
3. **补时间语义：** 取得供应商对 5 分钟 bar 标签边界、时区、首次发布/历史可得、修订/撤回和完整性最终化水位的文档或正式可审计答复。文档没有明确保证的字段继续标为未知，不用经验猜测填补。
4. **建立冻结数据包：** 仅在相应读取与留存用途已确认后获取；保留原始响应/文件、参数、文件/行 hash、来源和实际收件日志。不得回填过去的 `received_at`。
5. **逐用途复核：** 权利审批人与独立准入复核人分别核对 rights 和 manifest；某用途为 denied/unknown 时，只阻断该用途，不得从其他用途授权推定放行。
6. **隔离标签和试验：** 标签来源、成熟、完整水位及决策时点字段单独验收；新数据和新协议先冻结并使用未查看的后续日期。历史标签已看过的数据只能作探索，不能充当新盲测。

在书面材料缺失期间，状态保持 **未确认/不可准入**。本报告不发起任何供应商联系或数据请求；后续补证需要由项目授权负责人按其审批流程另行执行。

## 6. 本次自检

- 新建文件仅为本报告：`docs/acceptance/r7_intraday_source_rights_and_manifest_2026-10-22.md`。
- 本次只读取本地代码与文档；未访问互联网、未调用供应商行情 API、未下载数据、未改数据库/代码、未运行模型、预测、回测或效果测试，也未触碰生产数据流程。
- 权利结论严格限于本地证据可支持的范围；授权未知与本地隔离限制分开陈述。
