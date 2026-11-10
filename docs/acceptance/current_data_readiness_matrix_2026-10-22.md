# 当前可执行数据就绪矩阵

盘点日期：2026-10-22（Asia/Shanghai）  
范围：仅检查实验副本现有数据包/清单和本地基线文件；R2/R4 数字只引用已记录的只读盘点。没有查询、打开或复制生产 SQLite，没有网络采集，没有运行预测、回测或测试，也没有修改代码。本文只报告现有文件能支持什么，不重复数据合同/schema。

## 结论摘要

实验副本的数据包目录只有一份导出清单和两份 JSONL：5 分钟预测快照 476 行、预测样本 282 行。两份 JSONL 均可完整逐行读取，逐文件 SHA-256 与导出清单记录相符。预测样本中非空标签字段数为 5/15/30/60 分钟 260/220/160/40；282 行的导出成熟度字段均为 unknown_not_persisted。标签键存在、全行有 labeled_at 属性、或一个时点填过标签，都不能证明该期限标签成熟、目标行情完整或可用于准确率验收。

当前 lab 没有 OHLCV、交易日历、历史证券状态、涨跌停规则、公司行动、财报、资金流、龙虎榜、正式多日决策/结果或可执行成交文件。R2 报告所列的 1,081,038 条日线及生产库行数只是历史盘点证据，不是 lab 可读数据。当前无法进行 5 分钟行情回放、严格 PIT 验收或基于成熟标签的性能验收。

## 状态含义

- **lab 可读**：数据文件实际位于实验副本，并可逐行解析；行数只指该副本文件。
- **部分可读**：有相关快照或汇总字段，但缺少合同要求的来源血缘、时序或关联字段。
- **缺失**：lab 数据包内没有对应数据文件；lab 可读行数记为 0。此值不代表生产数据库或供应商的真实数据量。
- **无法证明**：文件/汇总存在，但没有该项所需的逐条来源版本、首次可得时间、完整性或成熟状态证据。

## 必需数据就绪矩阵

| 必需数据集 / 合同字段 | Lab 文件与可读行数 | 来源版本、哈希、首次可得时间 | 状态/成熟标签证据 | 对应阻塞 |
|---|---|---|---|---|
| **5m OHLCV（a_share_bar_5m.v1）**：exchange、code、trade_date、bar_start_at、bar_end_at、OHLC、volume、amount、provider_id/version、provider_event_at、first_available_at、received_at、revision_id、adjustment_basis/factor_version、row_sha256 | 无；0 行 | 没有 bar 文件或行哈希。全包导出 JSONL 均没有 provider/version 或 first_available_at | 无完整性/成熟状态文件 | 无连续 5m 价格基础；不能复算 horizon 目标、可得时点或 bar 缺口 |
| **1d OHLCV（a_share_bar_1d.v1）**：证券/交易日键、OHLCV、来源版本、可得时间、复权口径/因子版本、行哈希 | 无；0 行 | lab 没有日线文件。R2 报告记录运行库 1,081,038 行、2,321 代码、520 日期（2024-09-26—2026-10-21），但源数据库被 LAB_BASELINE 明确排除且未在本次读取 | 无 lab 覆盖/成熟标签可查 | R2 数字不可当成 lab 行数；3 交易日探索也缺可复核日线及 PIT 配套 |
| **交易日历（a_share_calendar.v1）**：exchange、trade_date、session_id、开/收市时刻、休市区间、生效时间、provider/version、row hash | 无；0 行 | 无文件/版本/哈希/首次可得时间 | 无版本化交易时段，无法证明 5m 预期 bar 数 | 无法分辨非交易时段、半日市、停牌与行情缺口 |
| **历史证券主表（a_share_security_master_pit.v1）**：exchange、code、board/type、listing/delisting、有效起止、published/first_available、status、provider/version、revision/hash | 无；0 行 | 无文件或 PIT 版本证据 | 无含退市证券的历史 universe | 当前股票列表不能重建决策当时可知的点时股票池 |
| **历史证券状态（a_share_security_status_pit.v1）**：ST/风险警示/停复牌/上市退市等 status_type/value、effective interval、published/first_available、provider/version/revision/hash | 无；0 行 | 无文件或逐条时间血缘 | 无历史状态状态序列 | 无法按决策时点过滤资格、定义停牌缺 bar 或成交限制 |
| **逐证券逐日涨跌停规则（a_share_price_limit_rules_pit.v1）**：code/date、board/type、上下限价、rule id/version、生效/可得时间、provider/hash | 无；0 行 | 无文件、规则版本或首次可得时间 | 无规则状态 | 无法判断触板期间是否可成交，也无法复核历史涨跌幅约束 |
| **公司行动/复权因子（a_share_corporate_actions_pit.v1）**：证券、事件类型、公告/生效/首次可得时间、因子值/版本、provider/revision/hash | 无；0 行 | 无事件历史或调整版本 | 无 | 收益标签的公司行动处理不可复现，无法证明复权口径无前视 |
| **基准指数日线（候选支持表）**：指数标识、交易日、OHLC/收益、provider/version/first_available/hash | 无；0 行 | lab 未导出。R2 的 market_daily 8,566 行/7 代码是生产盘点汇总，表中无资产类别字段，不能单凭代码判定均为指数 | 无 lab 覆盖和对应关系 | 无法在副本中核实基准标识、连续性或收益口径 |
| **财务报表 PIT（a_share_financial_statements_pit.v1）**：报告期、公告/修订/first_available 时间、版本、字段单位、证券键及行哈希 | 无；0 行 | 无文件、公告到达时间或修订链 | 无 as-known 历史值 | 不能把当前最新财报值回填到历史特征 |
| **资金流 PIT（a_share_moneyflow_pit.v1）**：证券、区间、字段定义/单位、provider/version、event/first_available/received 时间、revision/hash | 无；0 行 | 无文件和字段定义 | 无 | 无法确认本地任何资金流特征的来源、时间口径或历史可用性 |
| **龙虎榜 PIT（a_share_dragon_tiger_pit.v1）**：证券/事件日期、发布日期/首次接口可见时间、机构字段版本、provider/revision/hash | 无；0 行 | 无文件或修订记录 | 无 | 无法验证历史龙虎榜特征是否点时 |
| **5m 预测/决策快照（a_share_decision_snapshot.v1 对照）**：decision_id、证券、forecast/cutoff、输入来源及可得时间、模型/特征/标签哈希、eligible/排除原因 | intraday_forecast_snapshot.jsonl；476 行可读 | 全文件 SHA-256 可核验；行内有 model_version，但无 provider_id/version、run/source ID、first_available_at、row/input/target/model hash、decision_id | 全 476 行 record_class 为 historical_prediction_already_viewed_exploratory；label_maturity 为 unknown_not_persisted。evaluation_json/evaluated_at 非空 443 行，但非成熟标签证明 | 仅可作已查看历史的探索留档；预测与目标行情版本无法逐条复原，不得做盲测或新准确率验收 |
| **5m 逐期限标签（a_share_label_5m.v1）**：decision_id/code/horizon、forecast_at、target_at、maturity_at、label/status、missing_reason、目标来源/完整水位/hash | intraday_prediction_sample.jsonl；282 行可读 | 全文件 SHA-256 可核验；逐行无 provider/version、first_available_at、目标行情/行哈希；只有统一 labeled_at | 非空 labels_json 260/282；期限非空键 +5/+15/+30/+60 分别 260/220/160/40；label_maturity 282/282 为 unknown_not_persisted。没有逐期限 target_at、maturity_at、missing_reason 或 complete watermark | 可报告“已有标签键”分母，不能报告成熟标签分母、缺失率或预测率；空标签不能解释成 mature_missing |
| **多日正式研判快照/资格分母（a_share_decision_snapshot.v1）**：decision_id/code/cutoff、候选来源、eligible、分项评分/覆盖、失败原因、规则与输入 hash | lab 数据包无文件；0 行 | 无 | R2 记录 production batch_analysis 89 行/24 代码、stock_push_scan 484 行/174 代码；这些快照未导入 lab，且资格字段不完整 | 无法在本副本配对正式研判、未通过候选与结果标签；不能用代码/日期近似 join |
| **多日 1/3/5d 成熟标签（a_share_label_multiday.v1）**：decision_id/code/horizon、目标/成熟时间、净/毛收益定义、状态/缺失原因、价格来源/复权 hash | lab 数据包无文件；0 行 | 无 | R2 旧 backtest_recommendation 共 12 行，11 行有 1d，3d/5d 为 0；不在 lab 包中，也没有可靠的正式决策 ID 关联 | 没有可用于 lab 比较的多日标签；历史已看记录不能作为独立盲测 |
| **报价/逐笔/订单/成交/fills（执行分析可选项）**：交易所时刻、供应商可得时间、买卖价/成交/深度、费用与撮合规则版本 | 无；0 行 | 无来源授权、版本、行哈希 | 无真实 fill 或盘口记录 | 不支持订单流、队列成交、滑点或真实成交收益主张；只有新增获准数据才可评估 |

## Lab 数据包实际文件清单

以下是数据包目录内实际存在的全部文件。哈希由本次对副本文件本身计算；两份 JSONL 的文件哈希与 EXPORT_MANIFEST 中声明值一致。EXPORT_MANIFEST 的 source.database_sha256 是清单中声明的生产源库哈希，本次没有读取该数据库来独立核验。

| 文件（相对 lab 根目录） | 存在/可读 | 行数或对象数 | 字节 | SHA-256 | 它能证明什么 |
|---|---:|---:|---:|---|---|
| lab_tmp/data/intraday_readonly_snapshot_20261022/EXPORT_MANIFEST.json | 是，可解析 JSON | 1 个对象 | 4,721 | 25DD64AB0432B1B5191F70ED19ED46D3B68E4B025881CF55C22284E83CB33469 | 声明来源库路径/hash、导出字段白名单、导出行数、快照文件哈希及限制；不是供应商条款或逐条来源证明 |
| lab_tmp/data/intraday_readonly_snapshot_20261022/intraday_forecast_snapshot.jsonl | 是，476/476 行可解析 | 476 | 974,175 | 51EE5640A92C0876577A2B5C2806E0573FE14F68D00928BEEFD0F6BC5E0E5A08 | 固定文件内容完整性；不证明数据供应商、可得时点、来源行或成熟标签 |
| lab_tmp/data/intraday_readonly_snapshot_20261022/intraday_prediction_sample.jsonl | 是，282/282 行可解析 | 282 | 302,301 | 6CDD6440F1DA11BC409AB9128370754B359A2CB58CE015A0DD096D7B4B062B96 | 固定样本快照及其现有非空 label 键；不证明目标数据成熟性或来源 PIT |

没有发现其它非测试 fixture 的 CSV/Parquet/JSONL 数据文件，也没有 lab 日线/5m 行情文件。以下文件是旁证或模型工件，不计为行情/标签数据：

| 旁证/工件（相对 lab 根目录） | 存在 | 字节 | SHA-256 | 说明 |
|---|---:|---:|---|---|
| LAB_ISOLATION.txt | 是 | 393 | 10C7894752F8633089F32A858CE8A2761AF4B29A2F5AF11BDA90519CDEC3A19B | 记录隔离副本排除了 SQLite/WAL、runtime/data、凭据、缓存和模型大文件 |
| docs/acceptance/LAB_BASELINE.md | 是 | 5,221 | F14A582C04AE0FF2EDB7DFDACE9E719048537BAE8059683D881957425329251C | 确认生产 DB/运行数据被排除，并记录 R2/R4 旧样本概览 |
| docs/research/data_source_coverage_and_intake_checklist_2026-10-22.md | 是 | 16,691 | E881985C4E72C1F5C5EA608D9293E5CEFC3AA860F6181B341DAE97B9D3EB6039 | 供应商、授权与数据包需求盘点 |
| docs/acceptance/data_intake_manifest_spec_2026-10-22.md | 是 | 40,118 | 790501679B04A8BC27F073E29913083B71CFA620EABA8E975BB9B5DA570C9965 | 前一阶段的 manifest 和字段合同规范；本报告只给当前状态，不重述 schema |
| lab_tmp/models/frozen_mainboard_v2.json | 是 | 3,075,159 | 348ED327DB6315352A776772B8A6D8B6CD3B3AA8290F8DB99C37DC15DEF30856 | 冻结模型文件副本及其文件 hash；不包含训练数据或来源版本证明 |

R2/R4 参考报告来自 E:\lumo-trade\docs\acceptance，均为现有 Markdown 盘点文件，本次只读报告，不打开数据库或 WAL：

- round2_intraday_sqlite_inventory_2026-10-21.md：476/282 行、两个库分开统计、非空 label 键、逐期限成熟状态和来源字段限制。
- round2_multiday_sqlite_inventory_2026-10-21.md：正式快照、旧收益回填和日线频率/覆盖。
- round4_intraday_t1_crossaudit_2026-10-21.md：双时钟、逐期限状态、完整性水位、目标标签与执行数据限制。
- round4_multiday_readiness_crossaudit_2026-10-21.md：历史股票池、公司行动、日历、费用/成交和正式决策关联阻塞。

## 可执行结论

1. 当前唯一能直接读的市场相关数据，是两份已查看日期的盘中预测/样本 JSONL；它们支持格式和现存字段盘点，不支持重新验证预测质量。
2. 当前 lab 无可用行情输入文件；不能从生产 R2 报告中的行数推导 lab 已就绪。
3. 启动任何未来性能评估前，至少要有经许可的数据包、源版本和行/文件 hash、first_available_at 或明确 PIT 限制、交易日与证券状态覆盖，以及逐 horizon 的 target_at、maturity_at、status 和 missing_reason。对于资格/收益评估，还要保留正式决策 ID、eligible 与执行口径。
4. 本报告没有创建数据包、复制新数据或改变实验输入。唯一新增文件为本文。


