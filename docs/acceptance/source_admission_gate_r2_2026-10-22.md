# R2 最小机器判定 Source Admission Gate（lab 增补规格）

日期：2026-10-22  
状态：只提出既有 Manifest 规范的最小增补；不是实现，也不修改现有规范文件。  
范围：仅基于 lab 的 Manifest 规范、R2 计划、BaoStock 小样本 manifest/CSV 及既有 R2/R4 lab 审计。没有联网、抓取、访问生产、改数据库/源码或运行测试。

## 1. 目的与裁决语义

现有 [数据 Manifest 规范](data_intake_manifest_spec_2026-10-22.md) 已定义 provider、rights、文件 hash、first_available_at、复权、覆盖和标签状态的字段形状。本规格只补一个确定性的 admission gate：把这些字段转成逐用途、逐阶段的 allow / reject / unknown 判定，避免“JSON 格式合格”被误读成数据可用于预测验收。

Gate 输出四种结果：

- ACCEPT：本次声明用途所需的全部许可、来源、时序、覆盖、行完整性与标签条件均明确满足。
- ACCEPT_LIMITED：仅接受明确列出的受限用途，例如核对已存在 lab 文件的字节数、列名与 manifest hash；禁止超出用途范围。
- REJECT：许可明确禁止请求用途，或文件/hash/schema/时间语义出现可判定违规。
- NON_EVALUABLE：关键字段、许可或历史完整性未知，无法作肯定或否定判断。不得将其统计为“零收益/预测失败”。

若同一来源包的供应商/法律权限未知但用户请求训练或确认性评估，权限维度为 NON_EVALUABLE 并阻断该动作；若条款明确禁止该请求用途，结果为 REJECT。另有一类独立的本地处理限制：若当前 manifest 明确要求隔离留存且未确认前不得训练/生产/再分发，则这些请求在本次 lab gate 中按策略拒绝（REJECT），但这不等同于断言供应商条款在法律上禁止该用途。被禁止的再分发不自动禁止有明确授权的本地研究，但公开展示/分享请求必须单独检查对应 use_permission。

## 2. 最小 manifest 增补字段

以下是新字段建议，不要求重写既有合同。每个 admission 记录必须固定 gate_version、请求用途和输入 manifest hash，确保相同输入得到相同裁决。

### 2.1 rights_scope、terms_version、use_permissions

建议字段：

    rights_scope:
      rights_holder
      licensee_or_account_scope
      provider_id
      product_id
      covered_dataset_types[]
      covered_fields[]
      territory
      user_type
      environment_scope
      effective_from
      effective_to
      retention_limit
      derivative_scope

    terms_version:
      terms_document_ref
      terms_document_sha256
      terms_version_or_revision
      terms_effective_at
      provider_confirmation_ref
      confirmation_received_at

    use_permissions:
      local_storage: allowed | denied | unknown
      caching_and_backup: allowed | denied | unknown
      offline_research: allowed | denied | unknown
      model_training: allowed | denied | unknown
      derived_internal_use: allowed | denied | unknown
      derived_output_display: allowed | denied | unknown
      external_sharing: allowed | denied | unknown
      public_service: allowed | denied | unknown
      raw_redistribution: allowed | denied | unknown

每种 permission 必须附 evidence_ref 和适用边界；不得从客户端开源许可证、接口可访问、网页没有禁令或口头答复推断数据服务授权。terms_document_sha256 用于固定条款原文；terms_version 必须指向供应商适用于本账户/产品/日期/字段的条款版本。

裁决函数只核对这次请求的用途集合 requested_uses。所需 permission 任一 denied 则 REJECT；任一 unknown 则 NON_EVALUABLE；不在 requested_uses 内的能力不影响本次内部研究，但必须继续禁止未授权动作。任何权限如果超过 effective_to、retention_limit 或 environment_scope，视为 denied_for_request。

### 2.2 first_available_at、bar_timestamp_basis 与时间有效性

每条行情/状态/特征输入最少需要：

- provider_event_at：来源记录/市场事件时间。
- bar_timestamp_basis：bar_start、bar_end、instant、session_date_only、unknown。
- bar_start_at / bar_end_at：有区间的 bars 必须有明确起止和交易时区。
- first_available_at：该精确记录和版本首次可从该来源取得的时刻。
- received_at：本地首次收到时刻。
- revision_id 与 source_record_id：区分历史修订和精确源记录。
- feature_cutoff_at / forecast_at：本次决策允许的信息截点。

可判定规则：

1. 缺 first_available_at 或 bar_timestamp_basis=unknown：行级 PIT 为 unknown，确认性 gate 为 NON_EVALUABLE。
2. first_available_at 晚于 feature_cutoff_at：拒绝该输入，reason=input_available_after_cutoff。
3. 对最终 OHLCV bar 特征，不能因 bar_start 已早于截点就使用尚未闭合的 bar。要求 bar_end_at 已到达，且 first_available_at 不晚于截点；如要使用盘中部分 bar，必须在预注册定义部分 bar 的具体字段和可得规则。
4. first_available_at 与 received_at 不同，保留两者；不得用 retrieved_at、下载时间、交易日期或发布/事件日期替代历史 first_available_at。
5. 日线只有 session_date 不能证明盘中决策前已可得；只能在 provider 明确提供可得时刻或采用预先冻结的保守次日可用规则后使用。

### 2.3 provider_revision 与来源稳定性

除既有 provider_id/provider_version，增加：

    provider_revision:
      api_product_version
      api_schema_version
      provider_data_revision
      revision_policy
      as_known_snapshot_available: true | false | unknown
      record_revision_id
      source_record_id

服务/产品版本、字段语义版本、行修订版本分别记录；客户端包版本不等于服务端行情版本。若供应商没有修订历史或服务版本，必须记 unknown，并阻断需要历史 as-known 复现的评估，不能将当前修订后历史值冒充当时所见值。

### 2.4 完整水位和覆盖计数

每个文件或数据分区的 coverage 项增加：

    coverage_unit
    calendar_id
    calendar_version
    universe_snapshot_hash
    expected_count
    observed_count
    known_missing_count
    unknown_missing_count
    missing_reasons[]
    source_watermark_at
    complete_through_at
    coverage_status: complete_verified | partial | source_incomplete | unknown

覆盖的 expected_count 必须由相同版本的 PIT 证券池和交易日历推导。完整条件为 observed_count + 有证据的 known_missing_count = expected_count、unknown_missing_count = 0，且 source_watermark_at 和 complete_through_at 覆盖当前目标窗口。停牌/无成交可以是已知缺口原因，但不能伪装为已观察到的 bar。请求成功次数和已返回行数不能单独得出 complete_verified。

### 2.5 row_sha256 与文件 hash

保留现有文件 sha256、byte_size、row_count，并要求：

- 每个规范化 row 都有 row_sha256；hash 输入固定为 schema_version、规范字段、统一时区/小数/空值的内容，不包含 row_sha256 自身。
- 每个 file hash 覆盖实际原始字节；CSV 编码、换行和分隔符固定。
- 若源提供 source_record_id / revision_id，纳入行身份；若源无此类字段，标记 source_row_id=unknown，不自行捏造源版本。
- intake 记录 verified_row_count、invalid_row_count、duplicate_key_count；任何重复主键或行 hash 不一致必须阻断 confirmed admission 并保留拒收行/原因。
- manifest 自身需放在独立 checksum/signature sidecar 或外层交付清单中固定，避免只自称包含 hash 而无法验证清单内容。

文件 hash 匹配只证明包字节未变化；不证明供应商真实性、许可、PIT 或数据覆盖完整。

### 2.6 标签 maturity_state

标签行最少字段：

    decision_id
    code
    horizon
    forecast_at
    target_start_at
    target_end_at
    maturity_at
    maturity_state: pending | mature | matured_missing | source_incomplete | invalid
    target_source_id
    target_source_version
    target_source_hash
    source_watermark_at
    complete_through_at
    label_definition_version
    missing_reason
    label_row_sha256

可判定规则：

- pending：目标窗口尚未结束，或完整水位未覆盖目标末端。
- mature：窗口已结束，所需来源完整水位覆盖 target_end；目标计算成功、定义/版本/hash 齐全。
- matured_missing：完整水位已证明覆盖 target_end，但按目标定义应有的值缺失；必须带稳定 missing_reason。不得把空值、下载失败或日历经过直接标作此状态。
- source_incomplete：来源存在缺口、修订/水位不明或不能证明目标窗口完整。
- invalid：字段、主键、hash 或定义违反合同。
- source watermark 不到 target_end 时禁止 mature 或 matured_missing。
- 要计算可交易净收益，还需 cost_model_version 和 execution status；标签成熟不代表订单可成交。

## 3. Gate 机器逻辑和拒收原因

对每个 data file、row 和 label 分别执行阶段检查，不能让一个包级 pass 隐藏部分行缺失。

| 顺序 | 输入检查 | 失败状态 | 最低原因码 |
|---|---|---|---|
| G0 manifest/schema/hash | schema_version 可识别；路径不越出 lab 数据包根；byte size、row count、file hash、逐行 hash 可复核；唯一键/字段合法。 | REJECT 或部分数据包 NON_EVALUABLE | manifest_schema_unknown、file_hash_mismatch、row_hash_mismatch、duplicate_key、row_count_mismatch |
| G1 rights scope | requested_uses 落入主体、产品、字段、地域、用户、环境和许可有效期；相关 use_permissions 明确 allowed。 | denied 时 REJECT；unknown 时 NON_EVALUABLE | rights_out_of_scope、rights_prohibited、rights_unconfirmed、terms_version_unpinned |
| G2 provider/version | provider_id/product_id、服务/API/schema 版本、revision policy 可识别；所需时可回放 as-known revision。 | NON_EVALUABLE | provider_version_unknown、revision_history_unavailable |
| G3 event/PIT time | bar_timestamp_basis 已知；first_available_at <= feature_cutoff_at；最终 bar 已闭合；决策时间严格早于目标时间。 | 未来输入 REJECT；时间缺失 NON_EVALUABLE | input_available_after_cutoff、bar_basis_unknown、first_available_missing、target_time_invalid |
| G4 coverage | expected roster/calendar counts 同版本；已观察/已知缺失/未知缺失可对账；水位覆盖目标时段。 | incomplete/unknown → NON_EVALUABLE | coverage_watermark_missing、unknown_missing_rows、universe_coverage_incomplete、source_incomplete |
| G5 adjustment/security state | 复权口径与公司行动版本可审计；历史证券状态有效区间与首次可得时间覆盖决策截点。 | NON_EVALUABLE | adjustment_basis_unknown、corporate_action_missing、pit_security_state_unknown |
| G6 label maturity | 逐行 maturity state 与 target_end、水位、label hash 一致；候选/基线同 decision_id/code/horizon/label/cost version。 | 不成熟/不匹配不计绩效，保留 ledger | label_pending、label_source_incomplete、label_hash_invalid、baseline_unpaired |
| G7 requested study | 该次用途所有必需行/标签达到预注册要求；以前看过的日期不能标 unseen。 | 只允许探索或 NON_EVALUABLE | previously_viewed_confirmatory、mature_sample_missing、preregistration_missing |

优先级是：任一明确禁止的所请求用途或内容完整性错误 → REJECT；无明确拒绝但关键证明字段 unknown/incomplete → NON_EVALUABLE；所有请求维度通过才 ACCEPT。部分文件可以逐文件 ACCEPT，不能将包级 ACCEPT 传播给未通过的分区/行。

等价的最小确定性决策顺序：对每个文件/行/标签分别计算 `requested_uses` 的权限与 G0–G7 检查；先检查显式本地处理禁止或条款 `denied`，随后检查字节/行完整性违规，任一命中则 `REJECT`；否则，任一必需权限、来源证明、时间、覆盖、水位或标签状态为 `unknown/incomplete` 则 `NON_EVALUABLE`；若所有门都明确通过但用途被限定（例如仅 lab 文件审计），则 `ACCEPT_LIMITED`；其余全部明确通过时才 `ACCEPT`。`UNKNOWN` 不能被解释为 `allowed`，也不能折算成零行或失败样本。

## 4. BaoStock 现有 manifest/CSV 的逐字段裁决

裁定符号：ALLOW-LIMITED = 仅允许执行任务授权的 lab 文件/列/hash 审计；DENY-FOR-REQUEST = 对当前申请的训练/生产/再分发明确阻断；UNKNOWN = 来源材料不足，不能推断允许或事实成立。它们不是对供应商协议的法律解释。

| Gate 字段 | 现有证据 | 对本次文件审计 | 对确认性研究/训练 | 判定原因 |
|---|---|---|---|---|
| provider/product | manifest provider 为 BaoStock public historical market-data API；客户端 baostock 0.9.4 / module 00.9.40。 | ALLOW-LIMITED | UNKNOWN | 能识别接口和客户端，不能锁定服务端数据产品/版本。 |
| terms_version / rights_scope | manifest 记录公共 API 文档未找到数据服务条款；client license 为 BSD，manifest 明示数据留存、缓存、训练、衍生分享权未确认。 | ALLOW-LIMITED（只读审计已有文件；依据当前任务授权和 manifest 隔离约束） | 供应商/法律授权 UNKNOWN；当前训练/生产/再分发请求因 manifest 的本地处理限制而被 REJECT | client 许可证不覆盖上游数据服务；缺许可正文、版本/hash、用途权限。拒绝本次动作不构成法律条款结论。 |
| use_permissions | 无逐用途 permission 明细；manifest 限制先留在 lab，条款确认前不得用于生产/训练或再分发。 | ALLOW-LIMITED | offline research/cache/derived share 的供应商权限 UNKNOWN；training/production/redistribution 的本次动作按 manifest 本地处理限制 REJECT | 请求用途必须逐项有供应商许可；同时遵守 manifest 的本地处理策略；不把未禁止推断为允许。 |
| provider/API revision | 文档 URL 指向 master branch，revision 明确 mutable 且无 Git commit；客户端版本存在。 | ALLOW-LIMITED | UNKNOWN | 客户端包不是服务端数据版本；未提供历史修订/as-known policy。 |
| file byte_size/file sha256 | 五个 CSV 均与 manifest 文件级大小及 SHA-256 一致；本报告另计算 manifest 本身 hash，但原 manifest 未自带该 hash。 | ALLOW | 不足以准入性能研究 | 包内容可做传输完整性核对；文件 hash 不证明数据真实性/授权/PIT。 |
| row_count/row_sha256 | 实际 CSV 行数为日线 5,612、5m 576、stock_basic 4、status 8、delisted metadata 5；manifest file entries有大小/hash，未逐文件声明 row_count；CSV 无 row_sha256。 | 部分 ALLOW（本地盘点行数） | UNKNOWN / 不满足既有行合同 | coverage 有总行数可对照，但没有逐行内容身份和行版本。 |
| first_available_at/received_at | CSV 只有 date/time；manifest created_at/retrieved_at 是本次 probe/下载时间，无逐行 provider 首发或本地接收时间。 | 只允许字段存在性审计 | UNKNOWN，PIT gate 不通过 | event/date 与本次下载时间不能替代历史 first_available_at。 |
| bar_timestamp_basis | 日线 date；5m time；无 bar_start_at/bar_end_at/interval closure semantics。 | 字段本身可识别 | UNKNOWN | 不知道 5m time 表示起始、结束或最终可用时点；不能严格避免未闭合bar。 |
| completeness watermark | manifest 23 请求成功、0失败；日线每只 1,403 行；5m 每代码/日期 48 行；重复/空白自检为0。没有calendar_version、全池 expected_count、known/unknown missing 对账和 source complete_through_at。 | ALLOW-LIMITED（描述返回样本） | UNKNOWN，不能证明连续完整 | API调用 success 和返回行数不是服务端水位。manifest 的成熟 T+3 日期还依赖交易日历确认。 |
| adjustment_basis / provider_revision | scope 和文件名称 unadjusted，adjustflag=3；无 factor version、公司行动行、revision_id 或修订策略。 | ALLOW-LIMITED（可标记样本未复权） | UNKNOWN | 只能知道样本按未复权导出；收益标签和未来修订值不可复算。 |
| row security / historical universe | stock_basic 四只当前在市代码；historical status 8 行，仅 2021-12-31/2026-10-21 两个截面；另 5 行 delisted metadata，无对应历史行情或完整证券池。 | ALLOW-LIMITED | UNKNOWN；幸存者偏差未排除 | 只能证明少量状态抽样；不能证明每个决策日完整点时全池和首次可得状态。 |
| maturity_state / label hash | 没有逐期限标签表；mature_t3_signals_until 只是带“if exchange calendar confirms”的计算范围声明。无 label state/target_at/maturity_at/source watermark/hash。 | 可审计该声明存在 | UNKNOWN，确认性成熟标签配对数为0 | 条件日期不是逐行成熟标签。不得由日历经过或空值推断 mature/matured_missing。 |

最终机器裁决：该 manifest 的 **文件完整性子门通过**；对“本次 lab 字段/hash 盘点”用途为 ALLOW-LIMITED；对确认性多日/5m 评估为 NON_EVALUABLE；对当前 manifest 明确限制下的训练/生产/再分发请求为 REJECT（本地处理策略裁决）。供应商/法律许可状态仍为 UNKNOWN；此拒绝不声称供应商条款已被查明或禁止。没有任何模型表现或有效预测样本结论。

## 5. 最小授权数据包和入场顺序

1. **先批许可**：提供针对实体/产品/账户/数据字段/日期范围的书面 terms，明确 local storage/cache、offline research、model training、derived internal use/display、external sharing 和 raw redistribution 的允许/禁止/未知状态、有效期、保留/删除义务。terms 文件带版本和 SHA-256；客户端 BSD 不可代替。
2. **再冻结来源版本**：记录 provider/product/service/API/schema version、revision policy、首次可得时间能力、历史 as-known snapshot 能力和字段字典版本。若服务版本或可得时序不支持，适用 run 降级为 exploratory 或拒绝确认性研究。
3. **交付价格和覆盖文件**：5m/1d bars 按合约含 bar_start/end、明确 timestamp basis、provider_event_at、first_available_at、received_at、provider_revision、row_sha256、调整口径/因子版本；另交日历版本、逐日完整水位/缺失原因、公司行动和价格限制规则。包 manifest 每文件有 row count/bytes/file hash，另校验逐行 hash。
4. **交付历史证券池/状态**：覆盖所选时间区间全部研究池成员，包含退市证券、上市/退市/ST/停复牌等有效区间及首次可得时间；能计算冻结 universe snapshot 和 coverage watermark。当前存续股票名单不满足。
5. **交付决策和成熟标签**：按逐证券/期限给 target_at、maturity_at、maturity_state、missing_reason、源 hash/watermark，并通过既有 decision_id 和预注册冻结基线同样本配对。水位未覆盖 target_end 的只能 pending/source_incomplete；完整水位下缺目标才可 matured_missing。
6. **逐层准入**：文件 hash/行 hash → rights scope → provider revision → time/PIT → calendar/universe coverage → adjustment/status → label maturity/pairing → preregistered study. 任一层失败保留原始拒收原因，不以单个包级状态掩盖缺失行。

许可允许的内部探索与确认性研究是不同 requested_uses。即使允许字段审计，也不能据此训练、回测晋级或发布派生结果。

## 6. 与既有 R2/R4 结论的关系

本规格补充 machine-readable 门控语义，不改变既有 R2/R4 的数据事实和 NO-GO。现有 Manifest 规范已列 rights 字段、first_available_at、coverage、row hash 和 maturity count；本规格增补的是可比较的权限范围/版本/用途授权、bar 时间语义、服务端修订、水位对账、逐行 hash 和确定性 gate 输出。BaoStock 样本可以让文件层通过，但缺授权/PIT/全池/成熟标签时仍不能通过确认性层。

不重写 R1 全池不可变账本、推荐准入规则或多日预测效果报告。将来若实现，应该把本 gate 的 source/label verdict 作为上游输入，与全池 ledger 按其既定 decision_id/run_id 关联，而不是在这里重复设计候选台账。
