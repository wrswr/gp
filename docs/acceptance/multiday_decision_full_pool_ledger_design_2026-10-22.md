# 多日决策全池不可变台账：最小设计（暂不实施）

日期：2026-10-22  
状态：设计草案；没有代码、数据库、实验或迁移变更。

## 1. 目的和边界

把每个独立历史决策时点的“全研究池成员 → 点时资格/失败原因 → 冻结输入与版本 → 候选预测 → 标签成熟状态 → 同行基线配对”记录为可复核、不可覆盖的研究账本。账本保存研究评估分母；推荐表继续承担当前产品展示职责。

此设计不追补或重写已查看历史数据，不声称旧回放是盲测。已查看历史只能用于探索；效果验收必须在之后未查看、按新协议预注册的时间窗上执行。当前 PIT 路径应继续对缺失历史源的 run 返回 non_evaluable。

背景证据见 [多日准入链路审计](multi_day_admission_chain_audit_2026-10-22.md)、[PIT 历史回放合同](pit_historical_replay_contract_2026-10-22.md) 和 [第一小时多日审查](hour1_multiday_review_2026-10-22.md)。现有 point-in-time 合约已能为逐证券输入记录 source/version/first_available_at/content hash，并用 decision_id 标识决策信息集；本设计补全其缺失的全池快照身份、逐代码失败行和标签成熟证据。

## 2. 最小存储形态

采用独立的 append-only JSONL 文件集，按实验协议和 run 分区保存；不把研究台账写入当前推荐 SQLite 表。

建议目录：

    runtime/research_ledger/v1/<protocol_id>/<run_id>/
      run_manifest.jsonl
      candidates.jsonl
      outcomes.jsonl
      run_events.jsonl

每行是一个完整、自描述 JSON 对象；UTF-8、字段名固定、时间为带时区 ISO-8601 UTC。文件按 run 创建，创建后不原位编辑、不按日期/代码覆盖。只有 run_events.jsonl 可追加 run_completed、run_abandoned、run_invalidated 等控制事件；初始记录和修订均保留。

| 文件 | 粒度 | 用途 |
|---|---|---|
| run_manifest.jsonl | 每个 run 一条 | 冻结决策时间、研究池快照、协议与全部输入/输出版本的身份信息。 |
| candidates.jsonl | 每 run、证券一条 | 全研究池逐证券 roster，保留入池、排除、未知、失败准入及通过项。 |
| outcomes.jsonl | 每 run、证券、期限、评估角色一条 | 记录候选/基线结果、标签定义、成熟度、来源水位及成本版本。 |
| run_events.jsonl | 每 run、事件一条 | 以追加事件记录状态变化、放弃或纠错，不覆盖事实记录。 |

新 ledger 有独立 schema_version 和 contract_version。正式使用前须冻结 schema、哈希规范、标签口径和分析代码版本；冻结后变更需新版本/新 run。

## 3. 身份、快照和哈希

### run_id

- 每次实际执行分配随机 UUIDv7/ULID，唯一标识一次运行。它与研究问题、决策时点、模型或策略都不复用。
- 可选 retry_of_run_id 指向重试源。重试生成新的 run_id；不得用重跑覆盖旧 run。
- 用幂等键检测重复提交：protocol_hash + decision_at + feature_cutoff_at + universe_snapshot_hash + run_config_hash。同一键、同一字节内容可识别为重复；同一键但内容不同应拒绝并要求新 run 或明示修订事件。

### decision_id 与 universe_snapshot_hash

- universe_snapshot_hash 覆盖指定池定义及全 roster，包含每个证券的成员资格、当时状态、状态来源身份、有效区间和资格未知原因。排序规则固定为 exchange + code，JSON 键排序、统一小数/空值/时间格式、UTF-8、LF 换行后计算 SHA-256。
- 每证券决策 ID 建议为如下规范化身份的 SHA-256：contract_version + security_id + decision_at + feature_cutoff_at + universe_snapshot_hash + raw_input_set_hash。同一决策时点的模型和基线共享该 decision_id；模型、规则、代码和派生特征版本另行记录在 run 和 candidate 行，避免把两个模型误认为不同的市场样本。
- raw_input_set_hash 沿用现有输入哈希思路，列出每个输入的 source、source_version、first_available_at、content_sha256。另保存 feature_set_hash、evidence_set_hash 和输出概率/评分记录 hash；它们不能替代原始输入哈希。
- 清单写入后重算其哈希必须逐字节一致。缺 provider/version/hash/首次可得时间，或者首次可得时间晚于 feature cutoff，均不得作为可评估历史输入。

## 4. 最小字段

### A. run_manifest.jsonl

必需字段：

| 字段组 | 字段 |
|---|---|
| 身份 | schema_version, contract_version, run_id, retry_of_run_id, protocol_id, protocol_hash, run_status, created_at |
| 决策时钟 | decision_at, feature_cutoff_at, market_timezone, calendar_id, target_definition_version |
| 研究池 | universe_definition_id, universe_definition_version, universe_snapshot_at, universe_snapshot_hash, roster_count, eligible_count, ineligible_count, unknown_count |
| 代码和实验 | source_commit, environment_hash, model_version, model_artifact_hash, rule_version, feature_set_hash, evidence_set_hash, baseline_id, baseline_version, cost_model_version |
| 数据来源 | security_master_source/version/hash, market_data_source/version/hash, news_source/version/hash（若使用）, corporate_action_source/version/hash |
| 审计 | manifest_hash, parent_manifest_hash（若采用链式审计）, non_evaluable_reasons |

run_status 只允许 prepared、running、completed、non_evaluable、abandoned、invalidated。状态转移靠追加事件表达；manifest 原记录不改写。

### B. candidates.jsonl

每个研究池 roster 成员一条，包含失败项及 unknown 项：

| 字段组 | 字段 |
|---|---|
| 关联键 | run_id, decision_id, security_id, exchange, code, universe_snapshot_hash |
| 池成员 | pool_membership=in/out/unknown, universe_eligible=true/false/null, membership_reason_codes[], universe_rule_version |
| 点时状态 | security_state, effective_at, valid_through_at, state_first_available_at, state_source, state_source_version, state_content_sha256, tradable, execution_side, queue_fillable |
| 阶段台账 | stage_status、stage_reason_codes[]；包括池、输入、评分、资格、可执行各阶段，不得只保留最后一个原因 |
| 输入/特征 | raw_input_set_hash, feature_set_hash, evidence_set_hash, feature_cutoff_at, score_at, score_version, feature_availability_summary |
| 冻结输出 | decision_score, risk_score, direction_probabilities, rank, model_version, model_artifact_hash, rule_version, original_filter_passed, admission_eligible, admission_reason_codes[] |
| 完整性 | candidate_record_hash, record_created_at, record_source |

失败原因采用稳定机器码并可附中文说明，例如 membership_unknown、not_in_research_universe、security_state_unknown、state_not_valid_at_cutoff、input_missing_provenance、input_available_after_cutoff、feature_incomplete、score_missing、original_filter_failed、risk_gate_failed、evidence_gate_failed、not_tradable_at_entry。一条证券可有多个原因；不能用单一“被过滤”覆盖根因。

点时研究池成员与交易可行性是两个事实：暂停/涨停等状态是否仍属于研究池须由冻结规则定义；不能因为无法成交就从预测准确率分母静默删掉。策略收益可另报告可执行子集，但必须同时报全池预测指标和可执行分母。

### C. outcomes.jsonl

每个证券、期限、评估角色一条。evaluation_role 至少区分 candidate、baseline；如果基线不是按证券定义，也需引用明确的 benchmark series ID。

| 字段组 | 字段 |
|---|---|
| 关联键 | run_id, decision_id, security_id, code, horizon_trading_days, evaluation_role, baseline_id |
| 标签窗口 | target_start_at, target_end_at, maturity_at, label_definition_version, label_state |
| 成熟证明 | expected_bar_count, observed_bar_count, source_watermark_at, source_complete_through, provider, provider_version, price_data_hash, corporate_action_hash |
| 执行/价格 | entry_rule_version, entry_at, entry_price, exit_at, exit_price, tradability_state, corporate_action_treatment |
| 结果和成本 | gross_return, fee, tax, slippage, other_cost, net_return, cost_model_version, outcome_definition_version |
| 缺失说明 | missing_reason_codes[], record_hash, record_created_at |

label_state 建议为 pending、mature、no_trade、halted、limit_locked、delisted、source_incomplete、invalid。只有行情/行动数据源的完整水位证实目标窗口完整、标签可复算，才可标 mature；仅因日历已过去或拿到几根 bar 不可判成熟。退市按预先冻结的行动/回收规则标注；没有可信规则或价格时记为 delisted/source_incomplete 并保持不可评估，不得删除证券行。

## 5. 追加、纠错和避免幸存者偏差

1. 写入前先构建预期完整 roster，再对证券排序和计算 universe_snapshot_hash；不从现时可交易名单、today watchlist、前 K 排名或通过筛选列表反推历史 roster。
2. 每个 roster 成员至少写一条 candidate 行。资格未知也要写入并计入 unknown_count；不在冻结研究池的证券可由完整证券主表作为 roster 外状态审计，但须有池规则与原因，禁止用今日状态推断当时排除。
3. 资格筛选只增加 stage 状态和 reason codes，不删除台账行。展示 top-K 是读取视图；评估指标从全 ledger 左连接标签表计算，并同时报告 eligible/unknown/missing/mature/可执行各分母。
4. 相同 run 重复完全相同记录应幂等；任何字段不同都不做 upsert。出现事实纠正时追加 record_corrected 事件，引用原记录 hash、新记录 hash、纠正理由、证据和操作者/脚本版本；旧记录保留并标记被替代。历史 run 不因纠错自动重新变成盲测。
5. 预测模型和基线结果都引用相同 decision_id 和期限。对比前要求标签定义、成熟来源水位、成本版本相同；未配对、未成熟、来源不完整都要报告数量和原因。
6. 用供应商首发/系统首次可得时间保护历史输入。新闻只存发布时间不足以证明决策当时可见；现在抓到的修订历史、现任成分股名单和前复权回填也不能单独证明原始决策时点可用/可知。

## 6. 与推荐表解耦

- ledger 是研究事实账本；推荐表保持现有 schema、读写路径和用户展示语义，不承担研究分母、成熟状态或模型对照任务。
- 未来若获准接入，使用独立目录/权限/写入器和独立只读汇总程序。推荐表只可从 ledger 的投影视图读取“当前允许展示”的合格行；禁止由推荐表反向补齐 ledger，也禁止把未成熟标签写回推荐状态。
- legacy backtest_recommendation 仅以 source_type=legacy_passed_only 做一次只读导入/引用，必须附 coverage_scope=passed_only、缺失字段标记和来源报告；不得将其当全池分母，不得和新 run 合并计算准确率。
- 第一阶段可以只生成隔离的文件产物，人工核对 hash/counts；明确批准并冻结后，才评估独立研究存储。该草案不授权现在新增生产双写。

## 7. 迁移、回滚与保留策略（计划，不执行）

| 阶段 | 计划动作 | 回滚/退出 |
|---|---|---|
| 0. 当前状态 | 保持已有推荐服务、生产库和实验数据不变；维持 PIT non_evaluable。 | 无迁移，无回滚动作。 |
| 1. 隔离影子样例 | 未来仅在单独 lab、合成或授权历史源上序列化 schema fixture；输出到新目录，校验读写和 hash，不连生产源。 | 停止新 writer/reader；保留 fixture 和审计日志，标记实验 run abandoned。 |
| 2. 新研究 run 试运行 | 只有在独立数据授权、协议冻结及预注册完成后，使用新的 run_id 写隔离 ledger。不得改写或重跑旧冻结实验。 | 禁用 ledger 消费方；已有行不可删除/覆盖，追加 run_abandoned 或 run_invalidated 事件并记录原因。推荐表不变。 |
| 3. 独立验收 | 用预先锁定的验收规则核对 pool/hash、输入 cutoff、失败分母、成熟水位、候选/基线配对及未见时窗。 | 任一关键校验失败即停止该研究 run，保持 NO-GO；修订 schema/协议则提高版本并从新 run 开始。 |
| 4. 未来接入展示（单独决策） | 仅经单独审阅后建立推荐表只读投影；不做双向同步。 | 关闭投影回到现有展示路径；ledger 只读留存。 |

回滚针对新 reader/writer/投影开关，不做删除或覆盖历史研究事实。若隔离文件损坏，保留原文件及 hash，追加 invalidation 事件并重新创建新 run；不得静默修补原文件。

## 8. 合成验收用例（规格，不执行）

1. **退市幸存者**：决策时 roster 含 A、B；决策后 A 退市，B 存续。ledger 仍有 A、B 两行，pool hash 与当时 roster 一致。若 A 的退市结果没有经冻结行动规则或源确认，A 标签为 delisted/source_incomplete，不可从分母静默去掉。今日成分列表只含 B 时应与该决策快照 hash 不匹配。
2. **未来输入**：特征/资讯 first_available_at 晚于 feature_cutoff_at，A 行保留但 stage 标 rejected_future，原因稳定；预测字段不得计入可评估结果。
3. **资格未知**：历史证券状态缺失、有效期不覆盖截点或源/hash 不全时，membership/eligibility 为 unknown，不自动视为 ineligible，也不准进入 eligible 策略样本。
4. **多重门槛失败**：同时缺证据且风险超门槛的候选只记一行，但两个 reason codes 都保留；拒绝项数量聚合与逐行台账一致。
5. **标签尚未成熟**：目标期限结束时间早于当前日历但 source watermark 尚未覆盖 target_end，状态仍 pending/source_incomplete；不能用空收益当零收益或成熟标签。
6. **成熟窗口与暂停/涨跌停**：源水位已覆盖窗口但买入/卖出不可执行时，预测标签与策略收益状态分开保存；不能把不可成交证券从方向预测指标分母中删除。
7. **候选/基线不匹配**：decision_id、期限、结果定义或成本版本任一不同，配对拒绝并给原因；同一锁定键双方均成熟有效才产出净超额收益。
8. **重放幂等和纠错**：相同键、相同 hash 的重试不重复计数；相同键、内容不同拒绝覆盖；经证据纠正时追加 superseding record/event，原行仍可复原。
9. **展示截断隔离**：人为设置 UI 只展示前 K 项，ledger 评估的 roster 数、资格数、失败数和结果分母不变。
10. **盲测标记**：把已查看历史日期标为 exploratory；验收程序不得将其显示为 blind/confirmatory，也不得以其结果晋级模型。

这些是设计验收条件；当前任务没有执行测试或读取真实多日标签。性能验收仍需独立、未查看时间窗及预注册方案。

## 9. 退出与继续条件

在全池快照源、证券点时状态、输入首发时间、行动处理、交易成本与目标窗口水位未同时可验证前，研究 ledger 只能输出非评估或不完整状态；不得产生“历史通过率/准确率”结论。数据/证据缺口应逐项报告，不能通过放松资格门、只选可回填样本或扩展模型搜索来弥补。
