# W2 行业历史广度 PIT 因子任务卡（2026-11-11）

## 范围

只新增研究候选因子 `industry_breadth_3d` 的纯函数构建器：使用锚点日以前、在决策截止时间前可得的同行过去三日收益，计算等权净涨跌广度。

本任务不接入正式 B1、快速研判、推荐、评分、五分钟模型、70/20/10 或量化交易链路；现有 H05 未来标签诊断继续保留但不能作为该因子输入。

## 输入合同

- `target_context` 必须提供目标行业、日历 SHA-256、复权版本、来源 ID；缺失即 `unknown`。
- `members` 必须是已经冻结的点时成员快照；每行需要成员资格有效区间、`membership_available_at`、来源/日历/复权身份、`return_3d_version=daily-p0-v1`、过去三日收益 `return_3d`、`return_available_at` 和 `row_sha256`。
- 所有可用时间不得晚于 `feature_cutoff`；不允许用未来 `next_3_valid_stock_bars_v1` 标签。
- 已知停牌、未上市、退市等成员可显式排除并计数；应有行情但缺行、来源或时钟未知的成员计入 `unknown`，不得填 0、前值或静默删除。

## 输出与失败边界

- `status=ready` 仅在没有未知成员且存在有效成员时返回 `value=(up-down)/(up+down+flat)`。
- 任一未知成员或完整契约缺失时，`value=null`、`status=unknown`，保留完整分母、原因、成员 roster hash 和已知行 hash。
- 始终返回 `formal_usable_for_prediction=false`、`production_role=research_candidate_shadow_only`。

## 文件所有权

- 代码：`analysis/research/__init__.py`、`analysis/research/industry_breadth_pit.py`、`analysis/research/industry_breadth_observation.py`
- 合同扩展：`research/knowledge_graph/factor_observation.py` 仅增加有界 `net_equal_weighted_breadth_v1` 映射，不改变既有操作符或生产调用链。
- 任务卡：本文件
- 不修改 `analysis/factors/registry.py`、`analysis/daily_forecast_service.py` 或任何页面/正式评分代码；该候选仍不注册进生产因子表。

## 验收标准（待统一回归）

1. 目标股从成员中剔除，涨/跌/平分母正确。
2. 目标行业、PIT 时间、来源、日历、复权、版本或 row hash 缺失/不一致时返回 `unknown`。
3. 已知不适用成员单独计入 `excluded_member_n`；缺行情成员计入 `unknown_member_n`。
4. 传入未来标签字段不能绕过 `return_3d` 和 `return_available_at` 合同。
5. 有效结果保留 roster/row hash；任何 unknown 不产生可供正式预测使用的 `value`。

本任务当前只完成研究代码与合同适配，尚未进行统一 pytest、真实数据回测、来源授权或预测效果验收。

## 当前验证记录（2026-11-11）

- 合成契约测试：`tests/test_industry_breadth_pit.py`，7 passed / 0 failed。
- 覆盖日期锚点与同日截止时间、目标股剔除、涨/跌/平分母、unknown 分母、已知排除、晚到数据、未来标签拒绝，以及定义/观测合同适配和不填零。
- 测试未联网、未启动服务、未调用真实供应商/模型；结果不代表真实 PIT 数据或预测效果通过。

## 文件哈希（2026-11-11）

- `analysis/research/industry_breadth_pit.py`: `D4D823BD78D085024075DDA0FAA4536963F16C7EC4FBA7835C9023CCF0B4A920`
- `analysis/research/industry_breadth_observation.py`: `3F9DE66CE7CC8F1925F4E0299B409989BCA8929ABEBDD650CE881711D5FECE66`
- `research/knowledge_graph/factor_observation.py`: `72F7416730BB02069FDF25F74563000BDEA6121919C65CD25714C33F67B8BB18`
- `tests/test_industry_breadth_pit.py`: `FBC37996A2D03BD88C525B1468948148D2FA5D70EE8810640E28D5E72F9A1494`

