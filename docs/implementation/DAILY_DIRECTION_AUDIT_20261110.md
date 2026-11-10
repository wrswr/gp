# 日线方向完整槽位审计（dev 主目录）

## 目的

`analysis/daily_direction_audit.py` 为已有归档日线预测增加只读审计层。它与原有
`build_direction_diagnostics()` 并列输出：原诊断继续只总结已评分的
`(predicted, actual)` 对；新审计保留每个请求槽位，单独记录标签成熟度、预测
可用/弃权/不可用、成熟真值覆盖和有效配对覆盖。

## 调用链与边界

`evaluate_account_archive()` → 每个 horizon 构造归档槽位行 →
`build_direction_audit()` → `direction_audit`。输入仅来自已持久化的 snapshot/label，
不联网、不重新训练、不填补缺失，不改变 MAE、原方向准确率、正式评分、推荐或交易链路。

## 口径

- `requested_slots` 是本次归档窗口的请求分母，不能被成熟度或预测状态缩小。
- `mature_truth_slots` 只统计标签状态为 `mature/matured` 且实际收益可解析的槽位。
- `paired_direction_slots` 只统计成熟真值和可解析预测方向同时存在的槽位；零收益保留为
  `flat`，不进入双侧反向率分母。
- `unpaired_reason_counts` 分开保留 `label_unmatured`、`label_missing`、
  `mature_truth_unusable`、`forecast_abstain`、`forecast_unavailable` 等原因。
- 非 mapping 槽位也保留在 `requested_slots` 分母并计入 `invalid_slot`，不会因输入清洗被静默丢弃。
- `reverse_side_counts` 仅统计 `up_to_down` 与 `down_to_up`；`effect_status` 固定为
  `not_confirmed`，没有成熟多股独立样本时不能宣称准确率或收益提升。

## 静态/合成证据

本轮仅做 Python AST 检查和内存合成分支核验；完整 pytest、真实供应商/模型请求、历史
成熟标签回放和正式发布仍待统一冻结验收。
