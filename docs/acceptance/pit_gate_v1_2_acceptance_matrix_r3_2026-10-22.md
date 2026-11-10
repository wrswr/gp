# PIT Gate v1.2：最小 SQLite 验收矩阵（R3/10）

**状态：独立验收规格，尚未实现/运行。** 本文把 R2 的五项一致性复核转成未来 v1.2 gate 的合成拒绝/放行断言。它不代表现有 v1.1 已满足要求。只规定 ephemeral SQLite（sqlite3.connect(":memory:")，PRAGMA foreign_keys=ON）用例；不读取真实新闻、行情、运行库或生产模型。

## 目标与约定

- 测试对象是准入/时间/标签/hash 门。负例必须在数据进入 model_fit_input_event、prediction_feature_input、成熟标签分母或任何评分聚合前硬拒绝；不得把权限失败转换成 NON_EVALUABLE 样本来绕过用途授权门。
- 每个 REJECT 用例使用独立 SAVEPOINT。预期错误必须匹配指定 gate 错误码/消息；错误后回滚并断言被拒行数为 0、下游 fit/prediction/outcome/评分分母无新增。捕获“任意 SQLite 异常”不算通过。
- 正例必须覆盖一条合法链：有证据的用途授权 → 按序 capture/body/feature → cutoff 时可见的 bar revision → 完整成熟证据 → 合法分类。时间统一为可排序的 UTC RFC 3339 表示；未知时间不得以发布时间、回补时间或默认值替代。
- 下表的触发器/错误码是 v1.2 应暴露的验收接口名，供未来实现映射；不是声称 v1.1 当前会产生这些错误。

## 合成 SQLite 验收矩阵

R2 映射：A1 对应第 1 项，A3 对应第 2 项，A2 对应第 3 项，A6 对应第 4 项；R2 第 5 项拆为 A4（成熟证据）和 A5（状态/结果类别正交），避免单一断言掩盖两类错误。

| ID | R2 复核 / 最小字段 | 合成写入与触发条件 | 预期断言 |
|---|---|---|---|
| A1 授权未知 | rights scope/request：requested_use、permission_state；授权证据：terms_uri、terms_version、authorized_party、产品/字段范围、terms_sha256、证据记录时间。 | 对 model_training 造 permission_state=unknown，或只有占位 SHA、缺条款证据/主体/用途范围；尝试登记 capture、fit input 或预测输入。 | IntegrityError: REJECT_RIGHTS_UNCONFIRMED。不得落成 NON_EVALUABLE，不得进入成熟/模型分母；回滚后所有相关行数不变。正例：授权主体、数据范围、用途、版本及可校验文件 SHA 均匹配时才允许继续。 |
| A2 本地收取晚于 cutoff | bar/revision：first_available_at、received_at、feature_cutoff_at、revision_id、bar_timestamp_basis。 | 设 first_available_at <= cutoff < received_at，供应商虽已发布，但本系统在决策截点后才收到；另造缺失 received_at、cutoff 后才出现的 revision、未知/冲突 bar 起止语义。 | 分别拒绝为 REJECT_INPUT_RECEIVED_AFTER_CUTOFF、NON_EVALUABLE_RECEIPT_TIME_MISSING、REJECT_REVISION_NOT_KNOWN_AT_CUTOFF、REJECT_BAR_TIMESTAMP_BASIS_UNKNOWN。不得以 first_available_at 单独放行实际系统回放；只有 first_available_at <= cutoff AND received_at <= cutoff 且所选版本当时已知的正例通过。枚举映射固定为 interval_start ↔ bar_start、interval_end ↔ bar_end；冲突硬拒。 |
| A3 派生特征早于其输入可用 | capture_event.captured_at、可选正文 encrypted_news_text.stored_at、derived_feature.capture_id/text_id/processing_ready_at/stored_at。 | 负例一：processing_ready_at < captured_at。负例二：依赖正文但 processing_ready_at < body.stored_at。 | 分别 IntegrityError: REJECT_FEATURE_READY_BEFORE_CAPTURE / REJECT_FEATURE_READY_BEFORE_BODY_STORED。即使 processing_ready_at <= feature_cutoff，也不能预测 gate 放行。正例顺序必须满足 captured_at <= body.stored_at <= processing_ready_at <= feature_cutoff（无正文特征满足 captured_at <= processing_ready_at）。 |
| A4 成熟度证据缺项 | label ledger：maturity_state、target_end_at、maturity_at、watermark_complete_through_at、watermark_recorded_at、watermark_sha256、target_definition/version、label_sha256。 | 对 maturity_state=mature 分别删除 target_end_at、水位 complete_through、水位 recorded_at、水位 hash、标签 hash 或目标定义版本；再造水位覆盖范围早于 target_end。 | 缺任一必需项拒绝 REJECT_LABEL_MATURITY_EVIDENCE_INCOMPLETE；水位未覆盖 target end 拒绝 REJECT_LABEL_WATERMARK_BEHIND_TARGET_END。不得仅凭 resolved_at 或日期已过记成熟。正例须有完整字段、watermark_complete_through_at >= target_end_at、watermark_recorded_at >= target_end_at，并且 maturity_at >= watermark_recorded_at。 |
| A5 状态与方向类别正交 | 分列 maturity_state（pending/mature/source_incomplete/matured_missing/invalid）与 outcome_class（up/neutral/down/no_trade）；可评分标签另有 net_return、目标定义和成熟证据引用。 | 负例：pending+up、source_incomplete+neutral、matured_missing+down；再造仅有类别值、无独立成熟状态的行。 | 前三项拒绝 REJECT_OUTCOME_CLASS_WITHOUT_MATURE_LABEL；缺独立状态字段拒绝 REJECT_MATURITY_STATE_REQUIRED。matured_missing 只能在完整水位覆盖 target end 且目标确应存在时表示缺失，不得伪装成方向类。正例 mature+up/neutral/down 按冻结阈值与净收益一致；mature+no_trade 需有独立可核验无成交证据，且不得计作方向正确/错误。 |
| A6 原始与规范化 hash 分开 | 数据包/行：source_file_sha256、raw_record_sha256、canonical_row_sha256、canonicalization_version；禁止未定义语义的单一 row_sha256。 | 三组内存样例：①原始行只改变空格/换行、解析字段相同；②改变一个规范化字段值；③缺任一 hash 或 canonicalization 版本。 | ① raw hash 必须变化、canonical hash 必须相同；② raw 与 canonical hash 均按定义变化；③拒绝 REJECT_ROW_HASH_SEMANTICS_INCOMPLETE。文件 SHA 必须覆盖原始文件字节。SQLite 本身不负责计算 SHA；同一内存夹具中的配套 verifier 对原始字节及规范字段计算/比对 digest，SQLite gate 只强制 hash 字段存在且 canonicalization_version 固定。Canonical 序列化（字段顺序、UTF-8、时区、数值/空值格式）须由版本冻结，否则该行不可准入。 |

## 阻止误放行的完成定义

只有以下条件全部满足，才能把 PIT gate v1.2 标记为“验收完成”：

1. A1–A6 的每个拒绝用例都以指定错误码/消息失败；每项至少有一个对应正例通过。正例/负例均只用合成值，执行环境为内存 SQLite。
2. 每个负例失败后，SAVEPOINT 回滚验证没有留下 capture、feature、bar input、fit input、prediction、outcome 或评分分母记录；尤其授权未知不能成为 NON_EVALUABLE 后继续计分，未成熟/不完整标签不能进入方向指标分母。
3. A2 和 A3 的时间顺序逐项断言；缺时间、缺 revision 或未知 bar 时间语义明确拒绝/标为不可评估，不能静默补齐或使用事后回补版本。合法顺序正例通过，说明 gate 没有把所有输入一概拒绝。
4. A4/A5 的成熟证据、状态和结果类别能独立查询；pending、source_incomplete、matured_missing、invalid 均不进入 UP/DOWN/NEUTRAL 评估分母；合法 mature 方向标签才可计分，no_trade 单独报告。
5. A6 的三种 hash 语义满足上表变形关系，且错误或缺失 hash 不会回退到旧 row_sha256。验收报告记录 schema/verifier SHA、SQLite 版本、每项期望与实际错误码、回滚后行数、正例/负例计数。

任一断言缺失、错码、被宽泛异常捕获、拒绝后有残留、标签进入分母或正例无法通过，都判 **NO-GO**。完成本规格本身不等于数据授权、真实数据 PIT、采集、模型训练、生产或收益结论；它仅定义未来合成 gate 验收的阻断条件。

## 证据与实现定位

- docs/acceptance/source_admission_crosscheck_r2_2026-10-22.md:8-40：R2 五项发现及建议，分别涉及权限、派生特征时间、bar receipt/cutoff 与时间枚举、行 hash 语义、标签成熟度与类别。
- lab_tmp/specs/pit_news_forward_trial_v1_1.sql:18-37,49-61,118-152,308-390：当前 v1.1 权限事件、capture/feature 时间、预测及 outcome 字段/触发器；成熟度 ledger、target_end、水位和 label hash 尚不在 outcome 表中。
- lab_tmp/specs/verify_pit_news_forward_trial_v1_1.py:1-48,55-85,108-275：当前 verifier 使用 :memory: 与 expect_block；合成 grant 使用固定 "a"*64，现有拒绝断言没有覆盖本矩阵中的未知授权、late receipt、ready 顺序、成熟证据与双 hash 语义。
- docs/acceptance/baostock_5m_bar_input_contract_r2_2026-10-22.md:38-48,114-123,169-188：bar 时间字段、首发/收取时间、cutoff 与成熟证据边界。
- docs/research/pit_news_forward_validation_and_rights_plan_2026-10-22.md:38-45,60-62,109-111：新闻采集授权默认阻断、来源可得时间，以及结果类别与不可评估状态的分离要求。

本文件只新增验收规格；pit_news_forward_trial_v1_1.sql 与 verify_pit_news_forward_trial_v1_1.py 保持不变，本轮未运行测试。



