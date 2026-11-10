# W5 研究 raw-score 候选快照任务卡（2026-11-11）

## 目标与边界

把 M0/M1 研究 assembler 的结果封装为现有 `forecast_snapshot` 合同下的不可变候选快照；只保存原始分数和证据，不产生概率、方向或正式评分。

## 输出合同

- `output_status=abstain`、`direction=unknown`、`calibration_status=uncalibrated`，`probability=null` 固定不变。
- `metadata.candidate_forecasts` 保存 `raw_score`、candidate model snapshot id、输入/特征/检索/代码 manifest 哈希；完整 artifact hash 可由现有 `forecast_snapshot_artifact_error` 重放。
- `formal_chain_touched=false`、`research_only=true`；同一请求和相同输入生成同一 `snapshot_id`，不覆盖历史记录。
- 非有限分数、缺输入引用、缺/坏 pipeline manifest、坏代码哈希或缺模型快照 ID 返回 `unavailable`，不生成部分快照。

## 验收

- `tests/test_raw_score_snapshot.py`：3 passed / 0 failed。
- 覆盖不可变方向less快照、重复请求身份一致、非有限分数与代码 manifest 哈希失败关闭。
- 未联网、未调用真实供应商/模型、未启动服务；不代表校准、成熟标签、效果或生产发布通过。

## 文件所有权

- 代码：`analysis/research/raw_score_snapshot.py`
- 测试：`tests/test_raw_score_snapshot.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改正式 forecast route、评分、推荐、交易或模型门禁。

## 文件 SHA-256

- `analysis/research/raw_score_snapshot.py`: `6DD517226CAEC460D0473829B5A5EA5B5F8D267194D7F7D5452E87FB8CA17C39`
- `tests/test_raw_score_snapshot.py`: `B1F2196B458C0DD142F102291A8ADF3C6E9D632950BA1001B165A83FDF65377D`
