# R7 盘中 H1 PIT 捕获合同：10:00 六根 5m bar

日期：2026-10-22（Asia/Shanghai）  
范围：`E:\lumo-trade-lab-20261022` 隔离实验室  
状态：捕获/准入规格；**未接入数据源、未请求 API、未导入或下载行情，未运行模型、预测、回测或效果实验。**

## 1. 目的与边界

本合同定义 R6 唯一 H1 候选的输入 PIT 证据和结果标签状态。研究锚点为每天 10:00，特征仅使用开盘后六根完整 5 分钟 bar；结果目标是同一连续交易时段内 10:05 bar 的收盘方向标签。本合同只规定如何证明输入当时可见、时间语义正确、数据版本完整以及标签何时成熟；不决定模型效果，不解封任何确认样本，不改变 R6 的候选或指标。

本合同须与 [R6 H1 规格](r6_intraday_h1_spec_2026-10-22.md)、[5m 行情输入合同 R2](baostock_5m_bar_input_contract_r2_2026-10-22.md)、[来源准入 gate R2](source_admission_gate_r2_2026-10-22.md) 和 [目标时间语义审计](intraday_target_semantics_consistency_audit_2026-10-22.md) 一起使用。若更严格的来源合同失败，不得用此文降低准入要求。供应商条款/数据权利仍须按用途另行核验；字段齐全不等于获准存储、训练或研究。

## 2. 决策时钟和六根 bar 的预期边界

- 时区为 `Asia/Shanghai`，每只证券每个有效交易日只登记一个 `10:00:00+08:00` H1 决策锚点。
- 交易日历及版本须明确连续早盘区间。六根 bar 规范为半开区间：

| 序号 | `bar_start_at` | `bar_end_at` | 决策时能否使用 |
|---:|---|---|---|
| 1 | 09:30 | 09:35 | 仅当完整且 PIT 合格 |
| 2 | 09:35 | 09:40 | 同上 |
| 3 | 09:40 | 09:45 | 同上 |
| 4 | 09:45 | 09:50 | 同上 |
| 5 | 09:50 | 09:55 | 同上 |
| 6 | 09:55 | 10:00 | 同上 |

- 固定 `feature_cutoff_at = decision_at = 10:00:00+08:00`。bar 区间结束时间不能晚于 cutoff；用于特征的每个记录版本均须有 `first_available_at <= feature_cutoff_at` 和 `received_at <= feature_cutoff_at`。相等仅在原始时间分辨率足够证明实际不晚于 cutoff 时接受；四舍五入到整秒、无法排除晚到时记 `not_evaluable`。
- H1 输入要求六个预期区间恰好各一根有效 bar，按上述次序完整连续。不得混入集合竞价、10:00 之后的 bar、后续日线统计、任何之后收到的修订，不能补值、插值或静默去重。
- 唯一目标 bar 是 `[10:00,10:05)`，规范 `bar_end_at=10:05:00+08:00`；它是结果，不是输入。不能因目标缺失而取之后可见的第一根 bar。

## 3. 必需的记录结构

### 3.1 捕获/决策记录

每个证券×日期的决策行至少保存：

| 字段 | 约束与用途 |
|---|---|
| `capture_id`、`capture_schema_version` | 唯一、不可变；捕获合同及 schema 版本。 |
| `exchange`、`code`、`trade_date` | 沪/深交易所、规范证券代码、交易日；历史研究池状态需引用 PIT 证券主表，不可用当前名单回填。 |
| `session_id`、`calendar_id`、`calendar_version` | `morning` 与可追溯日历版本；记录当日预期六个 bar interval。 |
| `timezone`、`feature_cutoff_at`、`decision_at` | 必须是含 offset 的 RFC 3339；本任务两个时刻都为 10:00:00+08:00。 |
| `observation_key` | 规范主键：`(exchange, code, trade_date, anchor_at, target_definition, target_at, label_version)`。匹配 B0@10:00 与 B1-H1@10:00 的依据。 |
| `model_decision_id`、`feature_set_hash`、`model_hash` | 按模型版本分别保存；H1 增加输入后 hash / decision ID 可能不同，不能要求字节相同。 |
| `capture_started_at`、`capture_completed_at`、`retrieved_at` | 实际本地操作时间，仅供审计；`retrieved_at` 不替代历史 `received_at`。 |
| `input_status`、`reason_codes` | `eligible`、`not_evaluable`、`rejected` 或 `rejected_future`；可有多个明细原因，禁止静默丢行。 |
| `expected_bar_count`、`observed_bar_count`、`gap_ledger_ref` | H1 对应预期 6 根；逐槽记 observed/missing/duplicate/invalid 和原因。 |
| `watermark_ref` | 引用下述来源与本地完整水位证据；缺失显式 `null/unknown`。 |

### 3.2 每根 5m bar 记录

每条原始或规范行必须保留原值与规范化值，不得互相覆盖：

| 字段 | 约束与用途 |
|---|---|
| `source_row_id`、`raw_timestamp`、`raw_payload_hash` | 来源记录标识、原始时间字段和值、原始字节 SHA-256；若源无 row ID 明示 `unknown`，不可造一个假装供应商 ID。 |
| `provider_timestamp_basis` | `interval_start` / `interval_end` / `unknown`；须有第 4 节认可的证据。 |
| `provider_event_at` | 供应商原始事件时刻；若未提供则记 `null`，不得直接用 bar end 或本地时间代填。 |
| `bar_start_at`、`bar_end_at` | 归一化半开 interval `[start,end)`，含 `+08:00`，并记录转换规则版本。 |
| `exchange`、`code`、`trade_date`、`session_id`、`slot_index` | 与版本化交易日历精确匹配；H1 输入六槽索引固定 1…6。 |
| `open/high/low/close`、`volume/amount` | 有限数值；价格与 OHLC 关系及非负成交量检查结果逐行保留。零成交与缺行不可混同。 |
| `adjustment_basis`、`adjustment_version` | 同一捕获窗口一致；保存原始价格和供应方调整字段解释。未知不得默认为前复权/未复权。 |
| `provider_id/product_id`、`api_version`、`schema_version`、`server_data_version`、`terms_version` | 可追溯到具体产品和服务版本；无法获知的字段保留 unknown，并按确认性门槛裁决。客户端版本不能代替服务端版本。 |
| `revision_id`、`supersedes_revision_id`、`revision_published_at` | 逐版本不可变；晚于 cutoff 的 revision 不可覆盖当时版本。提供方不支持时说明其版本/修订政策与证据缺口。 |
| `first_available_at` | 该具体记录/版本首次可从供应方取得的时刻；RFC 3339 含 offset，附证据来源。不是 `bar_end_at`、交易日或本次回补时刻。 |
| `received_at`、`receipt_source` | 本系统/采集器首次完整收到该版本的实际时刻及不可变日志引用。没有历史日志不得回填；若系统没有实际捕获事件，只能 `unknown`。 |
| `retrieved_at`、`collector_version` | 本次取回与采集器版本，仅操作审计，不参与 as-of 证明。 |
| `row_sha256`、`normalized_row_sha256` | 原始行 hash 与规范行 hash 分开记录；规范化序列化算法和 schema 版本须固定。 |
| `bar_observation_status`、`security_state_ref` | `observed`、`provider_gap`、`confirmed_suspended`、`observed_zero_volume`、`unknown` 等；证券状态也要有有效时间和可得时间证据。 |

### 3.3 完整性水位记录

每条水位为独立不可变事件，至少含：`watermark_id`、`watermark_kind`（provider / collector / local-validation）、`provider_id/product_id/server_data_version`、`exchange/code/trade_date/session_id/frequency`、`expected_slots_hash`、`complete_through_at`、`coverage_status`（complete / incomplete / unknown）、`missing_slots`、`duplicate_count`、`invalid_count`、`watermark_published_at`、`watermark_received_at`、`evidence_ref`、水位原始/规范 hash。

对**输入 PIT**，支持“六根完整输入在 10:00 已确认”的水位事件本身也须 `watermark_published_at <= feature_cutoff_at` 且 `watermark_received_at <= feature_cutoff_at`，并覆盖到 10:00；如果供应商/采集器只在稍后产生完整性声明，当前文件齐全只能支持事后结构核对，不能证明该决策当时 eligible。对**结果标签**，目标水位可在 10:05 之后成熟：必须保存其真实发布时间/收到时间，并覆盖目标 10:05 槽。`observed_count=6` 或 API 请求成功本身都不等于来源完整水位。

## 4. 供应商时间语义证据及归一化

确认性输入必须取得可追溯、适用于确切 `provider/product/API/schema` 版本的证据，明确原始 `time` 字段表示 5 分钟区间起点还是终点、时区、区间是否半开、收盘竞价如何归属及 bar 在何时被视为最终。允许的证据优先级：

1. 供应商当前/历史版本字段字典、协议或产品说明，带 URL/文档版本、获取时刻及本地证据 hash。
2. 供应商针对具体产品与版本的书面支持答复/数据合同；保存原始答复和 hash。
3. 有版本的供应方测试样例/官方示例，可佐证边界行为；单独的本地观察不能替代 1 或 2。

必须保留证据原文/引用、适用版本、审查人和裁决。不得从“每天正好 48 行”、首行 09:35、末行 15:00 或午休后 13:05 推断 `interval_end`；这些只能说明与某个假设相容。缺证据时 `provider_timestamp_basis=unknown`，包可以用于字段存在性盘点，但确认性接入为 `not_evaluable`。

归一化必须是确定性版本函数：

- 若原始标记经证实为区间终点，则与 `bar_end_at` 对齐，再按日历反推 `bar_start_at`。
- 若为区间起点，则与 `bar_start_at` 对齐，再按 5 分钟 session 段推导 `bar_end_at`。
- 任何时区/偏移转换、边界处理或竞价处理都要保留 `raw_timestamp`，并记录 `normalization_rule_version`。无时区原始值只能结合明确合同和包时区解释，不能静默设成本机时区。
- 归一化后须与预期六个槽逐项精确相等；偏移 5 分钟、非单调、跨 session 或多对一映射均拒绝。

## 5. As-of 输入准入流程

对 10:00 决策逐条执行；任何 `rejected` 或 `not_evaluable` 都进入全量分母账本，不作为模型对/错。

1. **用途/包门：**供应商、产品、条款版本和允许用途清楚；manifest 文件 hash/大小/行数匹配；权限允许隔离存储与预定离线研究。未知权利不以“公开可下载”推定许可。
2. **日历/证券门：**当日为有效交易日；证券在历史时点符合研究池；交易日历和证券状态来源/版本/生效时段可追溯。
3. **时间映射门：**provider timestamp basis 与版本证据明确；原始 6 个时间戳经冻结规则映射为六个预期区间；时区、边界、session 均一致。
4. **完整输入门：**六根行唯一、有效、完整；价格与成交字段有效，adjustment basis 一致；source/collector completeness watermark 在 cutoff 前已被实际观察到并覆盖 10:00。
5. **PIT 门：**每一行版本、所有 B0@10:00 与 B1-H1@10:00 共用基线特征、所有六根 H1 输入，均满足 `first_available_at <= feature_cutoff_at` 且 `received_at <= feature_cutoff_at`；所选 revision 必须是当时可用版本。任何一个时间缺失、未知、晚到或只由 `retrieved_at` 代替，决策不能标 `eligible`。
6. **冻结/哈希门：**保存原始文件、逐行、规范化行、feature set、版本化 universe/calendar、水位及 capture manifest 的哈希。哈希校验通过只证明字节一致，不单独证明供应商真实性、时间可得性、完整性或授权。
7. **目标标签门：**10:05 目标行在未来完整成熟后按第 7 节登记；禁止把目标、目标修订、水位成熟时间或标签状态作为 10:00 特征。

## 6. 规范配对键和哈希身份

两种 10:00 研究模型的共同配对键固定为：

```text
(exchange, code, trade_date, anchor_at,
 target_definition, target_at, label_version)
```

H1 `anchor_at=10:00:00+08:00`，`target_definition=clock_5m`，`target_at=10:05:00+08:00`。匹配必须逐字段一致，且 target/label 来自同一规范化行情记录版本。

模型自己的 `decision_id`、`model_hash`、`feature_set_hash`、`input_rows_hash`、`training_run_id`、`probability_hash` 分别保存，**不是共同配对键**。B1-H1 特征集合比 B0@10:00 多六个字段，所以双方输入 hash 不同是预期事实；不能为强行配对而覆盖成同一个 hash。共同配对账本另存 `observation_key_hash`，其 canonical serialization 规则及 SHA-256 算法版本要冻结。若证券、时点、目标、标签口径或实际标签版本不同，即使行数相同也不配对。

每个模型一条预测也要保存对应 `observation_key`、本方决策 ID、概率类别顺序 `[Down, Neutral, Up]`、概率输出、弃权/域外状态及代码/模型 hash。输入拒绝、模型弃权和成熟标签缺失分别留原因，不删除原始观察机会。

## 7. 10:00→10:05 标签与成熟状态

### 标签定义

- 仅当规范化目标行恰为 `[10:00,10:05)`、`bar_end_at=10:05:00+08:00` 且同一正常连续 session 时，才有合法严格墙钟目标。
- `P0` 为 10:00 bar close，`P1` 为 10:05 bar close；按 R6 已锁标签版本计算 `r=100×(P1/P0−1)`（百分点），沿用 B0 共享标签输入计算的 `neutral_band(x,5)`。`r<=−b` 为 Down，`−b<r<b` 为 Neutral，`r>=b` 为 Up。标签函数/价格口径/neutral band 版本不得按预测结果修改。
- 锚点与目标必须使用同一 `adjustment_basis` 和一致的有效价格精度；目标 OHLC 无效、零成交或明确停牌须按冻结标签规则标记，不强制映射为方向类。

### 标签状态

| `label_maturity` | 必须具备的证据 | 是否进入方向评分分母 |
|---|---|---|
| `pending` | 10:05 目标 bar 尚未结束，或标签所需的目标行/完整性证据尚未到达 | 否，保留待成熟 |
| `matured` | 精确 10:05 bar 存在且通过 OHLC/版本校验；来源水位证实目标槽覆盖完整；锚点/目标价格口径一致；`maturity_at` 已留存 | 是，只有预登记标签可计算时 |
| `actual_bar_missing` | 日历应有 10:05 槽；可信完整水位覆盖 10:05，且该槽确认无有效目标 bar | 否；绝不填 0 或顺延 |
| `source_incomplete` | 目标 bar 缺失或有疑问，但来源水位未知/未覆盖，无法区分漏数和无行情 | 否，`not_evaluable` |
| `outside_session` | 日历证明预期目标端点不在同一交易 session | 否；本固定 10:00→10:05 一般不应触发，若触发说明日历/锚点定义冲突 |
| `no_trade` | 有可靠状态证明目标无成交/停牌，且冻结目标定义将其排除方向评分 | 否，单独计数 |
| `unknown` | 状态没写、状态版本未知、或历史数据库只存非空 label 字段但没有逐期限成熟记录 | 否，按 `not_evaluable` 处理，不推测 mature/pending |

`maturity_at` 是所有结果证据首次齐备、标签可稳定计算的真实时刻；须不早于目标 bar 结束、目标行完整收到和可验证的完整水位收到时刻。它不是 `target_at` 的复制值，也不是本次报告生成时间。target 的 `first_available_at` / `received_at` 可晚于 10:00，因为它们是结果证据；绝不能回流成输入。

输入资格、标签成熟和模型弃权是三个独立状态轴，不能混进 `label_maturity`：输入资格使用 `eligible / not_evaluable / rejected / rejected_future`；标签成熟使用上表状态；模型在有效输入上弃权时另记 `model_abstain`。拒绝输入或标签未成熟都不得进入方向评分分母，分母只统计同一观察键下双方预测均已生成且标签 `matured` 的配对行；覆盖率与各类拒绝/未成熟原因另行报告。

## 8. 判定示例和拒绝规则

| 案例 | 证据状态 | 决策/标签裁定 | 理由 |
|---|---|---|---|
| A. 合格的点时捕获 | 版本化供应商文档证实原始时间为 interval end；六根时间、代码、session 精确对齐；六条 `first_available_at` 与日志 `received_at` 均不晚于 10:00；cutoff 前观察到的 complete watermark 覆盖六槽；无重复、修订覆盖或非法值；证券状态和许可齐全 | 决策 `eligible`。等 10:05 目标后，只有完整水位等结果证据齐备，标签才转 `matured` | 满足时间语义、PIT、来源完整和用途要求 |
| B. 当前回补的历史 CSV | 文件当前有 09:35…10:00 六个看似齐全的行和文件 hash，但无历史 `first_available_at`、无当时 `received_at`、无版本修订链/完整水位 | 决策 `not_evaluable`；最多作字段结构审计 | 文件现在完整不证明 10:00 当时可见或当时版本 |
| C. 供应商只给 `time`，起点/终点未定义 | 行值和日行数看似正确，但没有确切产品/版本的时间字段解释 | 确认性接入 `not_evaluable`；若字段定义与样本/日历冲突则 `rejected` | 不得由时间排列猜 `interval_end` 或平移 5 分钟 |
| D. 第六根 bar 晚到 | 第六根 `bar_end_at=10:00`，但实际 `received_at > 10:00` 或 timestamp 精度无法确认是否晚到 | 决策输入 `rejected_future` 或 `not_evaluable`；不能进入 H1 PIT 主样本 | 不能把 bar 结束时间当作本系统收到时间 |
| E. 六根 bar 均有，但版本晚改 | 旧版本在 cutoff 前收到，新 revision 在 cutoff 后发布/收到 | 可选 cutoff 前版本；后发 revision 保存为后续版本，不覆盖当时行。无旧版本内容/修订链时 `not_evaluable` | 使用后来修订值会产生前视偏差 |
| F. 目标 bar 未找到且水位未知 | 10:05 CSV 行缺失，provider 没有覆盖证明 | 标签 `source_incomplete`，不成熟，不计算方向指标 | 不能将缺源数据判断为没有交易/实际缺 bar |
| G. 目标槽被完整水位覆盖但确实缺失 | 交易日历预期有 10:05 槽，版本化水位覆盖该槽，gap ledger 确认目标不存在 | `actual_bar_missing`，不计算方向指标并记录原因 | 完整来源支持“确认缺 bar”，仍不能填补目标价 |
| H. 标签字段非空但 maturity unknown | 旧快照存在 label JSON/数值，却没有逐期限 target_at、source version、成熟状态和水位 | `unknown` / `not_evaluable`，不进准确率分母 | 标签字段存在不等于标签成熟 |
| I. 目标行收到且数值有效但水位尚未覆盖 | 10:05 bar 暂时存在，服务仍可能补发/修订，coverage unknown | 保持 `pending` 或 `source_incomplete`，不得记 `matured` | 单行存在不证明目标区间完整和最终 |
| J. 预期槽重复两行且内容冲突 | 同一规范主键有两个有效载荷，来源无 revision 关系 | 冲突行隔离，决策 `rejected` / `not_evaluable`；不静默 `keep last` | 未解释的重复/修订使唯一观察值不确定 |

### 拒绝/不评估分类

- **`rejected`（输入不符合契约）：**许可明确禁止该用途；包/hash/count 不符；schema 或频率错误；相同 bar 主键无法解释的冲突重复；raw 时间无法按声明规则映射、非单调或偏移到错误槽；非法 OHLCV；来源版本与声明证据冲突。
- **`rejected_future`（因果超时输入）：**任何必要 H1/B0@10:00 输入版本或完整性水位在 10:00 后才 first available/received；后发 revision 被选入当时特征；不能作为确认性样本。原始证据仍保留供审计。
- **`not_evaluable`（无法证明）：**timestamp basis、历史 first availability、实际 receipt、时区、日历、服务器数据版本/修订策略、证券状态、完整水位或标签 maturity 缺失/unknown；或六根 bar 有槽缺失但无法说明原因。保留于完整候选机会分母和缺失统计，不等于模型预测错误。
- **目标标签不成熟：**`pending`、`source_incomplete`、`actual_bar_missing`、`outside_session`、`no_trade`、`unknown` 保留为不同终态/中间态；只有 `matured` 且符合冻结标签资格的行进入 B0@10:00 与 B1-H1@10:00 共同评分。不能把状态混入 Down/Neutral/Up，也不能因标签非空就升级成熟。

## 9. 当前数据缺口与验收自检

R6 主管数据门的现状仍是 `NO-GO / not_evaluable`：行情没有逐行 PIT/receipt 证据；4×3 日探针与现有预测快照股票无交集；历史快照无 10:00 决策行且成熟度为 unknown；未查看成熟确认日期不足 60 日。此合同只是后续资料准入和留痕的标准，不宣称已有符合要求的捕获包，也不授予数据使用权。

符合合同的输入至少需要：

1. 精确 provider/product/service/schema 版本和时间字段官方定义，以及该版本的 interval start/end、session、close-auction 规则。
2. 六根 bar 的原始 payload、第一可得时刻、真实 collector receipt 日志、逐版本 ID/revision 链、行/文件 hash。
3. 截止 10:00 已实际收到的完整性水位、当日交易日历与六槽 gap ledger、历史证券状态和来源版本。
4. 10:05 目标 bar 后续版本与成熟水位、逐行标签状态/原因/成熟时刻，以及统一配对键。
5. 覆盖至少 60 个此前未查看成熟交易日的来源完整确认集和冻结模型/代码哈希；日期与分母必须由组领导另行批准，本文不冻结、不产生该分母。

自检结论：文档覆盖字段合同、供应商时间语义、PIT cutoff、版本与修订、哈希、来源完整水位、配对键、10:00→10:05 标签成熟状态、正例/反例及拒绝规则；没有包含网络/API 请求、数据导入/下载、代码接入或效果实验步骤。**R7 捕获可行性仍未被证明，保持 `WAITING_FOR_DATA_EVIDENCE`；不得把规格通过表述为预测验证通过。**

### 关联文件

- [R6 H1 规格](r6_intraday_h1_spec_2026-10-22.md)
- [R2 5m 行情输入合同](baostock_5m_bar_input_contract_r2_2026-10-22.md)
- [R2 来源准入 gate](source_admission_gate_r2_2026-10-22.md)
- [目标时间语义审计](intraday_target_semantics_consistency_audit_2026-10-22.md)

**执行记录：**只读取隔离 lab 内既有合同/验收文档并新增本文件；没有发起网络/API 请求、读取或改写生产数据、下载/导入行情、修改生产代码或运行预测、回测、效果测试。
