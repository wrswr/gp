# R2 BaoStock 样本与数据 Manifest 字段级入场映射

日期：2026-10-22  
范围：仅检查隔离 lab 的 manifest 规范、BaoStock 样本 manifest/CSV、R2/R4 已有 lab 审计摘要。未联网扩采、未访问生产目录/数据库、未改代码或数据库、未运行测试。  
用途：判断小样本能证明什么、不能证明什么，并给出确认性研究所需的最小许可与数据包。它不是回测或预测效果报告。

## 1. 裁定摘要

- **有限可证**：样本 manifest 显示 BaoStock Python 客户端 0.9.4、模块 00.9.40；接口探测记录 23/23 请求成功；5 个 CSV 文件的实际字节数和 SHA-256 与 manifest 一致。日线文件有 5,612 行（4 只代码各 1,403 行，2021-01-04 至 2026-10-21）；5 分钟文件有 576 行（4 只代码、3 个日期、每代码/日期 48 根，2026-10-19 至 21）。这是小样本接口/字段/文件完整性证据。
- **不可证**：数据服务的保存、训练、模型缓存和衍生结果分享权限；服务端数据版本；每条记录历史 first_available_at；官方交易日历下的完整水位；公司行动调整版本；决策时全股票池及逐日状态；实际 mature 标签。它们都不能由客户端版本、请求成功、event date、文件 hash 或日期已过去替代。
- **确认性裁决**：当前 BaoStock 样本仅允许按 manifest 中的限制做 lab 字段/文件审计；许可未确认前不得扩展下载、训练或生产使用。样本仅 4 只当前仍在样本中的证券，5 分钟覆盖只有最近 3 日且没有决策/标签账本，因此多日/5 分钟确认性评估样本为 0。此处的 0 是可审计、成熟、未查看的候选/基线标签配对数，不是模型准确率 0%。

## 2. 证据来源与时间差

1. [10 轮计划 R2/10](optimization_10_round_execution_plan_2026-10-22.md#L70) 指定目标为 BaoStock 样本资格、非新闻数据来源可追溯性和精确供应方清单；明确禁止未确认条款前扩大下载、训练或分享。R2 对本角色的要求见同文件 L75-L78。
2. [BaoStock 样本 manifest](../../lab_tmp/data/baostock_probe_20261022/manifest.json) 第 3-20 行记录生成/客户端/文档版本/授权限制；第 252 行起记录字段检查；第 314、345 行记录日线与 5m 行数；第 360 行的 T+3 日期是附条件声明；第 456-478 行列出五个 CSV 的大小和哈希。
3. [Manifest 字段规范](data_intake_manifest_spec_2026-10-22.md#L6) 将“可用”限定为字段存在，不自动代表 PIT、许可或准确性；L86 起规定逐用途 rights；L131-L165 定义文件大小、哈希、调整口径和覆盖水位；L219 起定义 first_available_at；L531 起说明无 first_available_at 会阻断 PIT。
4. [现状矩阵](current_data_readiness_matrix_2026-10-22.md#L21) 是早于样本 manifest 的快照：文件时间为 10:09，BaoStock manifest 记录 12:00（Asia/Shanghai）、CSV 时间为 12:01。因此矩阵中“当时 lab 无 OHLCV 文件”与本报告发现稍后新增的隔离小样本不矛盾；新样本只改变“存在一份限用途的探测包”这一项，不改变历史 PIT、全池覆盖或预测 NO-GO。矩阵中的旧 R2/R4 行数仍只是已记录的历史审计摘要，不是本轮重新读库所得。

本任务只读取上述 lab 文件。没有打开 current_data 矩阵引用的生产路径 Markdown，也没有访问生产数据。

## 3. 样本文件与行数/哈希核验

下面行数为 CSV 表头以外的数据行。五份文件的本地字节数与 SHA-256 均与 manifest 相同；这是本次只读盘点结果。manifest 本身为 13,021 字节，本次计算 hash 为 SHA-256 583e24d442ed5a548313ca507adb27c4eb019bfce39582a19ee08b84eca96cf7；manifest 没有记录自身 hash。CSV 没有逐行 row_sha256。

| Lab 文件 | 数据行 | 文件大小 | SHA-256（与 manifest 相同） | 已有列/可见范围 | 能证明与不能证明 |
|---|---:|---:|---|---|---|
| [sample_daily_unadjusted.csv](../../lab_tmp/data/baostock_probe_20261022/sample_daily_unadjusted.csv) | 5,612 | 745,489 bytes | 10440b2561739df07bebe4540f377ae841b61863123f0f826114826aef0267a9 | date、code、OHLC、preclose、volume、amount、adjustflag、turn、tradestatus、pctChg、isST、sample_board。4 只沪深主板证券各 1,403 行；每只 2021-01-04 至 2026-10-21。 | 可证样本字段非空检查和当前文件字节完整；不能代表全市场/历史在市证券，不能证明时点可得、行级修订或官方完整水位。 |
| [sample_5m_unadjusted.csv](../../lab_tmp/data/baostock_probe_20261022/sample_5m_unadjusted.csv) | 576 | 55,384 bytes | 6ba96369e2ccf8bb2dfe04ffe165c55d83200f87d23b73e80ed54ef40cd29372 | date、time、code、OHLC、volume、amount、adjustflag；4 只证券 × 2026-10-19/20/21 × 每日 48 行。 | 可证三日/四证券小样本有行，不足以证明每日期望 bar、午休/停牌/漏取处理、bar 时间代表起点还是终点或历史首发时刻。 |
| [sample_stock_basic.csv](../../lab_tmp/data/baostock_probe_20261022/sample_stock_basic.csv) | 4 | 204 bytes | 3a9db04c19bf4d4f110fcfff62a045f340dcb446c9bff11c06761990aa135003 | code、code_name、ipoDate、outDate、type、status；4 个样本证券当前 status=1、outDate 为空。 | 可证这 4 行元数据存在；不能证明全历史证券主表、当前筛选前被退市者是否齐全、状态何时首次可见。 |
| [sample_historical_universe_status.csv](../../lab_tmp/data/baostock_probe_20261022/sample_historical_universe_status.csv) | 8 | 331 bytes | d90b22b6228e9ffa54bd95d29e7d17a92676ae2640433f631c420cb44f7082cf | code、tradeStatus、code_name、as_of_day；仅 4 证券 × 2021-12-31 和 2026-10-21 两个截面。 | 可证两个抽样日的返回状态，不构成逐日有效区间、ST/风险警示/停复牌/上市退市的历史状态时间线。 |
| [delisted_metadata_sample.csv](../../lab_tmp/data/baostock_probe_20261022/delisted_metadata_sample.csv) | 5 | 285 bytes | f715b6ae276eeb83ba9e601cc54b94a5608de12154f4244c61d84d93fc4546cf | code、code_name、ipoDate、outDate、type、status；5 条退市/历史证券元数据。 | 可证接口导出了少数退市元数据；没有这些证券的行情、完整退市名单、状态首次可得时间和公司行动/退市回收价格。 |

Manifest 另记每日每代码 1,403 行、日线缺失/空白单元格计数为 0、日线重复键为 0；5m 每代码/日期 48 行、选定字段缺失/空白单元格计数为 0、5m 重复键为 0。该自检范围仅限已返回的小样本文件，不能推出 provider 未漏掉应有证券/交易日/bar。23 次顺序 API 调用均返回 success，证明调用成功，不等于历史服务对所有请求覆盖完整。

## 4. Manifest 规范字段逐项映射

状态含义：**有证据**=仅该样本内直接存在；**部分**=有近似/有限抽样字段但缺少合同关键语义；**缺失/无法证明**=样本不能满足 PIT/确认性所需证明。

| Manifest/行级合同字段 | BaoStock 样本现状 | 裁定及验收限制 |
|---|---|---|
| manifest_version、package_id、generated_at、timezone | manifest 有生成时间和 Asia/Shanghai；没有 intake schema manifest_version/package_id 结构。 | 部分。探测清单不是已通过数据准入的包级 manifest；须生成符合既有合同的接收清单。 |
| provider_id/product_id、provider_version、schema_version、terms_version | provider 写 BaoStock public historical market-data API；客户端包 0.9.4、模块 00.9.40；API 文档记录 mutable master、未锁 Git commit；无服务端数据产品版本/terms_version。 | 部分。客户端版本不等同服务端历史数据版本或字段定义版本。必须固定产品、服务端/接口版本、schema 与条款修订。 |
| rights：local_storage、offline_research、model_training、derived_output_display、public_service、redistribution、evidence_ref | manifest 明确公共 API 文档未找到数据服务条款；留样限 lab，未确认缓存、训练和衍生分享权。客户端 BSD license 只覆盖 client library。 | 不可证/未确认。不得由 BSD 推断数据授权。当前不能进入训练、生产、模型晋级或对外分享。 |
| file relative path、format、byte_size、row_count、sha256 | 五个 CSV 的路径、格式、字节数、sha256 有记录；文件对象未含 row_count（行数来自 manifest.coverage 和本轮本地计数）；manifest 自身 hash 不在自身记录。 | 文件级可证。接收系统仍须把每个 file 的 row_count 写入冻结 intake manifest，并校验 manifest 自身 hash/签名或独立 checksum。 |
| row_sha256、source_row_id、revision_id、received_at | CSV 无逐行 hash、原始 API 行 ID、修订 ID 或接收时间。 | 缺失。文件 SHA 能发现整个导出文件变化，不能识别逐行版本/修订，也无法重建当时所见内容。 |
| provider_event_at 与 first_available_at | date/time 或 date 是行情时间；没有 provider_event_at、first_available_at。manifest.created_at/retrieved_at 只描述本次导出时间。 | 不可证明 PIT。现时下载历史数据的时间不能冒充数据当年首次可得时间；bar event time 也不是 provider 首发/用户收取时间。 |
| received_at、revision_policy、history_as_known_available | 未见逐行本地接收时间、供应商修订策略、as-known 历史版本能力。 | 不可证明。若 vendor 无版本快照/历史可见时间，应标 PIT unverified，而非填本次 retrieved_at。 |
| expected_count、observed_count、missing_count、missing_reasons、complete_through_at、calendar_version | 有每日总行数、4代码各自数量、5m 每代码/日期行数与重复/空值自检；没有版本化交易日历、全池 expected count、系统性缺失原因或完整水位。mature_t3_signals_until 还附条件“if exchange calendar confirms”。 | 部分。可以描述返回结果数量，不能证明采集完整。条件性 T+3 日期不能生成 label_state=mature；须有交易日历和源水位证实目标末端。 |
| adjustment_basis、adjustment_factor_version、corporate action source/hash | 文件名/scope 声明 unadjusted，adjustflag=3；无独立调整因子版本、股息/拆并股/配股等公司行动事件及其可得时间。 | 复权类型有限可证为未复权，调整版本/公司行动不可证。价格标签须明示 gross price-return 定义；正式经济收益须有当时可用公司行动与费用版本。 |
| historical universe：membership、生效区间、first_available_at、完整状态 | stock_basic 4 当前在市代码；historical status 8 行仅两个抽样日；delisted_metadata_sample 有 5 条退市元数据。 | 有少量历史状态/退市字段，但不能证明历史证券主表完整，也不能证明每个决策日全池或状态当时已知。当前样本四个日线代码均是仍存续名称，存在幸存者选择风险。 |
| forecast/decision snapshot、decision_id、候选全池/资格失败分母 | BaoStock 行情样本没有模型/决策快照，也没有 run_id、decision_id、eligibility 或失败原因。 | 缺失。不能把四个行情代码直接 join 到旧预测/多日推荐，也不能得到历史预测率或推荐通过率。 |
| outcome label：horizon、target_at、maturity_at、state、missing_reason、price source/hash | 没有 5m/1d 多日 outcome 标签表；只有行情文件和 manifest 中一条条件性 maturity horizon 声明。 | 不可证明成熟标签。以可审计、成熟、未查看候选/基线配对数计，确认性 N=0。空值/未生成标签不能解释为 0 收益、无信号或成熟缺失。 |
| execution/基线/成本 | 无决策时同样本基线、交易费用/税/滑点、涨跌停队列成交或真实 fills。 | 不支持可交易净效用主张。即便后续形成收益标签，也须冻结同样本基线及成本模型。 |

## 5. 对 R2/R4 既有数据缺口的修订解释

- R2/R4 manifest 规范和现状矩阵仍准确表达确认性要求及生产历史数据未复制进 lab 的边界。现状矩阵中“lab 无 OHLCV 文件”的时间快照早于 BaoStock probe；新增 probe 是 lab_tmp 中独立的五份小样本，不是从生产库导入的完整 OHLCV 包。
- BaoStock probe 改变了“隔离目录中存在可读 1d/5m 样例”这一事实；没有改变“无经确认许可、无完整点时股票池/状态、无官方日历水位、无公司行动版本、无成熟预测标签/决策关联”这些阻塞。
- R2/R4 既有生产数据库计数均只以 lab Markdown 已有审计为证，不在本轮重复读取或核实。该小样本不反驳旧盘点；它不是全量生产库、也不是历史在市证券覆盖。
- 因样本仅包括四只当前在市代码，不能把 5,612 日线行/576 根 5m 行称作全市场覆盖或无幸存者历史样本。5 个退市 metadata 行也不是退市证券价格/回报历史。

## 6. 确认性研究最小数据包与授权文本

以下是进入确认性验证的最小交付要求。需由数据提供方或授权人书面确认具体用途；缺一项时该维度拒收或保持 non_evaluable。

### 6.1 许可文本必须逐项说明

许可/合同至少载明：法律主体、提供的数据产品与接口/版本、账号/地域/用途范围、数据字段和历史覆盖、客户类型、允许本地保存/缓存/备份的方式与期限、离线回测和非商业/商业研究范围、模型训练与参数留存权、派生指标/模型/报告的内部使用或对外展示权、可否将派生结果分享给第三方、是否允许再分发原始数据、到期后删除/审计义务、上游数据权利限制和条款版本/生效日期。

许可判断按实际目标分别记状态，不做概括性“有 API/免费/客户端开源=可用”推断：
- 若要求长期落盘而 local storage/caching 未明确允许：拒收该确认性包。
- 若要训练/校准生产模型而 model training 未明确允许：拒绝训练和模型晋级；最多保留在许可范围内的字段审计。
- 若要公开展示派生预测/收益但 derived output/public display 未明确允许：禁止发布该结果，必要时拒绝这一交付用途。
- 若只禁止 redistribution，而协议允许本地研究/训练且本轮不外发原始数据：不自动否决内部研究，但必须锁住分享/再分发路径。
- 条款缺失、版本不可识别、法律主体或产品覆盖不匹配、授权来源只是客户端 BSD 许可证或非正式口头说明：记录 rights=unconfirmed，确认性准入 NO-GO。
- 若书面条款明确禁止计划用途：rights=prohibited，拒收该用途，不通过更名“缓存/派生结果”规避。

### 6.2 最小文件与字段

| 数据包组成 | 最小内容 | 接收拒收条件 |
|---|---|---|
| 冻结 intake manifest | package_id、manifest/schema/协议版本、生成时间、证券范围和日期、provider/product/version、terms 证据、每文件 row_count/bytes/hash、逐期限 maturity 计数、是否已查看/预注册 hash。 | 包自述范围与实际文件不符；hash/行数不一致；rights 关键用途为未确认/禁止。 |
| 5m 与日线 bars | exchange、code、交易日、bar_start/end 和交易时区、OHLCV/amount、provider/event/version、first_available_at、received_at、revision、row_sha256、调整口径/因子版本。时间窗须覆盖冻结预测时点及完整结果期限。 | first_available 缺失而目标要求 PIT；只有 3 日/4 证券抽样；没有解释bar缺口/停牌/休市；复权口径不明。 |
| 交易日历与覆盖清单 | 版本化交易日/时段/午休/临时休市；逐交易所、代码、交易日/时段 expected、observed、missing reason、complete_through_at。 | 只凭返回行数判完整；无 calendar version/watermark；缺口原因 unknown。 |
| PIT 证券池和状态 | 含在样本区间出现过的在市和退市证券；有效起止、listing/delisting、ST/风险警示/停复牌、证券类别与池资格、effective_at/first_available_at、provider/version/hash/revision。 | 只给当前股票列表；只提供少数抽样日；退市元数据没有对应范围/历史状态；状态首发时间缺失。 |
| 公司行动和限制规则 | 股息、拆并股、配股等事件、公告/生效/首次可得时间、因子/版本/hash；逐证券每日涨跌停规则及状态来源/版本。 | 前复权因子可能使用未来修订但无版本；缺事件/首次可得时间；无法解释标签价格跳变或执行约束。 |
| 预测决策和标签台账 | run_id/decision_id/code/forecast_at/cutoff、冻结模型/特征/目标 hash、全池通过/拒绝/未知行与原因、horizon/target_at/maturity_at/label_state/missing_reason/target source hash/watermark。 | 标签只留当前 label 值或统一 labeled_at；无决策ID；只保留通过推荐；缺成熟水位/未匹配数量。 |
| 预注册和对照定义 | 唯一假设、基线、未见时间窗、模型/特征版本、样本池、概率/方向/收益指标和成本口径、执行规则、拒收及失败退出条件。 | 已看过测试期仍称盲测；按结果后选阈值/股票池；基线与候选不是同一决策样本。 |

上述最小包针对预测/研判验证，不要求无关的 L2、盘口或逐笔数据；若没有真实授权逐笔，不登记 L2/订单流声明。包只要能支持普通行情探索但缺 PIT/授权/成熟标签，就只能申请受限 exploratory 使用，不能提升为确认性包。

## 7. 机械拒收/降级原因码

建议 intake 逐项输出状态和稳定原因码：

- REJECT_RIGHTS_UNCONFIRMED：数据服务许可/指定用途未获书面确认。
- REJECT_RIGHTS_PROHIBITED：条款明确不允许计划中的存储、回测、训练或展示用途。
- REJECT_SCOPE_MISMATCH：授权主体、产品、区域、用户或数据字段不覆盖样本。
- REJECT_FILE_HASH_MISMATCH / REJECT_ROW_COUNT_MISMATCH：传输文件完整性或行数不符。
- NON_EVALUABLE_PROVIDER_VERSION：只有客户端版本，服务端产品/API/schema 版本未锁定。
- NON_EVALUABLE_FIRST_AVAILABLE：first_available_at 缺失；retrieved_at/event time 不可替代。
- NON_EVALUABLE_COVERAGE_WATERMARK：无版本化日历、expected roster/bar counts 或完整水位。
- NON_EVALUABLE_ADJUSTMENT / NON_EVALUABLE_CORPORATE_ACTIONS：adjustment basis/factor version 或行动时间线不足。
- NON_EVALUABLE_PIT_UNIVERSE / NON_EVALUABLE_DELISTED_HISTORY：无完整含退市证券池或历史有效状态。
- NON_EVALUABLE_LABEL_MATURITY：target/maturity/source watermark/status 缺失或条件性估计未由日历与行情水位证实。
- REJECT_SURVIVOR_ONLY_SAMPLE：样本范围只能证明当下仍存续的少数证券。
- REJECT_PREVIOUSLY_VIEWED_CONFIRMATORY：目标期或标签已被查看；可降级 exploratory，不得作为确认性测试。
- REJECT_UNPAIRED_BASELINE：候选与基线缺同一 decision_id/horizon/label/cost version。

一个样本可以同时有多个阻塞原因；权限拒绝与技术不可评估须分开统计，不能只留一个泛化 missing 标记。

## 8. 当前准入决定

| 用途 | 结果 | 原因 |
|---|---|---|
| 对现有 lab CSV 做字段/文件 hash 与行数盘点 | 有限允许 | 只证明已存在文件的内容完整及字段形状；按 manifest 限制，不训练、不外发。 |
| 用四代码日线和三日 5m 样本做探索性接口演示 | 不建议作为本轮执行 | R2明令未确认条款前不扩大用途；且当前目录快照不是全池/点时数据。 |
| 多日历史收益/正式推荐验收 | NO-GO | 无点时全池、无同决策候选分母、无成熟标签及公司行动/成本/水位。 |
| 5m预测准确率或概率校准验收 | NO-GO | 三日行情样本无模型决策/标签联结；无逐期限 mature outcome；确认性未查看测试数据包为零。 |
| 生产使用、模型训练或外部衍生分享 | NO-GO | 数据服务用途许可未确认；manifest 明确禁止在确认前生产/训练/再分发。 |

R2小样本只证明接口读取和文件级导出质量；它没有预测效能结果。本报告未运行模型/回测，也没有改变任何阈值或协议。


