# R4/10：BaoStock 5 分钟样本实际字段与时钟映射

日期：2026-10-22（Asia/Shanghai）  
范围：只读查看隔离实验区现存 `sample_5m_unadjusted.csv`、`manifest.json` 和已有 5 分钟输入/目标时钟验收材料。没有联网、扩采、改生产、写脚本或运行测试。本结论只针对这个小样本包。

## 摘要

当前样本能证明 CSV 有 10 列、时间字符串例子、四只证券在 2026-10-19 至 2026-10-21 每证券每日各 48 行，以及午休前后的时间标签。它**不能证明** `time` 是 5 分钟区间开始还是结束；从 09:35 首行、11:30 后接 13:05 的排列看，标签与“区间结束时刻”假设相容，但这只是推断，不能拿来生成 PIT 特征或目标。

当前包没有逐行 `received_at`、`first_available_at`、revision/supersedes、逐行哈希或来源完整水位。manifest 有包级创建/完成时间、调用耗时和文件 SHA-256，但这些不能恢复每根 bar 当时何时可见、后来是否被修订，或供应方何时宣布区间完整。

另一个独立层面：应用现有 `+5` 预测按**交易时段槽位**向前走。它在 11:30 预测到 13:05，墙钟相隔 95 分钟；严格墙钟 `+5` 是 11:35，此时没有交易 bar，所以应用没有伪造该口径的独立预测。这是应用的目标口径，**不证明 BaoStock 的 `time` 字段是区间终点**。

## 逐字段裁定

状态含义：**VERIFIED** = 当前包直接给出且可在本地样例核对；**UNKNOWN** = 字段或含义不够证明；**NOT_PRESENT** = 当前文件/manifest 中没有该字段或历史记录。

| 字段或语义 | 状态 | 当前包中的证据 | 能确认到什么 |
|---|---|---|---|
| CSV 物理列 | **VERIFIED** | `sample_5m_unadjusted.csv:1`：`date,time,code,open,high,low,close,volume,amount,adjustflag`；manifest 的 `5m_returned_fields` 同列 | 这是现存文件的确切 schema；没有 `bar_start_at`、`bar_end_at` 或 `interval_start/end` 列。 |
| `date` 样例 | **VERIFIED** | CSV `2026-10-19`、`2026-10-20`、`2026-10-21` | 文件只覆盖这 3 个交易日。 |
| `time` 原始字符串形状 | **VERIFIED** | 第 2 行 `20261019093500000`；源审计记录样本首个为 `YYYYMMDD093500000`、末个为 `YYYYMMDD150000000` | 看起来是 `YYYYMMDDHHMMSSsss` 的紧凑数字字符串；没有 UTC offset。不要把字符串格式等同于区间边界语义。 |
| `time` 是区间起点还是终点 | **UNKNOWN** | 同一代码 2026-10-19 可见 `11:25`（第 24 行）、`11:30`（第 25 行）、`13:05`（第 26 行）、`13:10`（第 27 行）；样本审计明确 API 文档未说明开始/结束 | 排列与“结束时刻”相容，但没有供应方定义或独立逐 bar 对齐证据。不得据此自动平移 5 分钟。 |
| 包级时区 | **VERIFIED（仅 manifest 声明）** | `manifest.json` 的 `timezone` 为 `Asia/Shanghai`；原始 `time` 值本身不带偏移 | 可以把 manifest 声明作为本地包上下文；不能声称每个原始 timestamp 自带时区，也不能从它判定 interval start/end。 |
| 证券代码、OHLCV、amount、adjustflag | **VERIFIED（字段存在）** | CSV header 和数据行；`sh.600000` 样例 `open=9.7200, high=9.7500, low=9.6600, close=9.7000, volume=3983300, amount=38667529.0000, adjustflag=3` | 只证明这些列和值已导出。manifest 将调整口径记为未复权；字段经济语义/历史修订版本不由行本身证明。 |
| 日数/样本规模 | **VERIFIED（仅包内计数）** | manifest：576 行；4 只代码 × 3 日 × 每代码/日期 48 行 | 说明当前导出数量；没有 calendar/expected-slot 清单，不能证明没有漏 bar 或全日完整。 |
| `first_available_at`（供应方首次可得） | **NOT_PRESENT** | CSV 列表不含该列；manifest `5m_returned_fields` 也不含 | 无法重建某一历史 cutoff 时供应方是否已经提供该行。 |
| `received_at`（本系统首次收到该行版本） | **NOT_PRESENT** | CSV 列表不含该列；manifest 只记包级创建/完成时间及 API 请求耗时，没有逐行 receipt 时间 | 包级完成时间不是逐行接收时刻；无法证明历史预测时本系统已收到每根 bar。 |
| `revision_id` / `supersedes_revision_id` / 行版本 | **NOT_PRESENT** | CSV 与 manifest 的 5m 字段中均没有这些键；manifest 只描述本次导出文件 | 没有 as-published 修订链，不能判断现在 CSV 是否覆盖过先前版本。 |
| 行级 `row_sha256` | **NOT_PRESENT** | CSV 每行没有 hash 列；manifest 仅记录整文件 SHA-256 | 文件 hash 可识别本次导出字节，不是逐行 hash，也不证明历史版本不可变。 |
| 服务端数据版本 / 逐行完成水位 | **NOT_PRESENT** | manifest 记录客户端 `baostock 0.9.4`、module `00.9.40` 和探测调用；没有 server data version、逐行 revision 或 `complete_through_at` | 客户端版本/请求成功不能替代服务端历史快照版本或来源完整水位。 |
| 逐槽缺 bar / 停牌 / 零成交原因 | **NOT_PRESENT** | CSV 仅含返回 bar；没有 gap ledger 或 5m 状态字段 | 48 行不能区分完整交易日、停牌、零成交、供应方遗漏或采集缺失。不得把缺行自动解释为停牌/休市。 |
| 应用 `+5` 目标时钟 | **VERIFIED（应用规格）** | `intraday_target_clock_display_2026-10-22.md` 第 8、20 行；目标时钟兼容审查第 13–15 行 | 应用按下一个交易时段 5 分钟槽位推进；11:30 → 13:05，跨午休墙钟 95 分钟；墙钟 11:35 没有 bar，因此无该时刻的独立预测。此为预测目标定义，不是供应商 timestamp basis。 |

## 对“具体缺什么”的核查记录

1. **CSV 表头证明字段缺失**：本地原文件第 1 行只列 10 个字段，上表列出的 `first_available_at`、`received_at`、revision、row hash、bar 起止点和完整水位都没有列。
2. **manifest 的 5 分钟字段清单证明字段缺失**：`manifest.json` 的 `5m_returned_fields` 只有 `date,time,code,open,high,low,close,volume,amount,adjustflag`。它的包级 `created_at_utc`、`completed_at_utc`、文档抓取时间和 `network_calls[].elapsed_seconds` 不包含逐行 receipt、修订或首次可得时间。
3. **已有源审计明确时间边界未证**：`baostock_sample_source_audit_2026-10-22.md` 第 55–60 行记录 09:35 至 15:00、午休区段，并明确 API 文档没说明 `time` 标记 bar 开始还是结束；09:35 像区间终点只是观察推断。该审计也在第 79 行指出服务端未提供逐行 `available_at`、修订号或 as-published 快照。
4. **既有输入合同把这些字段列为必需项并记录当前阻塞**：`baostock_5m_bar_input_contract_r2_2026-10-22.md` 第 38–46 行要求 `provider_timestamp_basis`、bar 起止、版本、`revision_id`、`first_available_at`、`received_at`；第 196–200 行把当前样本判为起止语义、availability/receipt/revision、完整水位及状态未知。

## 午休口径：两个时钟不能混为一谈

| 口径 | 示例 | 状态/解释 |
|---|---|---|
| BaoStock 原始 bar `time` | 样本在 `11:30` 后下一个可见标签为 `13:05` | **UNKNOWN**：这是原始标签序列。没有证据证明标签是区间起点或终点；也没有足够数据证明 48 行就是无缺口完整日。 |
| 应用模型的 `+5` 交易分钟目标 | 锚点 `11:30` → 目标 `13:05` | **VERIFIED（应用规格）**：按下一个交易时段槽位走；午休不计入 5 个交易分钟，墙钟跨越 95 分钟。 |
| 严格墙钟 `+5` 目标 | 锚点 `11:30` → `11:35` | **VERIFIED（应用规格）**：时刻在午休，没有该时刻 bar；应用标为没有该口径的独立预测。 |

结论：当前可以解释“为什么应用的 5 分钟目标会跨午休到 13:05”，但不能把这一行为用作 BaoStock bar `time` 的区间端点证明。要把样本放入严格 PIT 回放，仍须取得带版本的提供方时间定义、历史 availability/revision 证据，以及采集器当时的逐行 immutable receipt 与完整水位；缺项保持阻断，不能估算填补。

## 只读核查文件

- 原始样本：`E:\lumo-trade-lab-20261022\lab_tmp\data\baostock_probe_20261022\sample_5m_unadjusted.csv`
- 包 manifest：`E:\lumo-trade-lab-20261022\lab_tmp\data\baostock_probe_20261022\manifest.json`
- 既有源审计：`E:\lumo-trade-lab-20261022\docs\acceptance\baostock_sample_source_audit_2026-10-22.md`
- 既有 bar 输入合同：`E:\lumo-trade-lab-20261022\docs\acceptance\baostock_5m_bar_input_contract_r2_2026-10-22.md`
- 既有应用目标口径：`E:\lumo-trade-lab-20261022\docs\acceptance\intraday_target_clock_display_2026-10-22.md`、`E:\lumo-trade-lab-20261022\docs\research\intraday_target_clock_compatibility_review_2026-10-22.md`
