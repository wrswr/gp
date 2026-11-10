# 因子关系诊断补充（dev）

`diagnose_factors()` 现在按 `horizon_sessions` 输出 `factor_relationships_by_horizon`，用 Pearson 与 Spearman 排名相关描述同一预测期限内因子之间的线性共变、单调关系和信息重叠。

每一对因子都保留：请求槽位、两因子同时有效的配对槽位、未知槽位、覆盖率、Pearson 相关系数和状态。样本不足或任一侧常量时返回 `unknown`；不以零填充缺失，也不把关系诊断直接转成权重。

该结果的边界是 `metric_scope=descriptive_only`：它只能作为后续去冗余、交互项和权重稳定性研究的输入，不能单独证明因子有效、不能改变 70/20/10、正式推荐或量化交易链路。
