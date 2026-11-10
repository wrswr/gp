# D/H05 行业广度数据探针（dev）

本增量只实现 H05 的研究诊断，不进入正式研判评分、推荐或交易链路。

## 调用链

`冻结的点时行业成员/三日结果行` →
`analysis.industry_breadth_diagnostics.build_industry_breadth_diagnostic()` →
`status / 分母 / 广度观测 / unknown 原因`

函数是纯本地计算，不访问网络、不读取当前行业成员、不写数据库。目标股票先从成员池排除；重复代码、无效代码和非点时成员不会被悄悄纳入有效分母。

## 输入门槛

每行必须提供：

- `code` 或 `instrument`：六位股票代码；
- `snapshot_as_of`/`member_as_of`：必须与锚点日期一致；
- `source_contract_verified=true`；
- `calendar_sha256`，并与 `target_calendar_sha256` 一致；
- `label_rule_version=next_3_valid_stock_bars_v1`；
- 已成熟的 `return_pct`。缺失结果记入 `unknown_member_n`，不当作平盘。

## 输出与边界

- `valid_member_n / eligible_member_n` 为覆盖率分母；
- `observed_up/down/flat_breadth` 只在有效成员上计算；
- `admissible_up_breadth_range=[up/eligible,(up+unknown)/eligible]` 保留未知结果的可行范围；
- `up_minus_down_breadth` 是影子候选变量，不是方向分；
- 任一点时、来源合同、日历或标签规则不满足时，状态为 `unknown`；
- 即使状态为 `ready`，`formal_usable_for_prediction` 仍为 `false`，等待独立日期块、B0/B1 配对和成熟样本验收。

当前不声明 H05 有效、不声明准确率提升，也不把现行市场快照或当前行业成员倒填为历史成员。
