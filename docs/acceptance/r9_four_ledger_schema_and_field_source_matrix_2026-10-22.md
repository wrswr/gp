# R9 四类预测评估账本：Schema 与字段来源矩阵

日期：2026-10-22（Asia/Shanghai）  
范围：仅 E:\lumo-trade-lab-20261022 隔离实验室  
状态：合同/schema 设计与接口测试规格；不是运行实现、数据准入批准或预测效果验收。本轮没有访问生产目录/数据库、联网下载行情、接入供应商、运行回测或修改应用代码。

## 1. 强制约束

四类数据分账本追加写入：A 预测、B 实际输入快照、C 点时证券池、D 成熟标签。预测和标签物理隔离（不同表/文件、writer 和 reader），预测器无标签存储权限。模型间配对用共同 observation_key；每个模型可有独立 prediction_id。标签按 prediction_id、observation_key、target_definition、target_at 和 label_version 关联。

必须验证：
- forecast_created_at < decision_cutoff_at（严格小于；等于也拒绝）。
- feature_cutoff_at <= decision_cutoff_at。
- 每条必要输入 first_available_at <= feature_cutoff_at 且 received_at <= feature_cutoff_at。
- 时间戳必须含时区。原始精度无法证明先后时 not_evaluable。
- retrieved_at 是后来读取/回补时间，不能代替 first_available_at 或 received_at。
- 所有机会（通过、排除、拒绝、弃权、不可评估）保留记录和原因；未知不得默认可用、合格、成熟或 50 分。
- 权利、来源版本、PIT 时间、水位或 hash 关键项 unknown 时 fail-closed，不进确认性分母。

## 2. 通用记录和哈希

所有记录至少含 schema_name/version、record_id、created_at、writer_version、record_status、reason_codes。append-only；修订新增记录并引用 supersedes_record_id，不覆写旧版本。

文件 hash 对接收原始字节计算 SHA-256；raw row hash 对原始行字节计算；规范对象 hash 使用冻结版本 canonical JSON（UTF-8、键排序、固定数值表示、无额外空白）。manifest 保存算法版本、文件大小、行数、相对路径和 hash。hash 只证明字节一致，不证明来源真实性、时点可得性、授权或完整性。

缺值写 null/unknown 加状态和 reason_code，不造供应商 row ID、时间、授权或水位。source_evidence_id 必须指向独立来源/权利 manifest；读取、留存、研究、训练、展示等用途分别授权，unknown/denied 均 fail-closed。

## 3. A 预测账本：forecast_ledger.v1

粒度：一个模型 × 一个证券 × 一个决策时点 × 一个期限一行。弃权、失败也保留。

| 字段 | 来源/产生时点 | PIT、hash 和失败处理 |
|---|---|---|
| prediction_id（主键）、run_id、writer_version | 推理 writer 在实际生成时创建 | 不可事后补造；重复 ID rejected |
| observation_key（交易所、代码、交易日、anchor_at、target_definition、target_at、label_version）、observation_key_hash | 冻结协议和点时证券/日历键，推理前构建 | 不包含未来结果；关键字段缺失 not_evaluable |
| exchange、code、trade_date、board | 版本化证券主表和交易日历 | 现时证券身份不得回填历史；资格未知 not_evaluable |
| decision_at、decision_cutoff_at、feature_cutoff_at、forecast_created_at | 冻结策略配置和可信调度/推理时钟 | 所有时间 RFC3339 含 offset；created_at 必须严格早于 cutoff；相等/晚于 rejected_future |
| horizon、target_at、target_definition、label_definition_version | 预登记评估协议与日历 | 生成时冻结，不能按未来首个可见行情移动目标；不明 not_evaluable |
| prob_up/neutral/down、direction、prediction_status、reason_codes | 实际模型输出及状态机 | 原始值落盘；弃权可无概率但须有原因；非法概率 rejected |
| model_id/version/hash、feature_schema_version、feature_set_hash | 实际模型工件、特征流水线 manifest | hash 指向实际版本；缺失不得进入确认性分母 |
| input_snapshot_id/hash、universe_snapshot_id/hash | 账本 B 和账本 C 的实际引用 | 必须与推理实际读取内容一致；引用缺失或 hash 不符 not_evaluable/rejected |
| code_commit、runtime_config_hash、record_hash、supersedes_record_id | 推理运行 manifest 和 writer | 缺少关键审计元数据不得确认性评分；更正追加 |

## 4. B 输入快照账本：input_snapshot_ledger.v1

粒度：一个 prediction 的每个实际输入来源记录/版本一行；原始值与规范值分开。

| 字段 | 来源/产生时点 | PIT、hash 和失败处理 |
|---|---|---|
| input_record_id、input_snapshot_id、prediction_id | 快照 writer / 预测运行 | 必须引用唯一预测；孤儿或冲突行拒绝 |
| feature_name、feature_value_raw/normalized、unit、transform_version | 实际推理特征流水线 | 只记模型真实读取的字段；缺值显式记录，不插值伪装 |
| exchange/code/trade_date、event_at、effective_from/to | 来源原始行和业务有效期 | 有效期须覆盖 feature cutoff；未知 not_evaluable |
| provider_id/product_id/dataset、api_version/schema_version/server_data_version、source_row_id、revision_id/supersedes_revision_id | 原始响应、产品说明、来源修订链 | 须为实际来源精确版本；没有源 row ID 写 unknown，不造值 |
| source_timestamp_raw、provider_timestamp_basis、provider_event_at | 原始行和适用产品版本时间语义证据 | 时间语义不能靠行数推测；unknown not_evaluable |
| first_available_at、received_at、retrieved_at | 前两者分别来自来源逐记录版本首次可得证据和系统实际收件日志；retrieved_at 是本次读取 | 前两者都须 <= feature cutoff；retrieved_at 不参与准入；缺失 not_evaluable，晚到 rejected_future |
| source_evidence_id、raw_payload_ref/hash、row_hash、normalized_row_hash、canonicalization_version | 来源/权利 manifest、接收器和规范化器 | hash 缺失/不匹配 rejected；用途 unknown/denied 拒绝 |
| watermark_id/status、gap_ref | 来源或本地完整性水位台账 | 输入水位须在 cutoff 前发布并收到且覆盖区间；缺失/晚到/incomplete not_evaluable |
| input_status、missing_status、reason_codes | 确定性输入准入器 | present/missing/unknown/rejected/rejected_future/not_evaluable 分开记；unknown 不可作为特征 |

## 5. C 点时证券池账本：universe_ledger.v1

粒度：一个池快照中的每只母体证券一行，包括入选、排除和未知项。只留入选证券不能重建总体。

| 字段 | 来源/产生时点 | PIT、hash 和失败处理 |
|---|---|---|
| universe_snapshot_id、policy_version、universe_hash | 池构建器与冻结政策 | 读标签前冻结；hash 覆盖完整母体（含排除项）和规则 |
| exchange、code、security_id、board、instrument_type、listing_status、effective_from/to | 版本化历史证券主表 | 历史 as-of 状态；现时名单不回填。明确排除保留 excluded + reason |
| status_type/value/effective interval | 历史 ST、停复牌、风险警示等来源 | 只用覆盖 cutoff 的有效状态；缺失 not_evaluable；过滤策略须冻结 |
| calendar_id/version/hash | 版本化交易日历 | 须覆盖证券和决策时段；未知 not_evaluable |
| as_of_at、decision_cutoff_at、captured_at | 池规则观察时点、预测 cutoff、实际 writer 时钟 | as_of 不得晚于 cutoff；captured_at 不能伪装为历史可得时间 |
| provider/product/version、first_available_at、received_at、revision_id、source_evidence_id | 历史主表/状态/日历来源与收件日志 | PIT 双时钟均须 <= cutoff；当前状态回填/unknown not_evaluable |
| membership_status、eligibility_status、exclusion_reason_codes、row_hash | 冻结池政策逐行计算 | 每个母体成员恰好分类；unknown 不算 eligible；排除行不能删除 |

## 6. D 成熟标签账本：mature_label_ledger.v1

粒度：prediction_id × horizon × label definition/version 一行。独立标签 writer 在目标结果成熟后写入；预测器和特征 reader 无此库权限。

| 字段 | 来源/产生时点 | PIT、hash 和失败处理 |
|---|---|---|
| label_id、prediction_id、observation_key、horizon、target_definition、target_start_at/target_at、label_definition_version | 预测引用、预登记标签协议和交易日历 | 目标时刻预先确定；孤儿/目标键不一致 rejected |
| outcome、realized_return_gross/net、neutral_band_version | 标签计算器对合格目标行情的确定性转换 | 结果仅在目标期后生成，绝不进入预测特征；net 缺成本版本时为 null + reason |
| target_source/product/version、target_row_refs、target_first_available_at、target_received_at、target_revision_id | 目标源记录和真实收件日志 | 允许晚于 forecast cutoff，但须真实记录；source/rights unknown -> not_evaluable |
| watermark_id/published_at/received_at、coverage_status、missing_slots | 目标完整性水位 | 目标行有效且覆盖完整后才可成熟；水位缺失/incomplete 不可 mature |
| maturity_status、maturity_at、missing_reason、reason_codes | 标签成熟状态机 | pending/mature/no_trade/missing_data/not_evaluable/rejected 分开；maturity_at 是证据齐备实际时刻，不是 target_at |
| raw_payload_hash、target_rows_hash、label_hash、canonicalization_version、created_at、supersedes_label_id | 原始目标、规范目标行、标签 writer | hash 缺失/不符不得评分；修订追加新标签，不改预测 |

missing_data 表示目标 bar 应存在但在完整来源覆盖下确实缺失；来源覆盖 incomplete/unknown 为 not_evaluable；经独立证据确认的停牌/零成交为 no_trade。三者不得互换。

## 7. 来源与权限矩阵

| 数据域 | 权威来源/组件 | 禁止替代 | 不满足时 |
|---|---|---|---|
| 预测、概率、模型版本 | 冻结推理器、模型 manifest、可信运行日志 | 事后重跑、当前模型、手工补录 | not_evaluable |
| 输入值、source version、available/received | 原始供应方行、版本化 adapter、实际收件日志 | retrieved_at/bar time/下载成功时间冒充历史时间 | unknown -> not_evaluable；未来 -> rejected_future |
| 点时证券池 | 历史主表、状态、日历、冻结池政策 | 当前股票池、现时状态回填、只保留入选项 | unknown -> not_evaluable；规则排除保留 excluded |
| 结果标签 | 获准目标行情、完整水位、独立 label writer | 预测输出、页面现价、target_at 冒充 maturity_at | pending/not_evaluable；不评分 |
| 数据权利 | 确切主体、供应商、产品、用途的书面条款 | API 可访问、网页公开、其他账号许可 | unknown/denied fail-closed |
| hash | 接收器、规范化器、冻结 manifest | 只存模型 hash 或用单个包 hash 代替逐行追踪 | 缺失/不符阻断 |

## 8. 最小验证接口规格（合同，不表示已实现）

- validate_forecast(forecast, input_snapshot, universe_row) 返回 status、eligible、reason_codes、audit_events。
- validate_input_row(row, feature_cutoff_at, source_manifest, watermark) 返回 status、usable_asof、reason_codes、audit_events。
- rebuild_universe(all_rows, policy_version, as_of_at, cutoff) 返回 universe_hash、eligible/excluded/not_evaluable 行。
- mature_label(forecast_ref, target_rows, watermark, label_definition) 返回 maturity_status、matured、maturity_at、missing_reason、label_hash、reason_codes。
- join_for_scoring(forecast_row, matured_label_row) 返回 paired、score_denominator、reason_codes。

接口应确定性、无网络、无生产 reader。每个结果包含稳定排序的原因与逐项 audit_events。预测/特征 reader 不得查询标签库；标签器不修改预测账本。评分 join 只接受成熟标签，所有机会仍留在总体审计账本中。

## 9. 最小合成接口测试规格（本轮只列规格，不运行）

仅用隔离临时目录和合成 fixture；不可读真实行情、生产库或网络。每个失败例断言稳定 reason code。

1. 完整正例：created_at 严格早于 cutoff、输入双时钟合格、PIT universe 与 hash 完整 -> eligible。
2. forecast_created_at 等于或晚于 cutoff -> rejected_future。
3. first_available_at 或 received_at 晚于 cutoff -> rejected_future；retrieved_at 不得放行。
4. 必要时间 unknown、无时区或精度不足 -> not_evaluable。
5. cutoff 后 revision 用作特征 -> rejected_future；存在旧版本时选取符合 cutoff 的版本并保留修订链。
6. 输入水位缺失、晚到或 incomplete -> not_evaluable，即使观察行数齐全。
7. universe 有效期、双时钟合格且政策纳入 -> eligible。
8. universe 首次可得晚于 cutoff、证券状态或日历缺失 -> not_evaluable，不使用当前状态回填。
9. universe hash 从完整母体（含排除项）可重建；排除行保留原因。
10. 预测器尝试读标签 schema/path -> 权限拒绝；标签写入不得改变预测表或 hash。
11. target 行已到但完整水位未到 -> 不得 mature。
12. 完整水位确认目标槽缺行 -> missing_data；来源不完整/未知 -> not_evaluable；独立确认停牌/零成交 -> no_trade。
13. maturity_at 必须是成熟证据齐备的真实时间；用 target_at 代替应失败。
14. observation_key/target_at/label version 不同 -> join 拒绝；不同模型 prediction_id、同 observation_key 可配对。
15. 改动任一 raw/row/normalized/model/input/universe/label hash 覆盖字节 -> hash_mismatch。
16. 权利 unknown/denied -> fail-closed；接口可连接不等于授权。
17. null/blank/unknown/非法 status 不得默认为 eligible、mature 或中性分。
18. 重复 ID、自然键冲突、乱序 revision 保留审计，不静默覆盖。
19. 重建总体并输出 eligible/excluded/not_evaluable/rejected_future/abstain/matured 数量；每项机会有唯一最终分类。
20. 相同规范对象在冻结序列化版本下 hash 相同；其他版本不得冒充同一 hash。

建议验收：20 项全部通过；重复执行输出字节一致；报告记录 expected/actual、fixture hash、命令、环境、退出码和实测耗时。未执行必须标 NOT RUN，不能把测试规格写成实现或通过。

## 10. 现状、阻塞与后续门槛

本文只定义目标 schema，不表示这些字段已存在于旧 JSONL。隔离包旧记录缺 provider/product version、逐行 first_available_at、真实 received_at、逐行输入/目标 hash、decision_id 和期限成熟证据；目前没有今日盘前预测、5m OHLCV、点时证券池或成熟标签账本。见同目录 R7 PIT 捕获合同、来源权利 manifest、R8 validator 报告及当日覆盖审计。

实现前须先取得书面用途权利，补齐来源版本/双时钟/修订链/水位，随后在隔离目录实现四类 append-only ledger 和访问隔离，再用合成 fixture 执行测试并独立审查。预测准确率结论：无新增样本、未测；本文不声称预测变准。

## 11. Diff、命令、进程、耗时与阻塞

- Diff：新增本文一份；应用代码、模型、运行数据、数据库及既有数据均未修改。
- 测试、回测、预测、抓取：均未运行。
- 命令：PowerShell 在隔离目录执行文件清单、rg 搜索、Get-Content 只读检查；只写入本文目标路径。
- 进程数和精确耗时：未单独计量，记为未测；无并行模型进程。
- 阻塞：数据授权、逐行来源/双时钟/水位、真实点时证券池和成熟标签仍缺失。
