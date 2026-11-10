# W5 配对概率研究 evaluator 任务卡（2026-11-11）

## 目标与边界

从两侧已验证的 raw-score candidate snapshot 和同一成熟标签，生成仅研究描述性的 M0/M1 Brier/LogLoss/方向次指标；不把 `p_eval` 写入 forecast snapshot，不称校准概率，不改正式路由。

## 关键合同

- 只有 snapshot ledger 身份、payload hash、artifact manifest、instrument/anchor、candidate raw score 和共同 roster hash 均通过时，行才进入配对分数。
- 只在成熟、非平盘标签上计算主 Brier；平盘、未成熟、缺失和 roster/hash 不一致分别计入分母与原因，不填零、不替换。
- `p_eval=sigmoid(raw_score)` 只存在 evaluator 报告；`evaluation_record.metadata.probability_status=uncalibrated_evaluation_only`，`production_status=research_only`。
- 结果按 anchor 保存 canonical paired rowset hash；无可评分配对行返回 `not_evaluable`，有可评分行仍为 `descriptive_only`，不提供统计显著性或置信界限。
- `evaluation_record.metadata` 额外保留 paired manifest、trial spec、universe roster、method versions、按锚点 rowset hash 和完整 denominator；研究 API 只读返回该记录，默认不持久化。

## 验收

- `tests/test_paired_probability_evaluator.py`：3 passed / 0 failed。
- 覆盖描述性 delta Brier、概率不落 snapshot、roster/未成熟标签排除、损坏 snapshot ledger 拒绝。
- 未联网、未调用真实供应商/模型、未启动服务；成熟标签、独立统计审查和效果门禁仍 `pending/unknown`。

## 文件所有权

- 代码：`analysis/research/paired_probability_evaluator.py`
- 测试：`tests/test_paired_probability_evaluator.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改既有 `research/knowledge_graph/evaluation.py` 或正式 evaluate 路由。

## 文件 SHA-256

- `analysis/research/paired_probability_evaluator.py`: `598F93B952C9C3D60B4C3554DCC5D1ABB4C35D4ED260CD2C54D314B595FEB02D`
- `tests/test_paired_probability_evaluator.py`: `B453327907301346B6C125EED22C72F4527E1628BDC27F7A7AF440621DB2814F`
