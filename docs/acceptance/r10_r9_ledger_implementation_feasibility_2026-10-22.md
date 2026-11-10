# R10 R9 四账本实现可行性与阻塞审查

日期：2026-10-22（Asia/Shanghai）  
范围：只检查 E:\\lumo-trade-lab-20261022 隔离副本；只新增本报告。  
结论：已有可复用组件，但现有写入器尚不能端到端满足 R9 四账本。预测输出、部分哈希/PIT 校验、标签成熟状态和隔离 JSONL writer 有基础；严格 forecast cutoff、逐特征来源快照、完整点时证券池、物理隔离且不可变的成熟标签账本仍需隔离改造。供应商授权和真实 PIT 数据仍是阻塞。本轮未连接源、未下载、未创建捕获、未运行预测或回测。

## 1. 审查范围

- R9 schema：docs/acceptance/r9_four_ledger_schema_and_field_source_matrix_2026-10-22.md。
- R7 合同：docs/acceptance/r7_intraday_pit_capture_contract_2026-10-22.md 与 r7_intraday_source_rights_and_manifest_2026-10-22.md。
- analysis/point_in_time_contract.py：纯函数时间窗、decision context、输入集 hash、输入可得性和证券状态检查。
- lab_tmp/r8_pit_validator/admission.py：纯函数 admit_decision、mature_label、classify_pair；R8 测试报告记载已有合成验收通过，本轮未重跑。
- webui/services/intraday_prediction_service.py、webui/services/intraday_forecast_journal.py 和 data_store/schema.py：当前盘中预测/标签保存路径。
- lab_tmp/multiday_decision_ledger_r5.py：带 lab root guard 的追加 JSONL roster/outcome writer。
- docs/research/today_forecast_eval_coverage_audit_2026-10-22.md：当前隔离导出包没有今日预测记录；不能据此推断生产是否产生记录。

## 2. 逐域映射到现有 writer

| R9 字段域 | 可复用实现 | 现有缺口与判断 | 所需隔离改造 |
|---|---|---|---|
| A 预测身份、证券、交易日、锚点、输出、模型版本、created_at | data_store/schema.py 的 intraday_forecast_snapshot 有 trade_date/code/anchor_bar_at/as_of/anchor_price/direction/predictions_json/model_version/created_at；intraday_forecast_journal.save_snapshot 保存首条快照并校验概率格式。 | 部分可行。无独立 prediction_id/observation_key、decision_cutoff_at、feature_cutoff_at；created_at 是保存时钟，但 writer 不强制 forecast_created_at < decision_cutoff_at；多期限挤在 predictions_json，非每预测期限一行。 | 隔离 schema 增加 cutoff 和决策字段，严格比较实际 writer clock；拆期限记录并冻结 observation_key/model/input/universe hashes；保留弃权与失败，不覆盖旧预测。 |
| A 预测输入和模型 hash | 预测表有 input_sha256、feature_sha256、model_sha256；intraday_prediction_service._feature_vector/_audit_bars 可生成摘要。 | 部分可行。摘要不是逐特征来源/版本、first_available_at、received_at、revision 或原始行证据；无 universe_snapshot_id/hash。 | 新建不可变输入快照和证券池引用，hash 覆盖模型实际读取的行/字节清单；保留旧摘要仅作兼容。 |
| B 输入：特征值、来源版本、双时钟、水位 | intraday_prediction_sample 保存 features_json、data_source、received_at、输入/特征/模型 hash、observed/complete_through、watermark_state/evidence；R8 与 analysis/point_in_time_contract.py 可检查一部分来源、时间、hash和状态。 | 不能确认性准入。缺逐特征 provider/product/API/schema/server version、first_available_at、revision chain、raw payload/row hash。received_at 是包级，采集路径可有本地时钟 fallback；R8 只是纯函数，不持久化输入。 | adapter 在实际接收时记录逐行源版本、首次可得证据、真实系统收件日志、修订链和原始 hash；缺字段显式 not_evaluable。 |
| C 点时证券池 | lab_tmp/multiday_decision_ledger_r5.py 可冻结传入 roster、排序并 hash，重复代码标 unknown，追加保存。analysis.point_in_time_contract.assess_security_state 可验证状态元数据。 | 阻塞。R5 只是调用方候选 roster，明确 source_hash=null、first_available=null、coverage=candidate_pool_only_full_market_unknown；没有完整沪深历史证券池、上市/退市/ST/停牌状态和点时交易日历。 | 获准引入历史主表、状态、日历和冻结 policy；逐只保存全体母体的 eligible/excluded/not_evaluable 行，重建 universe hash。当前股票池不能回填历史。 |
| D 成熟标签 | intraday_prediction_service._label_mature_samples 可生成标签状态和水位字段；R8 mature_label 可做合成状态机；intraday_forecast_journal.review_day 可复核后续行情。 | 可计算但隔离不合格。intraday_prediction_sample 同表存 features_json 与 labels_json，成熟时 UPDATE 原行；不是独立、不可变标签 ledger。labeled_at/status_updated_at 是写入时间，不自动证明逐期限水位成熟。 | 增加独立 label ledger 和 writer，逐期限记录 target refs、来源双时钟、水位、maturity_at、reason 和 hash；修订追加版本，禁止回写 forecast/input。 |
| 通用 hash、拒绝状态、总体分母 | R8 返回 reason_codes/audit_events；R5 使用 lab root guard、追加 JSONL 和 canonical JSON SHA-256。 | 部分可复用，未形成四账本写入闭环。R8 不持久化、不做 writer 隔离；R5 不证明行情来源 PIT；hash 不能证明授权。 | 四个隔离 writer + 只读审计 join；过滤前保存每个机会；引用许可 manifest 并由审批人独立核验。 |

## 3. 关键控制可落地性

| 控制 | 静态检查 | 结论 |
|---|---|---|
| forecast_created_at < decision_cutoff_at | 现有 created_at 可记实际保存时间，但没有 cutoff 持久字段/比较。 | 需改造 writer；严格小于，等于/晚于拒绝。时间精度无法证明时 not_evaluable；不能回补伪造。 |
| 输入快照 hash 与 PIT | 现有只有来源摘要 hash 和部分收件/完整水位；R8 校验规则可复用。 | 部分可行，逐行来源、available/received、revision 和 raw hashes 需新 adapter；不可从历史回补重建。 |
| 完整点时证券池 | R5 仅保存调用方给的 roster，明确全市场覆盖未知。 | 当前不可行；缺获准历史证券主表、状态、日历及完整母体。 |
| 标签物理隔离 | 预测和标签目前共享 intraday_prediction_sample；标签会 UPDATE 原记录，预测快照还留 evaluation_json。 | 不满足 R9；需要独立存储权限。预测/特征 reader 不得访问标签路径。 |
| fail-closed / 原因留存 | R8 有纯函数规则；R5 可留 roster。 | 规则可复用，但写入前的整体接线和所有机会的持久化未实现，本轮未验证。 |
| 前瞻生成 | 服务具备预测、行情收取和标签更新代码路径。 | 有条件技术可行，不表示获准采集。先解决权利、双时钟、修订/水位、点时证券池、标签隔离；本文没有启动捕获。 |

## 4. 隔离实现边界

建议在实验室单独命名空间实现，不改现有应用表：forecasts 只追加预测；inputs 保存实际输入及来源证据；universe 保存完整母体及排除原因；labels 由独立 writer 写入独立数据库/文件。预测服务账号不能读 labels；evaluator 只读四本账本，按 observation_key/target/label version join，并把评分写到独立 artifact。单纯在共享 SQLite 表加列不等于物理隔离。

这只是落地建议，当前代码尚未创建该命名空间或访问控制。本轮没有创建账本或 fixture。

## 5. 阻塞和需任命的责任角色

R7 integrated review 记载相关角色未任命。需项目方明确具体主体/姓名；下列角色建议不构成批准：

1. 权利审批人/实际 licensee：核验供应商、产品、账号、读取/留存/研究/训练/展示等逐用途书面许可。
2. 来源 adapter 负责人：提供产品版本的时间语义、首次可得、修订/撤回、完整水位证据。
3. 采集与数据台账负责人：真实 received_at、原始/逐行 hash、append-only 输入和证券池 writer。
4. 证券池负责人：沪深历史证券主表、状态、日历、全体母体和冻结规则。
5. 研究/标签负责人：目标定义、期限成熟、缺失分类和标签写入隔离。
6. 独立数据准入复核人：审核权利与 PIT manifest 并 fail-closed 放行或拒绝。
7. 评估负责人：冻结四账本后重建完整分母；预测效果实验另行批准。

## 6. 门槛、结论与执行记录

落地顺序：先任命责任人/核实书面权利，再确定 cutoff 和来源时间语义；只在隔离目录实现四 append-only ledger 与访问边界；用合成数据检查严格 cutoff、hash、防标签泄漏、总体重建和成熟状态；独立审查后再讨论数据接入。现存组件部分可复用，但 R9 关键门尚未全部打通。准确率无新增证据，不声称变准。

- 新增文件：docs/acceptance/r10_r9_ledger_implementation_feasibility_2026-10-22.md
- 应用代码/数据库/模型/运行数据：无修改。
- 测试、预测、回测、联网、抓取：本轮均未运行。
- 检查命令：PowerShell 在隔离目录执行 rg 与 Get-Content 静态检索/阅读；没有执行导入或调用被检查模块。
- 进程数与精确耗时：未单独计量，记未测；没有后台/并行模型任务。
- Git diff：隔离副本无 .git 仓库，无法提供 git diff/status。
- 阻塞：数据权利、逐行双时钟/版本/完整水位、完整历史点时证券池、独立标签存储及责任人仍未具备。
