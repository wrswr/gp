# R1 多日全池台账：lab 实现、迁移与回滚规格（暂不实施）

日期：2026-10-22  
状态：设计交付；未改源码、数据库、阈值或总体报告，未运行测试，未访问生产。

## 1. 用途和边界

本规格把[全池不可变台账最小设计](multiday_decision_full_pool_ledger_design_2026-10-22.md)推进成可供后续隔离实现的文件接口、版本规则、迁移/回滚检查表和合成验收案例。实施仍须按 10 轮计划中 R5/R6/R7 分阶段安排；本文不启动那些阶段。

账本必须回答：决策时完整研究池包含哪些证券；每只证券在哪个阶段通过、拒绝或未知；使用了哪个时点可得的数据版本；哪些目标标签已成熟；候选和冻结基线能否在相同证券、决策时点、期限、标签定义及成本版本上比较。任何来源覆盖不足或输入缺失的 run 都必须标记为 non_evaluable/incomplete，不能用当前股票池或推荐榜补历史事实。

## 2. 隔离 lab 文件布局及写入语义

目标目录仅在 E:\lumo-trade-lab-20261022 下，例如：

    runtime/research_ledger/v1/protocols/<protocol_id>/protocol_manifest.json
    runtime/research_ledger/v1/runs/<run_id>/manifest.json
    runtime/research_ledger/v1/runs/<run_id>/universe_roster.jsonl
    runtime/research_ledger/v1/runs/<run_id>/candidate_decisions.jsonl
    runtime/research_ledger/v1/runs/<run_id>/outcomes/<asof_utc>/<chunk_id>.jsonl
    runtime/research_ledger/v1/runs/<run_id>/events/<chunk_id>.jsonl
    runtime/research_ledger/v1/runs/<run_id>/checksums.json

实际命名可以调整，但必须保持实体粒度和不可覆盖语义。JSONL 每行是完整、自描述 JSON；UTF-8，字段名固定，时间为带时区 UTC ISO-8601。按文件 chunk 保存。单写者串行运行；先写 staging 临时文件，完成后 flush/fsync、逐行校验 schema 和 SHA-256，再原子 rename 为正式 chunk。reader 只纳入 checksums 登记且 hash、行数均匹配的文件。未完成的临时文件、半行、未知 schema 和 hash mismatch 一律不计入评估分母，且须生成可见错误原因。

正式文件创建后不可原位修改或按日期/证券 upsert。后续标签更新写入新 outcome chunk；运行状态、修订、作废和纠错写入新 event，不覆盖源行。目录、配置、日志、SQLite 路径解析必须在未来实现中证明只指向 lab，且与生产目录和冻结运行隔离。

## 3. run_id、decision_id 和版本

| 标识 | 定义 | 约束 |
|---|---|---|
| run_id | 随机 UUIDv7/ULID，标识一次冻结协议执行，包含候选模型臂、冻结基线臂和所有逐证券清单。 | 重跑/重试必须新建。用 retry_of_run_id 关联前次，不复用或覆盖。 |
| decision_id | 单证券决策信息集哈希，覆盖 contract_version、security_id、decision_at、feature_cutoff_at、universe_snapshot_hash、raw_input_set_hash。 | 候选与基线在完全相同决策信息集上共用；池、截点或输入改变则 ID 改变。 |
| variant_id | 候选、基线或其它预注册实验臂身份。 | 绑定模型/规则/artifact/version；不能替代 decision_id。 |
| paired_group_id | 一次预注册对比中共同使用的样本与标签窗口身份。 | 只用于分组，逐行配对仍校验 decision_id 和标签/成本版本。 |
| record_id/hash | 单行或 chunk 的唯一内容身份。 | 内容相同可幂等识别；内容不同不得静默覆盖。 |

同一日期、证券代码或参数名称不能视为同一 run。重复提交的幂等键可由 protocol_hash、decision_at、feature_cutoff_at、universe_snapshot_hash 和 run_config_hash 组成；键相同且内容相同可返回重复提交，内容不同必须拒绝或作为有证据的修订记录。修订保留旧 hash 与新 hash、原因、来源证据 hash 和产生程序版本。

哈希计算前规范化证券/交易所、时区、空值、小数精度、JSON 键顺序、LF 换行和 UTF-8 编码。universe_snapshot_hash 覆盖池规则与完整 roster；raw_input_set_hash 覆盖每个原始输入的 source、source_version、first_available_at、content_sha256。另行保存 feature_set_hash、evidence_set_hash、model_artifact_hash、protocol_hash 和结果行 hash；字符串版本号不能代替内容 hash。

## 4. 文件字段和状态机

### 4.1 Manifest：每 run 一份冻结清单

必需字段分组：

- 身份/协议：schema_version、contract_version、run_id、paired_group_id、retry_of_run_id、protocol_id、protocol_hash、created_at、source_commit、environment_hash。
- 时间：decision_at、feature_cutoff_at、market_timezone、calendar_id、target_definition_version。
- 全池：universe_definition_id/version、universe_snapshot_at/hash、universe_source/version/hash、coverage_watermark、expected_roster_count、observed_roster_count、eligible_count、ineligible_count、unknown_count。
- 实验臂：candidate variant/model/rule/artifact hash；冻结 baseline_id/version；feature_set_hash、evidence_set_hash、cost_model_version。
- 来源：证券主表、市场行情、公司行动及所用资讯/财报源的 provider/version/hash/first_available_at。
- 完整性：roster/candidate/outcome chunk 的相对路径、hash、字节数、行数；non_evaluable_reason_codes。

manifest 文件 finalized 后不改写。状态通过事件折叠得到：prepared、running、completed、non_evaluable、abandoned、invalidated。非法转移拒绝并记审计错误。non_evaluable 表示证据不足，不表示预测失败。

### 4.2 Roster 与 candidate：完整分母逐证券留痕

universe_roster.jsonl 必须由决策时有效的历史证券主表/冻结研究池生成，不能从今日 watchlist、当前行情云图、当前在市证券、top-K 或通过筛选列表反推。它应当证明历史覆盖范围：provider/version、历史区间覆盖、同步水位、expected 与 observed 计数。若历史证券主表不含退市证券或范围不完整，run 必须停止于 incomplete/non_evaluable。

roster 每行至少包含 run_id、security_id、exchange、code、研究池定义版本、pool_membership（in/out/unknown）、membership 有效时间、证券状态、状态来源/版本/hash/first_available_at、universe_eligible（true/false/null）、reason_codes[]、可交易状态、record_hash。对完整证券主表中有记录但不属研究池的 out 项可保留排除原因；如果无法枚举 out 项，必须明示覆盖范围和未知数，不能声称“全市场全池”。

candidate_decisions.jsonl 对冻结研究池中每个 in 或 unknown 证券至少一条，不因失败而删除。即使要求审计 out 项，也保存相应状态行。逐行记录：
- 关联键：run_id、decision_id、variant_id、security_id、code。
- 点时池资格：pool_membership、universe_eligible、membership_reason_codes、security_state 和有效区间。
- 数据：feature_cutoff_at、raw_input_set_hash、feature_set_hash、evidence_set_hash、availability_summary。
- 处理阶段：roster、input、feature/evidence、scoring、original_filter、admission、execution 的 stage_status 和 stage_reason_codes[]。
- 输出：decision_score、risk_score、direction_probabilities（适用时）、coverage、rank、score/model/rule/artifact 版本、原筛选状态、admission_eligible、tradable。
- 完整性：candidate_record_hash、record_created_at、source reference。

至少用稳定原因码区分 membership_unknown、universe_source_incomplete、not_in_research_universe、security_state_unknown、state_not_valid_at_cutoff、input_missing_provenance、input_available_after_cutoff、feature_incomplete、evidence_incomplete、score_missing、original_filter_failed、risk_gate_failed、admission_gate_failed、execution_unknown、not_tradable_at_entry。每行允许多种原因，汇总另给互斥的首个失败阶段计数与非互斥原因计数。

### 4.3 标签和可执行状态分开

outcomes.jsonl 粒度为 run_id + decision_id + security_id + horizon + variant/evaluation_role + outcome_revision。记录 target_start/end、目标定义版本、maturity_at、expected/observed bar 数、source_watermark/source_complete_through、行情 provider/version/hash、公司行动 hash、入场/退出规则、价格、gross return、费用/税/滑点/其他成本、net_return、cost_model_version、outcome_definition_version、missing_reason_codes[]。

标签成熟和能否成交是两个正交状态：

| 维度 | 状态 | 意义 |
|---|---|---|
| label_state | pending / mature / source_incomplete / invalid | 结果标签是否由版本化、完整且达到目标末端的数据源复算。 |
| execution_state | executable / no_trade / halted / limit_locked / delisted / unknown | 冻结策略的订单是否可执行；只影响策略收益解释，不决定方向标签是否保留。 |

只有来源完整水位覆盖 target_end，所需 bar/交易日和公司行动资料齐全，标签可复算时才可为 mature。仅因目标日已经过去或获取到部分价格不得算成熟。没有明确退市/公司行动规则时，证券行保留，标签标 source_incomplete，执行状态标 delisted 或 unknown，不能静默删掉。

### 4.4 分母派生规则

完整 roster 是研究池覆盖的分母；未知资格、源缺口、模型无分数、标签未成熟都必须单独计数。方向/概率指标只能在预注册定义的有效预测与成熟标签交集中计算，同时报告覆盖率及其相对完整池的数量。被资格门拒绝但仍有预测和成熟标签的行不能从方向分母删除。策略净收益另使用冻结交易规则得到的可执行分母，并报告未成交、拒绝、unknown、成本和未配对数。

所有分母可从逐证券行重算。top-K、推荐榜展示、去重、gate fail 和标签可得性不得重写全池 roster；不得将“已回填收益的行”当完整评估分母。

## 5. lab 迁移、回滚与分阶段闸门

| 阶段 | lab 后续计划 | 验收闸门 | 回滚 |
|---|---|---|---|
| 0 保持现状 | 推荐表/生产库不变；PIT 缺历史源仍 non_evaluable。 | 无生产访问、无旧数据改写。 | 不涉及。 |
| 1 R5 规格和合成 fixture | 冻结 schema、枚举、哈希规范、状态转移和分母公式；只用合成样例写入专用 lab 目录。 | reader 可从 chunk 与 hash 重算行数、阶段计数及状态；全部路径解析位于 lab。 | 关闭 fixture reader/writer，保留样例和日志并追加 abandoned 事件。 |
| 2 R6 最小 lab 补丁（后续轮次） | 仅写全 roster、通过/拒绝/未知行；不触达生产推荐服务。 | 每只证券一行，top-K 不截断，汇总数与明细相等。 | 禁用补丁开关；旧展示路径恢复；保留失败 run，不反向迁移。 |
| 3 R7 标签接入（后续轮次） | 只接获授权的历史包，分批写版本化 outcomes；严格验证成熟水位和同决策 ID/期限配对。 | pending/source_incomplete/mature 可区分；基线同键配对；成本和公司行动版本固定。 | 禁用 outcome reader；已写 chunk 保留并标 invalidated/abandoned；不生成收益结论。 |
| 4 独立验收 | 用事先锁定的未查看时间段与协议做样本外验收。 | 全池覆盖、分母、缺失原因、未匹配数和成本后效用通过预注册门槛。 | 任何契约失败保持 NO-GO；修订后升 schema/protocol 版本并使用新 run_id。 |
| 5 推荐展示投影（另行决策） | 可选建立从已验收 ledger 到推荐 UI 的单向只读投影。 | 另行评审/批准，不能由本规格自动触发。 | 关闭投影回到当前展示逻辑；ledger 保留只读。 |

迁移不把旧推荐表批量“升级”为全池账本。历史推荐只能作为 source_type=legacy_passed_only 的只读来源，并明确 coverage_scope=passed_only；不得补造拒绝或未知证券，也不得与新 run 合并估算全池通过率。新 writer、reader、投影均用独立开关和目录；任何新路径无法证明不连接生产库时停止。

故障恢复规则：
- 部分写入 tmp：reader 忽略；隔离文件，记录 incomplete event，新 chunk_id 重写，不覆盖已 finalize 数据。
- hash/行数/schema 不符：run 置 invalidated 或 non_evaluable，逐项列出损坏块；不做静默修复。
- source correction：追加新 outcome revision 和 correction event，含旧/新 hash、理由、证据及程序版本；旧标签继续可查。
- 试运行失败：关闭新 reader/writer 回到当前只读行为；不删账本、不迁移到推荐表、不改冻结 run。
- 文件清理只可针对已确认隔离的临时合成目录；R1 不执行清理或删除。

## 6. 合成验收矩阵（规格，不执行）

| 案例 | 输入 | 必须满足 |
|---|---|---|
| 退市幸存者 | 决策 roster 有 A、B；之后 A 退市，今天名单只有 B。 | A、B 两行仍在全池账本；现时名单 hash 不匹配历史 pool hash；无可信退市规则时 A 标签不可评估但不消失。 |
| 通过/拒绝/未知 | A 通过，B 原筛选拒绝，C 资格未知，D 同时证据不足和风险超门槛。 | 四行均留存；roster count=4；资格/首要失败阶段和未知数可重算；D 保留两项失败原因。 |
| 输入晚于 cutoff | 一条资讯 first_available_at 晚于 feature_cutoff_at。 | 对应证券保留且标 input_available_after_cutoff；该条输入不能进入有效历史评分。 |
| 源池不完整 | provider 预期覆盖 100 只证券，提供 98 行或缺退市历史。 | run 为 incomplete/non_evaluable；不得由当前池补两行后宣称完整。 |
| 标签未成熟 | target_end 已过，但 source watermark 未覆盖，或缺必需 bar。 | label_state=pending/source_incomplete；收益保持空值而非 0，不计成熟分母。 |
| 标签成熟但不可成交 | 完整价格和公司行动已可复算，买入日停牌或封板且无可成交证据。 | label_state=mature；execution_state=halted/limit_locked；预测质量分母保留，策略净收益不伪造。 |
| 配对失败 | 候选与基线一对同键同版本，另一对成本版本不同。 | 只允许同 decision_id/证券/期限/标签定义/成本版本且均 mature 的一对；另一条保留并报 unmatched reason。 |
| 幂等和冲突 | 相同 chunk 重放；同一逻辑键出现不同内容。 | 相同 hash 不重复计数；不同 hash 不覆盖，需新 revision/event 或拒绝。 |
| 部分文件 | staging 中有截断 JSONL 行且无 checksum 登记。 | reader 不读入；run 不能 completed；错误和缺失数可见。 |
| top-K 截断 | 100 个 roster，展示 view 仅展示前 10。 | UI 展示数可为 10；研究 pool、通过/拒绝/未知、标签成熟分母保持 100 及各自状态数。 |
| 已查看历史 | fixture 标记结果已被探索者查看。 | 验收输出只能是 exploratory，拒绝 blind/confirmatory 标记和晋级动作。 |

## 7. 相对原设计的修改点

| 原最小设计 | 本 R1 规格的变化 |
|---|---|
| 四种 JSONL/JSON 文件按 run 记录。 | 明确文件目录、不可变 chunk、staging/fsync/atomic rename、校验清单、单写者和崩溃恢复。 |
| run_id 为 UUIDv7/ULID；decision_id 包含池与输入 hash。 | 区分 run_id、decision_id、variant_id、paired_group_id 和 record_id；定义重试新 run、候选与基线同决策 ID、冲突不得 upsert。 |
| candidates 保留通过/拒绝/未知和原因。 | 增加完整池覆盖证明、expected/observed roster 数、逐阶段台账与分母公式；明确无历史主表时必须 incomplete。 |
| outcome 有 pending/mature/no-trade/停牌等状态。 | 把 label_state 与 execution_state 分开，防止不可成交状态被当未成熟或从预测分母删除。 |
| 迁移分阶段、可关闭 reader/writer。 | 加入 R5/R6/R7 对应闸门、legacy pass-only adapter、writer 故障与 hash/schema 错误处理、保留修订历史的恢复方案。 |
| 原设计列有若干合成验收思路。 | 细化成 11 个有输入与断言的合成矩阵，覆盖全分母、失败原因、成熟度、配对、幂等和 UI 截断。 |

## 8. R1 风险

本次只完成 10 轮计划中“一线2”负责的台账 lab 规格与合成验收设计。R1 总体仍依赖其他被分配任务的报告和兼容性回归结果；本文没有检查或替代它们。最大数据风险是没有可证明完整的点时证券主表、首次可得时间、历史行情完整水位和退市/公司行动来源。合成合同即使未来通过，也只能证明数据结构/校验逻辑，不能证明真实多日预测率或研判率；这些来源未补齐前应维持历史表现和正式推荐 NO-GO。
