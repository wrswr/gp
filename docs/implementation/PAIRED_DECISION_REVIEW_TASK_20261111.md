# W8 配对研究决策评审合同（2026-11-11）

## 目标与边界

将 W2-W7 的研究证据汇总成 `pass`、`fail` 或 `insufficient`，并显式保留数据、样本、覆盖、统计审查、市场状态和业务效应门槛。该模块只生成研究决策信封，不自动更新生产因子权重、正式评分、推荐、概率或交易链路。

## 合同

- `protocol_status`、`data_status`、`sample_status`、`descriptive_status`、`inference_status`、`business_status` 必须属于方案规定枚举；非法枚举或分母越界返回 `fail`。
- 真实成熟标签 `mature_n` 为 0、数据不是 `ready`、配对样本未完成、覆盖率低于预注册下限、统计审查未批准、业务效应证据缺失、模型增量/市场状态拆分缺失或决策签名缺失，结果只能为 `insufficient`。
- 明确的统计推断失败或业务门失败返回 `fail`，不把失败伪装成缺数据。
- 只有所有门槛和签名证据齐全才返回 `pass`；即使 `pass`，`production_status` 仍为 `research_only` 且 `production_update_allowed=false`。
- 输出携带请求、配对、成熟分母、覆盖率、原因码、证据对象和决定哈希；不写任何正式模型状态。

## 验收

- `tests/test_paired_decision_review.py`：3 passed / 0 failed。
- 覆盖成熟标签/独立审查缺失的 `insufficient`、全门槛且有签名的 `pass`、明确推断失败的 `fail`。
- 仅使用合成研究状态；未联网、未启动服务、未调用真实供应商/模型。

## 文件所有权

- 代码：`analysis/research/paired_decision_review.py`
- 测试：`tests/test_paired_decision_review.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改生产因子注册表、正式评分/推荐/交易路由。

## 文件 SHA-256

- `analysis/research/paired_decision_review.py`: `F9355EB5131275442C950CDD7F2FCC987569EE920CBC44B998834AF8AFDD94F7`
- `tests/test_paired_decision_review.py`: `FBAFE6F1B3412B1769AB459CD8A20E6A44FA84B3A67D9F19764D1ABBEBBDB34C`
- 本任务卡自身不在自身内容中嵌入哈希；由进度台账记录其 SHA-256。
