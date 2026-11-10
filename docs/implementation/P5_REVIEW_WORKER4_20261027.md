# P5 Worker4 只读复核：P0 因子诊断模块

日期：2026-10-27（Asia/Shanghai）

## 范围与哈希

本节只审查 `analysis/factor_diagnostics.py` 对应任务卡要求：输入合同、逐期限分母、成熟 confirmed 标签、固定 universe、P0 registry 引用、IC/五分位/换手、确定性和错误报告。没有运行测试或模块函数，也没有请求接口、读写业务数据或启动服务。CLI/JSONL 编排不在本次专项文件复核范围内，需与完整 runner 合并后再审查集成调用和 records 字节哈希校验。

| 文件 | SHA-256 |
|---|---|
| `analysis/factor_diagnostics.py`（复核起始） | `0728B72EE32A168D8539FBA679C6FCCE708E737DDF9F9F0AC0D02E40D71E620C` |
| `analysis/factors/registry.py` | `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43` |
| `analysis/factors/daily.py` | `83CA695BF3CE2D0A2B26248A384372B5D706B153ABC37F70E246D89570320A0E` |
| `analysis/quant_contracts.py` | `2E993552F7587EEE1EAB80150ED45E2C5492147C281DEDC3574F2783D020E76C` |
| `docs/implementation/P5_TASK_CARD_20261027.md` | `F5F8C375A9F4D8F2382F0C1964A39F844FBFE40A0049684396DAC2207D3DB43D` |

## 逐项结论

| 项目 | 静态证据 | 结论 / 最小建议 |
|---|---|---|
| 输入和 slot 合同 | 日期、code/exchange、horizon 1/2/3、target > anchor、重复 slot 与每个 security/anchor/horizon 重复约束在第 90–98、151–188 行；records 必须命中请求 slot、去重并匹配 factor_version 与对应 universe ref（第 207–218 行）。 | 主键和重复/未知槽位检查落实。`schema_version` 只校验非空，没有限制受支持版本（第 132–145 行）；`requested_slots` 可为空（第 167–169 行），建议拒绝空输入及未知 schema，使用固定错误码。 |
| 输入时间和冻结 universe | universe ref 解析并要求唯一 anchor（第 147–165 行）；记录 universe_id/as_of/hash 必须与 anchor ref 一致（第 225–235 行）。 | 股票池同一性按声明的 id/as_of/hash 检查。该模块未拒绝 `universe_as_of > anchor_date`，也只解析 `input_as_of`，不核对它是否晚于 anchor（第 117–129、225–239 行）。最小修法：解析日期/时间后做时点上界检查，阻止未来 universe 或未来输入进入历史因子诊断。 |
| label 与 target 状态、缺失分母 | `label_state`/`target_resolution` 当前只要求非空文本（第 237–239 行）；有效行严格要求 mature + confirmed + actual_return 非空（第 383–395 行）。每期限输出 requested/record/missing/mature/confirmed/paired 和状态计数（第 620–663 行）。 | 缺行、未成熟、未确认没有被填 0 或静默缩小请求分母，统计分母实现正确。合同边界仍宽：未知状态字符串会被接受后作为 reason/count 保留，但 target 状态也没有约束到冻结集合。建议明确合法枚举（label: pending/mature/unavailable/missing/ambiguous/unknown；target: confirmed/unconfirmed），非法值用稳定错误码拒绝；合法 `unknown` 仍保留计数。 |
| 因子值与 P0 引用 | 模块直接 `from analysis.factors.registry import DAILY_FACTOR_REGISTRY, DAILY_FACTOR_VERSION`，`FACTOR_KEYS` 来源于 registry（第 16–20 行）；factor_version 必须吻合（第 143–145、237 行）。factor_values 可整体为 null 或恰好包含六个注册 key，逐值有限/可空（第 249–268 行），不重算因子。registry 固定版本 `daily-p0-v1` 与六项 key；daily.py 是原计算来源。 | 符合“复用既有冻结 P0 值，不另算”。当 factor_values 缺失、缺 key、出现未知 key 或数值非法时有明确错误或整组 unavailable 路径。 |
| IC / RankIC / coverage | Pearson 使用中心化协方差；RankIC 对并列值分配平均秩后计算 Pearson（第 283–315、440–451 行）。每因子/anchor/horizon 用 requested slots 作分母，只有全截面 factor 与成熟 confirmed actual 齐全时才可计算，否则 unavailable（第 369–422 行）；常数因子/收益、截面不足有 reason code。 | 公式、全池覆盖和 unavailable 原因有静态证据；不完整截面不会用可用子样本悄悄换池。IC/RankIC 报告无量纲，收益和 spread 用小数单位（第 591–595、672–678 行）。 |
| Top/bottom 五分位 | 全截面按 factor 值排序，并以 code/exchange 稳定破同值，再切五组；不足 5 或空组 unavailable；输出等权收益、组样本数和 spread（第 450–515 行）。 | 计算可复现。边界 ties 会用证券 identity 确定性分配，形成确定分组，但不是“同值整体留在同一分位”；如任务方要求 ties 不拆分，需另定合同。 |
| 单边换手 | 对每 horizon/factor 按已有 anchor 日期排序，比较前后 top/bottom 身份交集，要求 universe hash 与完整成员集合一致；公式为 `1 - intersection/prior_group_n`，不可用时写 reason（第 527–584 行）。 | 公式与 hash/成员保护实现。日期配对取“排序后有输出的相邻日期”，没有验证其为相邻交易日；如果中间一个 requested anchor/horizon 整组缺席，可能把更远两日误当相邻。建议把请求锚点序列传入并检查连续交易日邻接，缺日时 turnover unavailable 并写 denominator/reason。 |
| 确定性与错误报告 | slots 按 anchor/horizon/code/exchange/target 排序；factor/日期固定顺序、tie breaker、reason 和状态字典排序（第 195、300–315、450–453、612–618、657–678 行）；错误采用 `FactorDiagnosticsError(code, message)`（第 26–35 行）。 | 纯诊断结果有静态确定性结构；本次没有通过行序打乱运行验证。错误信息有稳定 code。该模块只返回 Python dict，没有自身 JSON/Markdown 序列化、code hash 或实际输入 bytes SHA 校验；这些必须由 CLI/调用层负责，并在集成报告里确认。 |

## 本专项结论

- 已落实：P0 registry 引用、按 frozen manifest slot 保留完整分母、mature + confirmed 过滤、完整 universe 约束、IC/RankIC、五分位收益和单边换手公式，以及稳定排序/错误码结构。
- 待修或需冻结合同：拒绝空 slots 和未知 schema；校验 label/target 枚举；校验 universe/input as-of 不晚于 anchor；换手不能跨过缺失 anchor 冒充相邻；明确 factor ties 的五分位规则。
- 集成待补审：由 CLI/报告编排层验证 manifest.input_sha256 对应 records 原始字节，并把因子诊断结果及自身代码哈希纳入可追溯报告。本专项模块没有文件 I/O，不能独自完成这部分。
- 所有效果状态必须保持 `not_confirmed`。本复核为静态审查，不代表工程测试或效果确认通过。
- 复核结束源码 SHA-256：`0728B72EE32A168D8539FBA679C6FCCE708E737DDF9F9F0AC0D02E40D71E620C`


## P0 因子诊断修复复核（supersedes earlier gap findings）

本补充按 Worker2 修复候选复核，适用于下列 hash；不沿用旧版有关 as-of、状态枚举/schema 和跨缺口 turnover 的未修复结论。

- 文件：`analysis/factor_diagnostics.py`
- 复核开始 SHA-256：`BBC19F91E9121C2186AE3AE7037364C3C91927D0731E8494B7D7F7D2037BC0A4`
- 复核方式：只读代码检查；未运行测试。

| 检查项 | 当前代码证据 | 本版结论 |
|---|---|---|
| schema 与枚举 | manifest 精确要求 `daily-forecast-research-v1`（第 19–25、145–160 行）；record label 状态限制为 pending/mature/unavailable/missing/ambiguous/unknown，target_resolution 限制为 confirmed/unconfirmed（第 255–261 行）。 | 上版提出的 schema/状态枚举缺口已修正。 |
| universe/input as-of | timestamp 必须可解析且带时区；manifest universe_as_of 经 `_as_of_date` 与 anchor 比较，record input_as_of 也经同法检查（第 120–142、170–173、253–263 行）。 | 晚于 anchor 日期的 universe/input 会以固定错误码拒绝；要求的日期级前视保护已落实。检查按日期边界解释，而非同日盘中时刻边界。 |
| requested anchor 序列/换手不跨缺口 | `_apply_turnover` 接受完整 requested_anchor_dates；每个 requested date 都参与推进前一日期状态（第 551–589、612–621 行）。当前日期缺 horizon 组时更新前一日期并继续；后续日期遇到前一组缺失时写 `adjacent_requested_date_group_missing`，不会跨过该点计算（第 567–589 行）。调用处传入全部请求锚点的排序集合（第 656 行）。 | 上版提出的“按已产生 group 日期排序后可能跨缺失 anchor 配对”已修正。要求的 request 序列邻接缺口保护有直接证据。 |
| universe hash 与成员集合 | 每条记录必须与对应 anchor 的 universe_id/as_of/hash 全字段一致（第 245–252 行）；相邻有效 group 还需 universe_hash 一致及当前/前一期全部成员集合相同，否则 turnover unavailable 并带原因（第 582–591 行）。 | 同一股票池两层校验均在；变化时不混算 turnover。 |
| 请求分母及标签 | 逐期限仍按 requested manifest slots 计数；缺行/状态计数单列；截面 paired_n 不等于请求数时返回 unavailable（第 431–449、662–700 行）。成熟且 confirmed 且 actual 非空才进入统计（第 404–421 行）。 | 分母和标签规则保持正确。 |
| P0 引用、公式与确定性 | 仍直接读取 daily P0 registry/version；factor values 不重算。requested slots、日期/因子 group、同值打破顺序均有稳定排序；turnover 按 prior group count 算单边换手（第 16–20、243–290、450–515、633–656 行）。 | 上版正向结论保留。未运行打乱输入对照，因此只确认静态排序结构。 |

### 尚存的小项

- `_validate_manifest` 校验 `requested_slots` 是 list，但仍允许空 list（第 185–188 行）；`universe_refs` 同样允许空 list（第 162–165 行）。空输入会得到空 groups/零计数结果，而不是固定合同错误。若 P5 不接受空研究集，最小修法是在这两处要求非空并报稳定错误码。
- `_as_of_date` 把带时区 timestamp 转成其写法所在时区的 calendar date 后比较 anchor（第 135–142 行）。这是日期级限制；如果合同要求精确交易所收盘时刻，应冻结交易所时区/close cutoff 后另做 timestamp 比较。
- 本模块仍是纯函数，没有文件字节读取；records SHA 实际一致性校验和统一 JSON/Markdown 报告归属调用层，本专项没有确认该集成路径。

### 修复版结论

requested anchor 序列、同 universe hash/member set 检查、as-of 日期级边界及 schema/label/target enum 复核通过静态检查。剩余明确合同项为空 manifest 是否允许；工程测试、行序打乱确定性对照和 CLI 集成仍待组长 runner/集成审查。效果状态仍是 `not_confirmed`。

- 复核结束 SHA-256：`BBC19F91E9121C2186AE3AE7037364C3C91927D0731E8494B7D7F7D2037BC0A4`


## 空 manifest fail-closed 修复复核

- 审查文件：`analysis/factor_diagnostics.py`
- 起始 SHA-256：`28134F8511288449DEE870FEF8832B1CA4574E3D4E62F59942AD9EFD1A2A88AA`
- `_validate_manifest` 在确认 `universe_refs` / `requested_slots` 类型为 list 后分别拒绝空列表，固定错误码为 `empty_universe_refs`（第 162–166 行）和 `empty_requested_slots`（第 187–191 行）。验证顺序清楚，空列表不会继续生成空诊断结果。
- 本次只复核该修复及其 hash，未运行测试；调用层错误呈现仍需由工程验收覆盖。
- 复核结束 SHA-256：`28134F8511288449DEE870FEF8832B1CA4574E3D4E62F59942AD9EFD1A2A88AA`

