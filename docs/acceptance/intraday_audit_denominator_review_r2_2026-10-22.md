# 盘中快照回放审计：分母与状态独立复核（R2）

日期：2026-10-22  
范围：只读复核 `docs/research/intraday_sample_replay_audit_2026-10-22.md`、同包 manifest/CSV、预登记及既有目标时钟/成熟度规格；未改审计、未访问生产、未运行测试。

## 统计可用性判定

- **可复核的导出内描述统计：**输入文件与模型工件 hash、行数/日期/证券数、非空标签行数、导出行中 `target_at=actual_at` 和收益公式的一致性、存储 Brier 重算差、模型 argmax、概率门槛结果及产品输出状态。manifest 把 2026-10-20 的模型与先验比较明确标为 `descriptive, one viewed date; not confirmatory`（`lab_tmp/results/intraday_snapshot_audit_20261022/manifest.json:286-364`）。这些计数/算术可以描述已看过导出包，不能证明来源完整、PIT、标签已成熟、独立预测力或可交易收益。
- **确认性统计：**当前有效确认配对数为 **0**。manifest 明列单一交易日、历史结果已查看、282 行 `label_maturity=unknown_not_persisted` 且无逐目标 complete-through 证明（`:270-284,706-729`）。因此 260/220/160/40 是“有非空标签并被评分的导出行数”，不是已证明成熟或独立的样本数。审计的 NO-GO 结论与该分母证据相符。

## 风险与可验收修正（最多 3 项）

### 1. 把非空/已评分行与成熟分母分栏，避免将 260/220/160/40 误读为有效样本

- **证据：**审计 `docs/research/intraday_sample_replay_audit_2026-10-22.md:9-14,20-25,70-72` 展示每期限分数和 n；同包 manifest `:270-284` 显示 282 行成熟度全为 `unknown_not_persisted`，`:706-729` 明确 `eligible_confirmatory_paired_samples=0`。预登记 `docs/research/intraday_candidate_preregistration_2026-10-22.md:25-27` 要求只有成熟状态进入损失/准确率分母，`docs/research/intraday_b0_b1_acceptance_preregistration_addendum_2026-10-22.md:73-75` 分别定义 `N_matured`、`N_paired` 与覆盖率。
- **风险：**“样本”列可能被下游摘要拿作成熟标签分母；`target_at=actual_at`、收益公式匹配或文件存在都不能替代逐期限来源水位/成熟证明。当前审计已披露这个限制，但主表没有同时列 `N_nonnull_label`、`N_matured`、`N_paired`、`N_confirmatory`，容易在摘录时丢失语义。
- **可验收修正：**每期限表固定并列上述四个计数和成熟状态计数；无水位/首发时序证明的行计 `unknown/source_incomplete`，不得进入模型指标。当前值应显示 `N_nonnull_label=260/220/160/40`、`N_matured=0`（可证实成熟的记录数）、`N_confirmatory=0`。`outside_session`、来源不完整、`model_abstain` 分别报告，不补成零收益或预测失败。

### 2. 单日相关行与模型内先验只能作已查看的探索诊断

- **证据：**审计 `:20-25,40-44,70-72` 和 manifest `:286-364,366-...` 的性能行都只有 `2026-10-20`、20 只股票；各期限/日内锚点和重叠结果不是独立市场样本。审计说明 `prior_by_exchange` 是模型工件内固定先验而非预登记 B1（`intraday_sample_replay_audit_2026-10-22.md:18`）；预登记明确比较对象为 B0、B-MAJ、B1，且按交易日区块评估（`docs/research/intraday_b0_b1_acceptance_preregistration_addendum_2026-10-22.md:33-44,91-100`）。
- **风险：**单日 Brier/准确率可精确描述这批行，但不能估计跨日性能或置信区间；相对模型内先验的 +5m 差值不是预登记的 B-MAJ/B1 增益，也不支持总体模型改善。
- **可验收修正：**表格与摘要持续标为“已查看单日探索值”；不得把 260 行、20 只股票或 680 个不同期限结果当独立日样本。确认性结论需在预先冻结且未查看的 60 个有效交易日上按日分块，并只与同一成熟、同一 decision/horizon/target definition 的 B-MAJ/B1 配对比较；60 日门槛来自预登记，不是充分统计保证。

### 3. 区分 argmax 影子覆盖、正式方向弃权与点预测缺失

- **证据：**审计 `:27-38,44` 明示 `argmax` 非中性覆盖是 shadow 诊断，正式方向覆盖为 `0/680`，全部输出 `uncertain`；当前所有点预测 `point_available=false`。审计也说明没有逐行 `abstain_reason`，原因是依据存储概率、固定 cutoff、方向批准开关和代码事后推断（`:38`）；manifest `:349-359` 分列 shadow 与 official coverage。
- **风险：**若摘要只取 85.77% 等 argmax 非中性覆盖或其命中数，可能误报成产品已发出方向；同样，弃权覆盖不能当成方向准确率，缺点预测时 MAE 与零变化基准不适用。事后从规则推断原因也无法证明每条运行时决策实际经过了哪项门控。
- **可验收修正：**每个 `decision_id × horizon` 在预测时固化 `argmax_class`、正式 `output_class`、`output_state`、`abstain_reason`、门槛/批准版本及 point availability。报表分别给出预测机会数、概率可评分数、正式非弃权数、shadow argmax 覆盖和点预测可用数；当前应保留正式方向覆盖 `0/680`、点预测可评分数 `0`，shadow 指标只作探索说明，不计算正式方向命中率或 MAE。

## 结论

审计对“有标签的已查看样本上的算术结果”有足够描述性证据，但没有可用于确认性预测率/研判率的成熟独立分母。单日分数与弃权诊断应继续保留为探索记录；不得据此晋级模型、校准阈值或宣称方向有效。
