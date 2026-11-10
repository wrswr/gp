# R9/R10 隔离数据覆盖、权利与责任审计

日期：2026-10-22（Asia/Shanghai）
范围：只读检查 E:\lumo-trade-lab-20261022 的隔离副本、现有字段覆盖报告和本地样本 manifest。未访问生产 SQLite/WAL，未请求网络/API 或下载行情，未运行模型、回测、评分或测试；未修改生产代码、协议或旧结果。

## 裁定

**预测效果数据门：BLOCKED / NOT EVALUABLE。** 隔离包里的预测与标签快照可做文件完整性和格式审阅，但标签成熟状态全部 unknown；无与快照逐行配对的合格行情、完整点时证券池或来源许可证据。BaoStock 小样本探针证明有限代码、有限日期下接口可返回指定字段，不等于数据获准留存/训练，也不构成历史 PIT 或准确率证据。

**工程准备：PARTIAL。** R7 的 manifest/PIT 字段合同已成文，R8 合成准入状态机 39/39 场景通过；这证明隔离工程门控符合冻结合成用例。实际供应商授权、时间语义、完整水位和生产/真实数据的符合性仍未知。

## 覆盖矩阵

状态解释：READY 仅表示该项限定工程检查有足够本地证据；PARTIAL 表示存在局部文件但不能满足 PIT/成熟/授权合同；BLOCKED 表示文件缺失或关键权利/时钟/关联证据未知。没有任何数据行被判为可直接用于确认性模型评分。

| 数据/字段组 | 状态 | 实际文件、字段、范围与 SHA-256 | PIT 可得与成熟分母 | 阻塞/可用边界 |
|---|---|---|---|---|
| 预测快照 | PARTIAL | lab_tmp/data/intraday_readonly_snapshot_20261022/intraday_forecast_snapshot.jsonl；476 行，2026-10-19 216 行、2026-10-20 260 行；含 model_version。文件 SHA-256 `51EE5640A92C0876577A2B5C2806E0573FE14F68D00928BEEFD0F6BC5E0E5A08`。导出清单 `EXPORT_MANIFEST.json` SHA-256 `25DD64AB0432B1B5191F70ED19ED46D3B68E4B025881CF55C22284E83CB33469`。 | 无逐行 provider/version、source/run id、first_available_at、received_at、row/input/target/model hash 或 decision_id。所有行均为已查看的 exploratory 历史记录；maturity 字段 unknown。预测与行情不能逐行复建。 | 可检查 JSONL 格式及固定文件 hash；不能作盲测、重新评估或同日新预测。`evaluation_json/evaluated_at` 的存在不是标签成熟证明。 |
| 5m 预测样本/逐期限标签 | PARTIAL | lab_tmp/data/intraday_readonly_snapshot_20261022/intraday_prediction_sample.jsonl；282 行，仅 2026-10-20。文件 SHA-256 `6CDD6440F1DA11BC409AB9128370754B359A2CB58CE015A0DD096D7B4B062B96`。现有 labels_json 非空键计数：5/15/30/60 分钟分别 260/220/160/40。 | 282/282 行 label_maturity 为 `unknown_not_persisted`；可核验成熟标签分母 **0**。缺逐期限 target_at、maturity_at、label_status、missing_reason、目标来源行 hash 和完整性水位；单一 labeled_at 不能替代这些字段。 | 非空标签键只可叫“已存储标签键”，不能称成熟、完整或评分分母；空值也不能解释成 mature_missing。 |
| 5m OHLCV | PARTIAL（探针）；BLOCKED（预测评估） | lab_tmp/data/baostock_probe_20261022/sample_5m_unadjusted.csv；576 行，4 只代码 × 2026-10-19/20/21 三日 × 48 行；列 `date,time,code,open,high,low,close,volume,amount,adjustflag`；非复权。SHA-256 `6BA96369E2CCF8BB2DFE04FFE165C55D83200F87D23B73E80ED54EF40CD29372`。 | CSV/manifest 无逐行 `first_available_at`、本地 `received_at`、revision/supersedes、row hash 或来源完整水位；time 是区间开始还是结束仍 unknown。48 行/日不证明缺槽可解释或当时可见。 | 小样本与 476 条预测没有共同 source/row/hash/decision key；不得拿探针回填旧预测标签。既有 R4 时钟报告只认为末位时间与 end-label 假设相容，不能据此平移或构造 PIT 特征。 |
| 1d OHLCV | PARTIAL（探针）；BLOCKED（全市场/模型评估） | lab_tmp/data/baostock_probe_20261022/sample_daily_unadjusted.csv；5,612 行，4 只代码、每只 1,403 行，2021-01-04 至 2026-10-21；含 OHLCV、preclose、adjustflag、tradestatus、isST 等；非复权。SHA-256 `10440B2561739DF07BEBE4540F377AE841B61863123F0F826114826AEF0267A9`。 | 无逐行 provider/version/first_available/received/revision/hash；无公司行动/复权因子时间链。现有当前证券列表加四只幸存股票，不能恢复每个历史日的点时全市场股票池。 | 只适合有限字段/接口探索；不是完整的 A 股、主板、退市包含或无幸存者偏差样本。LAB 的生产日线行数盘点未导入，本审计未读取生产库。 |
| 点时证券池与证券状态 | BLOCKED | `sample_historical_universe_status.csv` 8 行：4 个样本代码在 2021-12-31 与 2026-10-21 两个日期；SHA-256 `D90B22B6228E9FFA54BD95D29E7D17A92676AE2640433F631C420CB44F7082CF`。`sample_stock_basic.csv` 4 行当前标的，SHA-256 `3A9DB04C19BF4D4F110FCFFF62A045F340DCB446C9BFF11C06761990AA135003`。`delisted_metadata_sample.csv` 5 个退市元数据例子，SHA-256 `F715B6AE276EEB83BA9E601CC54B94A5608DE12154F4244C61D84D93FC4546CF`。 | 两个 as_of 日、四只样本不能证明逐日完整 PIT universe；缺所有证券的历史有效区间、公布/首次可得时间、历史板块/ST/停复牌及交易资格。退市样本只有元数据，没有退市前后行情或逐日成员状态。 | 不能做全市场历史筛选/入选与未入选分母，也不能排除幸存者偏差。 |
| 日历、指数及规则 | BLOCKED | 当前 lab 没有独立交易日历、指数日线、逐证券逐日涨跌停规则或公司行动/复权因子数据包（各 0 行）。 | 无版本化交易日/午休/半日市/规则生效时点，不能判定 horizon 目标日、预期 bar 数或限制状态。 | 禁止由系统日期、固定槽位或当前规则反推历史可交易/标签成熟状态。 |
| 来源权利与 manifest | BLOCKED | BaoStock 小样本 `manifest.json` SHA-256 `583E24D442ED5A548313CA507ADB27C4EB019BFCE39582A19EE08B84ECA96CF7`；声明 public historical API、客户端包 BSD；服务条款未定位。R7 rights manifest 对 BaoStock、Sina、efinance、Eastmoney、Tushare、同花顺/雪球抓取及混源缓存的用途权利均为 unknown。 | manifest 仅包级 query/create/retrieval 信息；未给逐行首次可得和接收时间。无已识别 licensee、权利审批人或数据权利书面证据。 | 客户端代码许可证不授予行情数据的缓存、留存、训练、衍生展示或再分发许可。当前本地限制是隔离审计，不是供应商已拒绝授权的事实。 |
| 正式多日决策/标签与执行样本 | BLOCKED | 本隔离数据包无正式多日决策快照、1/3/5 日成熟标签、报价/逐笔/订单/fill 文件；均 0 行。 | 无可用 eligible 资格分母、共同 observation_key 或真实成交/成本/滑点记录。 | 无法审查多日方向/收益、交易成本、T+1 或盘口/队列结论。 |

## 关键文件与证据

- `docs/acceptance/current_data_readiness_matrix_2026-10-22.md`：隔离导出包基线、两份 JSONL 行数/哈希、标签键数与缺项。其“production 运行库 1,081,038 行”等仅是旧报告引用；本轮未读取或重算。
- `docs/acceptance/baostock_sample_source_audit_2026-10-22.md`：4 只样本的 CSV schema、字段空值/重复检查、日期范围和数据服务授权边界。
- `docs/acceptance/baostock_5m_actual_clock_mapping_r4_2026-10-22.md`：确认 `time` 字符串、48 个样本槽等文件事实；`time` 区间边界、first_available/received/revision/watermark 未证明。
- `docs/acceptance/r7_intraday_pit_capture_contract_2026-10-22.md` 与 `r7_intraday_source_rights_and_manifest_2026-10-22.md`：定义字段/状态/用途权利合同。字段规范通过不是数据、授权或供应商语义事实。
- `docs/acceptance/r8_pit_validator_test_report_2026-10-22.md`：合成工程合同 39/39 匹配，仅证明状态机按冻结案例拒绝未来/未知输入，不证明真实数据合格或预测有效。
- `docs/research/daily_ohlcv_source_and_three_day_exploration_audit_2026-10-22.md`：既有生产库日线的来源/复权/证券池/日历风险盘点；本轮只读 Markdown，不打开库。

## 补齐缺口的责任角色与字段要求

| 建议责任角色 | 当前人名/任命 | 必须交付的证据 | 重审条件 |
|---|---|---|---|
| 项目权利审批人 / 实际 licensee | 未识别、未任命 | 对精确供应商/产品/API/账户和主体取得有效书面条款，逐用途确认访问、缓存/备份、保留/删除、离线研究、训练、衍生结果内部使用、展示/转发及原始再分发；含有效日期、地域、账号及环境。 | 在任何新增数据请求、长期存储、训练或结果对外展示前；每次条款/产品/用途变更后。 |
| 来源适配器负责人 | 实际人名未确认；不将建议指派视为任命 | 供应商产品和 schema 版本；5m bar 时区、start/end/闭开边界、首次发布/available_at、延迟、修订/撤回和 completeness watermark 的正式文档/可审计答复；文档版本/hash。 | 获取每个来源和精确产品后；服务端/API/版本改变时。 |
| 采集及数据台账负责人 | 未确认 | 授权后才进行前瞻采集；保存 request parameters、原始 response/file hash、provider/version、事件时刻、真实 first_available_at/received_at、revision chain、row hash、采集失败/重试及拒绝原因。禁止回填历史 received_at。 | 首个合规 capture package 出现时；数据源、字段、缓存或采集器改变时。 |
| PIT 证券池/交易日历负责人 | 未确认 | 全市场含退市证券的历史 security master；逐日板块/上市退市、ST、停复牌和可交易状态；交易日历/时段及涨跌停规则版本；effective_at 与 published/first_available_at；来源及 hash。 | 在任何全市场选股/广度/可交易性判断前；规则或名册版本改变时。 |
| 研究与标签负责人 | 未确认；报告建议由分支2承担，但未见正式任命 | 每个 horizon 的 target definition/version、forecast/cutoff、exact target_at、label maturity_at/status/missing_reason、目标 bar/source/hash 与 completeness watermark；冻结 observation_key 与标签口径；显式 eligible/rejected/not_evaluable 和 model_abstain 分轴。 | 新数据包冻结后、首次评分之前；目标、来源、成熟规则或基线变更时。 |
| 独立准入复核人 | 未确认/未任命 | 独立检查 rights + manifest + 哈希 + PIT 时钟 + 样本分母，并书面放行每一种用途。 | 每个新供应商/产品/账户/用途/版本数据包进入任何实验前。 |

所有责任角色都仍是待任命状态；报告中给出的角色建议不是授权批准，也不能将 unknown 填为允许。

## 合法前瞻补齐顺序

1. 先由项目方指定实际 licensee 与书面审批人；明确产品、API、账号、个人/机构主体及用途。只有逐用途条款确认允许本地保存、研究和对应派生用途后，才讨论接入。不得将客户端库许可或公共端点可访问性当作行情权利。
2. 由来源负责人取得精确产品版本的时间戳、bar 起止、首次可得、修订和完整水位定义。未得到证明的字段继续 unknown；不得依据样例时间标签推定区间终点。
3. 权利获批后，以未来交易日为起点运行合规隔离采集，采集之前冻结证券池、交易日历、字段和 cutoff。对每行记录实际 received_at 与 first_available_at、revision/row hash，保留未入选证券、缺槽和失败原因；不从现有快照伪造历史 PIT。
4. 单独获得点时历史证券名册、状态、日历和限价规则；退市 metadata 不等于退市收益历史。若只能拿到四股票探针，则范围继续限为探针的工程/字段核对。
5. 对每个预测期限独立维护标签账本和来源完整性水位。目标区间、目标数据完整、成熟判据和目标来源权限均通过后，才可在同一 observation_key 上与冻结基线配对。
6. 先让独立数据准入复核人审阅并 hash 冻结输入、manifest、预注册与基线，再单独决定是否允许新日期效果研究。当前快照日期已查看且 maturity 未知，不作为盲测；本报告不发起供应商请求、不下载数据。

## 工程可行性与预测效果分开

- **工程可行：**R7 的契约字段和 R8 的 39/39 合成场景可作为隔离准入状态机验收；BaoStock 探针证明特定四只证券/日期可返回 CSV 字段。它不证明来源合法、数据无修订、时间点正确或全市场覆盖。
- **预测效果：**目前确认性共同成熟分母为 0。现有 282 条预测样本的 horizon 键计数不是 maturity 分母；行情探针与快照没有经证实的逐行链接。不得报告方向命中、Brier/LogLoss、收益或新模型胜负。
- **文件完整性：**本轮重算的 BaoStock probe 五个 CSV 与其 manifest 内声明 SHA-256 一致；文件哈希只能固定当前包字节，不恢复历史供应商版本或 PIT 可得时点。
- **运行状态：**本轮 process query 未发现隔离 lab 的 collector/scorer/model worker；只匹配到本次 PowerShell 审计进程。未中断任何进程。

## 最终结论

当前应维持真实行情使用、模型训练/评估与对外派生使用的对应门禁为 **BLOCKED / NOT EVALUABLE**，而不是因为 R8 工程通过或 API probe 成功就放行。重审至少要求：负责人被正式任命；每项用途有书面许可；5m/1d 数据及证券池有版本和字段 hash；逐行 PIT 时间和来源证据；独立成熟标签账本；准入复核书面通过。以上达成只解除数据资格门，不预示任何预测效果。

本审计仅新增本报告；未更改输入数据、生产数据、代码、模型、冻结协议或既有测试结果。
