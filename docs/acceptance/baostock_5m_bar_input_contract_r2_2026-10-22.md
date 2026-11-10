# R2 沪深 5 分钟行情输入合同与拒收规则

日期：2026-10-22（Asia/Shanghai）  
状态：**规格草案；未实现、未验收，当前 BaoStock 样本不具备确认性评估准入资格。**  
范围：只新增隔离实验室文档。没有联网扩采、改源码/数据库/配置或运行测试。

## 1. 目的与边界

本合同定义 5 分钟行情进入沪深主板盘中研究的最低字段、时间语义、完整性、版本和状态要求，并把数据接入状态映射到现有 B0 目标口径。它不声称 BaoStock 已提供这些字段，也不改变已冻结模型、标签、概率或评分公式。

当前样本审计显示：5 分钟 CSV 有 `date,time,code,open,high,low,close,volume,amount,adjustflag`；4 只当前存续证券在 3 个交易日各有 48 行，文件 hash 可核验。但 `time` 是区间起点还是终点、供应商历史首次可得时间、采集器当时收到时间、服务器数据版本、行级修订、来源完整水位及逐 5 分钟停牌/缺 bar 原因均未得到证明。因此：**该包可做有限字段/文件结构审计；不可作为点时确认性回测输入。** 详见 [BaoStock 样本源审计](baostock_sample_source_audit_2026-10-22.md) 和 [字段级入场映射](baostock_field_intake_mapping_r2_2026-10-22.md)。

本合同是 [10 轮执行计划 R2](optimization_10_round_execution_plan_2026-10-22.md) 中“一线1：bar 时间戳、完整性水位和抓取可得时间验收合同”的交付。它与 [manifest 字段规范](../research/data_intake_manifest_spec_2026-10-22.md)、[B0/B-MAJ/B1 预登记补充](../research/intraday_b0_b1_acceptance_preregistration_addendum_2026-10-22.md) 以及 [目标时间语义审计](intraday_target_semantics_consistency_audit_2026-10-22.md) 配套使用。字段缺失不能靠估算、默认值、前向填充或改名来补齐。

## 2. 接入状态和准入层级

| 层级 | 可做的事 | 本地 BaoStock 探测包状态 |
|---|---|---|
| 文件/字段审计 | 查看已留存文件结构、现有列、字节数、文件 SHA-256 和样本内空值/重复情况 | **有限通过**；只对现存 4 证券、3 日、576 根记录成立 |
| 规范化试解析 | 解析原始时间戳、枚举来源字段、按日历核对预期槽位 | **阻塞**；时间戳起止语义及完整性证明缺失 |
| 点时特征回放 | 按当时系统可见的输入重建预测 | **NO-GO**；逐版本 `first_available_at`/`received_at` 与历史修订链缺失 |
| 标签成熟/评分 | 建立精确目标端点并证明结果成熟 | **NO-GO**；包没有决策账本、目标成熟水位或与预测配对的标签 |
| 训练、模型晋级、生产 | 训练或发布模型结果 | **NO-GO**；除上述数据缺口外，数据服务缓存/训练及结果用途授权未确认 |

数据使用权是用途级门槛，不等同于字段质量。客户端开源许可不替代数据服务许可。rights 未确认时，拒绝相应的持久化、训练或展示用途；不要把这个问题记成模型的 `non_evaluable` 样本来绕过授权门槛。

## 3. 必需的规范化输入

### 3.1 每条 bar 行

下表是规范化后的最小行合同。上游可缺字段；接收层不得伪造，缺失项必须保留为明确的 `unknown/null` 并按第 7 节裁定。

| 字段 | 类型/约束 | 说明 |
|---|---|---|
| `exchange`、`code` | 枚举、证券代码 | 沪/深交易所及带交易所前缀的证券代码；不得从当前上市池反推历史在市范围 |
| `trade_date`、`session_id` | `YYYY-MM-DD`、`morning/afternoon` | 按交易所本地日历归属；午休不是连续交易 session |
| `raw_timestamp` | 原始字符串/整数，原样保存 | 服务返回的时间字段；不能覆盖或只保存解析后的时间 |
| `provider_timestamp_basis` | `interval_start` / `interval_end` / `unknown` | 必须有提供方字段说明、产品版本或可追溯文档证据。`unknown` 不可进入确认性评估 |
| `bar_start_at`、`bar_end_at` | RFC 3339，必须带 `+08:00` | 规范化区间边界；统一用半开区间 `[bar_start_at, bar_end_at)` 表达。另保留提供方对收盘竞价/边界成交的构造规则 |
| `timezone`、`calendar_id`、`calendar_version` | 固定为 `Asia/Shanghai` 及可追溯版本 | naive timestamp 拒收；日历须给出逐日交易/休市状态、连续 session 边界和 5 分钟预期槽位 |
| `open/high/low/close`、`volume`、`amount` | 有限数值；价格非负且 OHLC 关系成立，量额非负 | 一行一代码、一交易日、一预期区间；禁止重复行静默 `keep last` |
| `adjustment_basis` | `unadjusted` / `forward_adjusted` / `back_adjusted` / 明确版本化的其它口径 | 同一特征/标签比较中不可混用。记录原始供应商字段及字段解释版本 |
| `provider_id/product_id`、`api_version`、`server_data_version`、`schema_version` | 可追溯字符串；不支持时明确 `unknown` | 客户端包版本不等于服务器历史数据版本。未知值保留为未知，不以客户端版本代填 |
| `source_row_id`、`revision_id`、`supersedes_revision_id` | 提供方 ID/修订标识；如供应商不提供须显式缺失 | 每个版本是一条不可变记录；不可用当前修订覆盖历史 as-known 值 |
| `first_available_at` | RFC 3339 时刻，含 offset | 对应这一行/版本第一次可从数据源取得的时刻，不是 `bar_end_at`，也不是本次回补时间 |
| `received_at` | RFC 3339 时刻，含 offset | 本系统/采集器首次完整收到这一行/版本的时刻。若没有当时的采集日志，不可回填为历史时刻 |
| `retrieved_at` | RFC 3339 时刻，含 offset | 本次下载/读取的真实时刻；用于数据操作审计，不可代替 `first_available_at` 或历史 `received_at` |
| `row_sha256` | 64 位十六进制 | 原始记录字节的 hash；若同时计算规范化行 hash，需分别命名和固定序列化算法 |
| `bar_observation_status` | 枚举，见 5.3 | 每个预期槽位都要有观测行或 gap-ledger 记录，禁止无声丢行 |
| `security_state_ref`、`limit_state_ref` | PIT 状态记录引用或明确未知 | 状态另存版本化时间区间、来源、可得时间和 hash；不得用当前 ST/停牌状态替代历史状态 |

### 3.2 包级 manifest 与文件级完整性

包级 manifest 至少包含 `manifest_version`、`package_id`、生成时间、研究用途、沪深主板范围、provider/product/API/client/server/schema/terms 版本、交易时区、日历和交易时段版本、调整口径、许可证据引用、文件清单、覆盖水位、修订策略及接收结论。字段规范沿用既有 manifest 文档；本表不替代其 rights 与 PIT 要求。

每个文件必须记录相对路径、格式、byte size、数据行数、SHA-256、代码/日期/时段范围、频率、生成时间及该文件对应的来源/修订版本。manifest 的 hash 应由外部清单或 detached checksum 记录，避免自包含 hash。

每个代码×交易日×session×频率×调整口径的 coverage 条目必须记录：

- 交易日历版本计算的 `expected_slots` 和 `expected_count`；实际 `observed_count`、重复、超时段、无效/隔离行数量。
- 每个缺失预期槽位的 `missing_reason`，而非只给一个总缺失数。
- `watermark_kind`（供应商、采集器或本地校验）、`complete_through_at`、水位来源/版本及 `coverage_status=complete/incomplete/unknown`。
- 本地“所有预期槽位都观察到”只证明文件与所选日历的集合相符；若没有可追溯的供应商/采集器最终水位，不能宣称供应商历史已完整或不可修订。

当前冻结模型时钟采用 5 分钟 slot 序列 `09:35…11:30`、`13:05…15:00`，普通完整交易日为 48 个端点槽位。这是模型/日历合同中的预期表，不是对 BaoStock 原始 `time` 字段语义的推断。上游原始时间必须经文档确认并归一化到 `bar_end_at`，再按版本化日历逐槽对齐。

### 3.3 示例结构（规范，不代表 BaoStock 已返回）

```json
{
  "manifest_version": "cn-a-5m-intake-v1",
  "package_id": "immutable-id",
  "provider": {
    "provider_id": "required",
    "product_id": "required",
    "api_version": "unknown-if-not-published",
    "client_version": "record-exact-version",
    "server_data_version": null,
    "schema_version": null,
    "terms_version": null
  },
  "timezone": "Asia/Shanghai",
  "calendar": {"calendar_id": "SSE_SZSE", "calendar_version": "required"},
  "file": {
    "path": "bars_5m.csv",
    "row_count": 0,
    "byte_size": 0,
    "sha256": "64-hex-digest"
  },
  "coverage": [{
    "code": "sh.600000",
    "trade_date": "YYYY-MM-DD",
    "session_id": "morning",
    "frequency": "5m",
    "expected_count": 24,
    "observed_count": 0,
    "missing_slots": [],
    "complete_through_at": null,
    "coverage_status": "unknown"
  }]
}
```

示例中的 `required/unknown/null` 是提示接收端不能静默填值；不符合类型的文字不是可直接准入的真实 manifest。许可记录应按用途包含 `local_storage`、`offline_research`、`model_training`、`derived_output_display`、`public_service`、`redistribution`，以及条款版本、授权主体、有效期和证据 hash。

## 4. 时间与 PIT 规则

### 4.1 bar 时间语义

1. `raw_timestamp` 表示数据事件标签，必须明确由供应商定义为 bar 区间起点或终点；规范层同时保存 `bar_start_at`、`bar_end_at`。原始时间戳与规范化边界的转换规则须固定到产品/模式版本，并通过交易时段日历核对。
2. 不能根据样本恰好有 09:35、11:30、13:05、15:00，或每天刚好 48 行，就推断这些时间是 bar 终点。若来源文档、版本化样例或供应商确认无法确定起点/终点及竞价处理，整个数据包对目标评估**拒收/NO-GO**；最多保留为非确认性的文件结构样本。
3. 所有时刻均同时带 `Asia/Shanghai` 和 `+08:00` 明示值。禁止把 UTC、无时区本地时间、采集时间和交易事件时间相互转换后覆盖原始值。

### 4.2 `first_available_at` 与 `received_at` 不可互换

- `bar_end_at`：市场区间结束的事件时间。它说明这根 K 线描述哪个区间，不说明何时可供策略读取。
- `first_available_at`：供应商首次提供该具体记录/修订的时刻，需由供应商历史快照、发布日志或有版本证据的源接口时间支持。
- `received_at`：本项目采集器实际收到该字节/版本的时刻；只有当时带时间戳的不可变采集日志能支持历史重建。
- `retrieved_at`：当前读取/回补的时间。事后下载一年前的 CSV 时，不能把交易日、bar 结束或声称的供应商覆盖时间写成本系统当年的 `received_at`。

对于“本系统当时可见”回放，行版本只有在 `first_available_at <= feature_cutoff_at` **且** `received_at <= feature_cutoff_at` 时可作输入；若研究声明的是“假设当时可调用供应商”的反事实回放，必须单独登记该 estimand 和证据，不能与实际系统回放混称。输入首次可得时间晚于 cutoff，按既有 PIT 契约标记 `rejected_future`；任一必要时间缺失/无法验证，则该决策为 `non_evaluable`。目标 bar 的到达属于结果标签，不得反过来进入预测特征。

历史修订按当时版本重建：同一 bar 有多版本时，cutoff 后发布/收到的修订不得替换 cutoff 时可见的旧版本。缺供应商历史修订链或项目历史接收日志时，当前最终文件 hash 只能证明“现在读取的文件字节”，不能证明旧时可见数据内容。

## 5. 交易日历、session、停牌与缺 bar

### 5.1 交易时段与槽位

以版本化沪深交易所日历为准，至少载明交易日、临时休市、上午/下午 session、午休边界及 bar 构造方式。常规时段按 `09:30–11:30`、`13:00–15:00` 建模；5 分钟模型的规范端点槽为 `09:35…11:30` 与 `13:05…15:00`。这要求每个槽的来源区间语义已经确认，不能只依赖系统时间或文件行数。

午休是 session 边界，不是一根 bar，不得插值、填充、累积成“午休 bar”，也不得把下午第一根的真实 `bar_end_at` 改写为上午 +5 分钟。

### 5.2 覆盖水位

按 `exchange, code, trade_date, session_id, frequency, adjustment_basis` 给出 coverage。未到交易日终/供应商最终化水位的记录为 `pending`；日历预期槽位不齐、来源被截断或缺失原因未知为 `incomplete/unknown`。`observed_count == expected_count` 是必要而非充分条件：仍须确认时间戳映射无偏移、无额外/重复槽，并有数据冻结版本和完整水位。

不对缺少的 bar 自动补前值、线性插值或用下一根替代。只要模型输入窗口中缺失会改变现有 `feature_frame` 因果特征/连续性，决策行不能入确认性分母；可保留缺口记录以报告覆盖率。

### 5.3 状态字典

每个日历预期槽位必须有一项实际 bar 或 gap-ledger 记录：

| 状态 | 解释 | 标签/模型处理 |
|---|---|---|
| `observed` | 有效、唯一、符合 OHLCV 约束的 bar | 可继续检查 PIT、完整性和交易状态 |
| `observed_zero_volume` | 源明确给出零成交量/金额 | 不伪造价格变化；当前校准标签要求目标成交量 `> 0`，故标签记 `no_trade`，不计方向成熟样本 |
| `confirmed_suspended` | 有带 PIT 来源/生效时间的停牌状态证明 | 不可用前收盘填成可交易 bar；相关结果记 `no_trade`，独立执行效用仍不可据此推断 |
| `provider_gap` | 日历应有槽位但提供方/文件没有对应数据 | `missing_data` 或 `non_evaluable`，记录缺口；不能当成停牌 |
| `exchange_closed` / `scheduled_break` | 该时刻非预期交易槽/午休/休市 | 不是缺 bar；只用于判定无合法目标或正确的 session 归属 |
| `unknown` | 无法区分停牌、零成交、漏抓或上游缺数 | `non_evaluable`；禁止按 0 收益或 `no_trade` 猜测 |

5m 文件没有逐槽 ST/停牌/涨跌停状态时，不能拿稀疏日线 `tradestatus/isST` 覆盖成盘中真值。方向标签与成交可执行性分开：即使某个限价 bar 的成交量大于零、方向标签可以计算，也不表示策略能按假设价成交；成交回测要另有涨跌停队列/可成交证据与成本合同。

## 6. 与现有 B0 / 预登记目标的映射

本节是对接，不改变目标。冻结实现 `analysis/intraday_calibrated_model.py` 的 `target_at` 用 5 分钟 slot 数推进 `HORIZONS=(5,15,30,60)`；`scripts/calibrate_intraday_model.py` 在同一交易日按 slot shift 取未来 `close`，并要求 slot 差等于 horizon 对应步数、目标 bar 成交量大于 0。当前 B0 因而是按交易时段推进的端点价格变化模型。现行 +5 预登记另把两种口径分开：`clock_5m` 是唯一确认性主口径，`next_tradable_bar` 是诊断口径；不能混分。

对接前提：把一个决策锚点统一表达为已确认 `anchor_bar_end_at`，目标为精确的 `target_bar_end_at`。同一组有序规范槽位、相同价格口径、相同交易日和同一 `target_definition` 下，B0、B-MAJ、B1 才能按相同决策行配对。目标端点缺失不能取“下一条现存数据”。

| 目标定义 | 目标端点与时钟 | 午休/收盘边界 | 状态与用途 |
|---|---|---|---|
| `clock_5m` | 目标 bar 的 `bar_end_at == anchor_bar_end_at + 5 wall-clock minutes`，且两端属于同一个连续 session | 11:30 锚点的 11:35 不属于交易 session；不向 13:05 顺延。15:00 无当日未来端点 | 没有精确目标时记 `non_evaluable`，reason=`outside_session`；唯一确认性主口径 |
| `next_tradable_bar` | 沿冻结交易槽序列前移 1 个 5m slot，使用精确预期槽的 bar end，而非“下一条观察到的行” | 11:30→13:05，名义交易时钟 5 分钟、墙钟 95 分钟；写 `cross_lunch=true`、`elapsed_wall_clock_minutes=95`。15:00 不跨日补目标 | 仅诊断 B0 原 slot 行为；不能称为严格墙钟 +5m，不能单独通过验收 |

示例与标签规则以预登记为准：11:25→11:30 对两个 +5m 目标都可有精确端点；13:05→13:10 两口径相同；11:30 的严格墙钟目标无交易 bar，但 next-slot 为 13:05。每条目标行需保存 `target_definition`、`horizon_minutes`、`anchor_bar_end_at`、`target_bar_end_at`、`elapsed_wall_clock_minutes`、`cross_lunch`、日历/规范化版本、价格来源与 hash。

对于可计算的 +5m 端点，沿用预登记的标签而非新造门槛：`r = 100 × (P1/P0 − 1)`，`P0/P1` 是锚点/目标 bar 的 `close`；冻结 `neutral_band(x, 5)` 公式 `b=max(0.03, 0.5×tick_pct, volatility_12×sqrt(5/5)×0.15)`；`r<=−b` 为 Down、`−b<r<b` 为 Neutral、`r>=b` 为 Up。`target_at` 和成熟时间必须用规范化 bar 区间端点；不以日历日期、下载时刻或最后一行代替目标端点。方向/概率表现不代表收益或可成交性。

标签只有在目标槽位精确到达、bar 校验通过、对应来源版本已收到，并且覆盖水位确认目标区间数据完整后才可变为 `mature`。成熟前为 `pending`；目标确认零成交/停牌为 `no_trade`；应有目标 bar 但来源缺失/被截断为 `missing_data`；来源/时区/状态/目标口径不足以判断为 `non_evaluable`。另存真实 `maturity_at`，不得把目标 `bar_end_at` 自动当成标签生成/可见时刻。候选与基线必须按同一 `decision_id + target_definition + target_at + outcome_definition_version` 配对。

## 7. 拒收、隔离和 `non_evaluable` 规则

所有不合格项写入拒收/隔离账本并保留原因；不得从分母里默默删除。`rejected` 表示输入违反接入/因果契约；`non_evaluable` 表示无法可靠判断该决策/期限结果；两者都不能算作模型错误/正确。

| 判定 | 条件（含理由码建议） | 范围 |
|---|---|---|
| 拒收数据包/用途 | rights 对目标用途 `unconfirmed/prohibited`（`rights_unconfirmed`/`rights_prohibited`）；provider/product 不可识别；文件/manifest SHA 或 byte size/row count 不符（`file_hash_mismatch`、`file_count_mismatch`）；时区或 timestamp basis 声明与样本/日历冲突（`timestamp_semantics_conflict`）；非 5m、错误证券范围、无法识别 schema；相同主键出现内容冲突且修订不能解释 | 包或文件；可留只读隔离副本供结构审计，不用于 PIT/训练 |
| 隔离单行 | 无效/负 OHLCV、high/low 关系不成立、重复键、预期时段外、不可能/不单调区间（`invalid_ohlcv`、`duplicate_bar`、`off_calendar_slot`）；hash 不符；未知修订被静默覆盖 | 行；不能覆盖可疑项后继续假定全日完整，需更新 gap ledger |
| `rejected_future` 决策输入 | 任一特征行/版本的 `first_available_at` 或实际 `received_at` 晚于 `feature_cutoff_at`；使用 cutoff 后修订来替换旧值（`input_available_after_cutoff`、`revision_after_cutoff`） | 决策；PIT 契约已有此状态，禁止放入可评分决策集 |
| `non_evaluable` 决策 | 必需 `first_available_at`/历史 `received_at`、版本、hash、时区、日历或证券状态未知；有未解决的预期槽缺口；输入窗口因停牌/漏 bar 无法满足冻结特征所需连续性；本地现存文件没有该时点的历史捕获证据（相应 reason: `missing_availability_time`、`missing_system_receipt_time`、`unknown_version`、`unknown_calendar`、`unknown_security_state`、`source_incomplete`、`unresolved_bar_gap`） | 决策与特征窗口；记录在完整分母账本，但不计算概率评分 |
| `non_evaluable` 期限/标签 | 严格墙钟端点不存在（`outside_session`）；精确目标槽无行且原因未证实（`target_bar_missing`）；目标版本/标签未成熟或完整水位未知（`target_pending`/`target_not_mature`/`watermark_unknown`）；目标成交量为零或有明确停牌（若原语义按校准器则标 `no_trade`，不算方向标签）；公司行动/价格口径冲突或目标跨到次日；样本目标口径缺失（`target_definition_missing`） | 只对该 horizon/target_definition；其他可独立成熟的期限不能被连带误算 |

补充原则：

1. 目标源缺数不能按“未涨/持平”填标签；所有删行、重复合并、回补和修订必须保留 before/after hash 与 reason。
2. 日历没有预期交易的午休/休市不是数据缺口；日历预期交易但没有对应 bar 才是 gap。若不知道当天是否开市/停牌，状态是 `unknown/non_evaluable`，不是 `exchange_closed` 或 `confirmed_suspended`。
3. `received_at` 晚于历史 cutoff 对实际系统 PIT 回放不合格；事后回补可以用于覆盖/算法脚手架诊断，但应打 `retrospective_only`，不得转换为已成熟盲测样本。
4. 现有 PIT label state 兼容集合为 `pending/mature/no_trade/missing_data/non_evaluable`；`outside_session` 是精确目标未定义/不适用的 reason，不新增成可计分方向类。拒收原因另作 package/row/decision status，不扩展或混淆概率类别。

## 8. 对当前 BaoStock 样本的逐字段裁决

| 合同部分 | 现有样本证据 | 入场结果 |
|---|---|---|
| 代码、交易日期、OHLCV/amount、5m 频率 | CSV 列存在；576 行、4 代码 × 3 日期、每代码日期 48 行；样本内未见空值/重复 | 文件结构层有限通过 |
| 文件级版本/大小/hash | manifest 有客户端版本和 5 个 CSV 的大小/hash；SHA 与现有文件吻合 | 文件层可复核；不是逐行版本证明 |
| 起点/终点与精确边界 | 有 `date/time` 原值，09:35 至 15:00；资料未证明时间是区间起点还是终点，未说明 close auction/bar 边界 | 时间归一化阻塞；不能进入模型端点标签 |
| 时区/交易日历/slot 完整性 | manifest 有 `Asia/Shanghai` 上下文，样本每日 48 行；没有合同化提供方时段语义/版本水位 | 只能说所选文件行数符合当前假设；完整水位 unknown |
| first availability/receipt/revision | 未见逐行 `first_available_at`、历史 `received_at`、服务端版本或逐行 revision/hash | PIT 回放 NO-GO |
| 复权与公司行动 | 保存 `adjustflag=3` 并命名为未复权样本；无版本化公司行动/调整因子及可得时间 | 同日价格端点可按明确 raw basis 做结构研究；价格口径/跨日结果不据此扩展 |
| 停牌、零成交与缺 bar | 5m 样本没有逐槽状态/gap ledger；日线状态仅有限截面 | 状态/标签成熟 NO-GO，不得把少行归为停牌 |
| 决策/结果与标签成熟 | 行情样本没有 decision ID、anchor/target 配对、maturity 水位或冻结模型的对应预测 | 确认性标签配对数为 0；没有模型准确率结论 |
| 授权用途 | 公开材料尚未证实长期缓存、训练、模型及派生展示权 | 对相应持续化/训练用途 NO-GO |

## 9. 最小解阻清单和验收口径

向供应商/授权方一次性要求：

1. 产品/API/schema/服务器数据版本和条款版本；明确允许本地留存、离线历史验证、模型训练和派生结果展示的书面范围。
2. 5m 时间字段逐列说明：区间起/终点、时区、session/午休/竞价构造、复权字段含义、修订历史与服务端 finalization/watermark；给有版本的样例。
3. 历史 `first_available_at` 或等价发布时间/版本记录。另由项目采集器留存不可变 `received_at`、原始响应/hash；供应商发布时间不能代替本系统实际收取时间。
4. 逐代码/日/session 交易日历与 expected slot 清单、停牌/零成交/风险状态、缺口原因、已退市证券范围和完整性水位；缺项必须明确列出。
5. 每个数据文件的行数、字节数、SHA-256、版本；每行/修订的稳定 ID、row hash、修订与替代关系；未提供者须声明，不能伪造。

数据包验收先冻结 manifest/hash，校验 rights 与 schema，再进行原始时间语义证明、规范化、calendar slot 完整性、PIT availability 和状态/gap ledger 对账，最后才配对已冻结的 B0/B-MAJ/B1 与标签。每个阶段报告 package/row/decision/horizon 的输入数、拒收数、non-evaluable 数及 reason；确认为 0 时照实报告 0。没有每阶段数量与明细索引，不算接入验收完成。

**最终裁定：**本合同给出了可实施的 bar 入场门槛和现有目标口径映射，但当前样本只能满足有限文件结构审计。首要 blockers 是 timestamp basis、PIT 可得/接收版本、完整性水位/停牌 gap ledger 和使用许可；在这些前置项解除前，不创建新的 5m 回测，不报告命中率、Brier 或预测收益。

