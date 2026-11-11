# Lumo Trade 因子增量与三日研判方案落地审计（2026-11-11）

## 结论

《Lumo_Trade因子增量与三日研判详细开发技术方案_2026-11-11.md》的本地可实现代码已落到 `E:/lumo-trade` 的 `dev` 分支。W0-W8 的研究合同、PIT 门禁、M0/M1 配对输入、研究 assembler、原始得分快照、配对评价、日期块统计、前瞻 shadow 和决策评审均已实现；统一合同回归为 **34 passed / 0 failed**。

本次交付仍是研究候选/影子能力，不改正式 B1、5 分钟、70/20/10、推荐或量化交易链路。真实来源授权、历史 PIT 完整性、成熟 `next_3_valid_stock_bars_v1` 标签、独立统计签署、业务效果/成本和正式发布资格仍按方案保持 `unknown`/`pending`，不能由本地合成测试替代。

## W0-W8 对照

| 阶段 | 已落地内容 | 证据与边界 |
|---|---|---|
| W0 | `dev` 基线、生产行为不变声明、数据/授权/效果边界 | `DEV_FEATURE_ITERATION_BASELINE_20261110.md`；基线提交 `63dd8ae`；当前提交链以 `git rev-parse HEAD` 为准 |
| W1 | 五类数据 readiness：行业成员、证券状态、历史价格、交易日历、复权口径；来源权限证据、artifact hash、PIT 时间和 fail-closed 状态 | `analysis/research/data_readiness.py`；权限或 PIT unknown 时只返回 `blocked_permission`/`blocked_data`，不计算 B |
| W2 | `industry_breadth_3d` PIT builder；目标股剔除、涨/跌/平、未知/排除分母、成员/行 hash、未来标签拒绝 | `analysis/research/industry_breadth_pit.py`；仅研究候选 shadow，不注册 P0/70/20/10 |
| W3 | M0/M1 paired manifest；共享 cutoff、训练/验证/确认锚点、Universe 和输入 hash；M0 只允许 `return_3d`，M1 只允许 `return_3d + industry_breadth_3d` | `analysis/research/paired_trial_manifest.py`；不一致、缺行、额外特征 fail-closed |
| W4 | 研究 feature assembler；按 revision/hash 读取精确 factor observation，缺 B 不填零；输出不触碰 formal chain | `analysis/research/paired_feature_assembler.py`；`formal_chain_touched=false`、`raw_score_eligible=false` |
| W5 | 原始候选 snapshot、配对 probability evaluator 和研究专用 API；完整请求/有效/排除分母、逐锚点 rowset hash、不可变 evaluation metadata | `raw_score_snapshot.py`、`paired_probability_evaluator.py`、`research/knowledge_graph/api.py`；内部 `p_eval` 不出预测 API/页面 |
| W6 | 固定方法版本/输入 hash/seed 的 date-block bootstrap；输出 delta/CI/MDE/块长敏感性，明确 exploratory/pending review | `paired_daily_brier_block_bootstrap.py`；未完成独立统计签署时不返回 confirmatory pass |
| W7 | anchor→snapshot→label→evaluation shadow 槽位；采集时钟不早于锚点、来源合同非空、槽位 hash 不可变、成熟标签才 complete | `forward_shadow.py`；错配、损坏、授权未知、标签未成熟均保留 pending/unavailable，不改线上结果 |
| W8 | pass/fail/insufficient 决策信封；数据、样本、覆盖、独立审查、模型增量、市场状态、业务证据分开门禁 | `paired_decision_review.py`；始终 `production_status=research_only`、`production_update_allowed=false` |

## 当前源码 SHA-256

以下为 UTF-8、LF 规范化内容的 SHA-256（用于跨 Windows 换行环境复核）：

```text
47312D8DC3B1A0CE43A872CC93733ADB345FCE54646B952B9F8BC391328E8B81  analysis/research/data_readiness.py
D4D823BD78D085024075DDA0FAA4536963F16C7EC4FBA7835C9023CCF0B4A920  analysis/research/industry_breadth_pit.py
447AC5C7F8679A5C0862314227C6F509938D68C2D9160CE69048377C9041FBDD  analysis/research/paired_trial_manifest.py
D36305F6B47AA4A4F408C338F5BE61847407641BCB0965E7A11B5AA13D1CF1BC  analysis/research/paired_feature_assembler.py
6DD517226CAEC460D0473829B5A5EA5B5F8D267194D7F7D5452E87FB8CA17C39  analysis/research/raw_score_snapshot.py
598F93B952C9C3D60B4C3554DCC5D1ABB4C35D4ED260CD2C54D314B595FEB02D  analysis/research/paired_probability_evaluator.py
EDD69DD10CD6634F29D68AC2EFE6597CDF3AB2BF57E28B7ED9F7C67B927BBA7A  analysis/research/paired_daily_brier_block_bootstrap.py
3228ACC8C8B5675AA3C5ABD55156794E4D95123C38A2E088ACB98CA17DD65E09  analysis/research/forward_shadow.py
F9355EB5131275442C950CDD7F2FCC987569EE920CBC44B998834AF8AFDD94F7  analysis/research/paired_decision_review.py
DDAA6C0716DD1909A29465A25703AA4E05FE1F7619F650018115024C34D79528  research/knowledge_graph/api.py
```

## 统一回归

执行环境：`E:/lumo-trade/.venv-intraday/Scripts/python.exe`；仅本地合成输入和临时缓存，无网络、真实供应商/模型、服务启动、部署或迁移。

```text
pytest -q \
  tests/test_data_readiness.py \
  tests/test_industry_breadth_pit.py \
  tests/test_paired_trial_manifest.py \
  tests/test_paired_feature_assembler.py \
  tests/test_raw_score_snapshot.py \
  tests/test_paired_probability_evaluator.py \
  tests/test_paired_probability_api.py \
  tests/test_paired_daily_brier_block_bootstrap.py \
  tests/test_forward_shadow.py \
  tests/test_paired_decision_review.py

34 passed in 8.70s
```

W7 单项回归为 `3 passed / 0 failed`；新增断言覆盖采集时钟、来源合同和不可变槽位 hash。

## 方案验收条目映射

- 因子计算：目标股剔除、涨/跌/平、unknown/excluded 分母、晚到数据、停牌/新股不足、成员快照 hash 和未来标签拒绝均有合同测试。
- Trial/拟合：M0/M1 公共输入、顺序无关 hash、固定 feature IDs、共享 cutoff/Universe/确认锚点和参数一致性均由 paired manifest 约束。
- 预测/评价：snapshot 保持 `probability=null`、`direction=unknown`、`uncalibrated`；evaluator 只在研究内部产生描述性结果；ledger/hash/标签/roster 不一致时不计算 delta。
- 统计与展示：完整请求/有效/排除分母、成熟/未成熟/零收益/弃权分开；统计输出为 exploratory/pending review，不把区间或 0 命中转成“零风险”。
- 正式链路：新增研究 API 不调用旧 `evaluate` 语义，不写生产 registry，不改变 B1、5 分钟、70/20/10、推荐评分或量化交易。

## 尚不能由代码替代的条件

1. 真实行业历史成员、日历、复权和价格源的授权与点时可得证据。
2. 成熟的多股票 `next_3_valid_stock_bars_v1` 标签集及其不可变 ledger。
3. 独立统计审查签署、预注册的日期块方法和确认性结论。
4. 模型增量、市场状态分层、业务最小效应、交易成本和正式发布负责人签字。

这些条件缺失时，正确状态是 `blocked_permission`、`blocked_data`、`immature`、`not_confirmed` 或 `insufficient`，不是伪造通过，也不触发生产权重更新。

## 后续目标计划

- **T0（已完成）**：冻结 `dev` 基线和生产边界。
- **T1（已完成）**：冻结 W1-W4 数据/PIT/配对/assembler 合同。
- **T2（已完成）**：冻结 W5-W6 研究快照、评价和统计接口。
- **T3（已完成）**：冻结 W7-W8 前瞻与决策门禁。
- **T4（当前可执行）**：在取得真实授权、PIT 数据和成熟标签后，按同一 manifest 运行一次研究回放；不改代码绕过门禁。
- **T5（外部条件满足后）**：由独立审查人签署统计与业务证据；仍保持 research-only，直至正式发布评审。

