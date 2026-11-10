# W6 配对日块 Brier bootstrap 任务卡（2026-11-11）

## 目标与边界

对 evaluator 输出的“按交易日聚合的 M1-M0 Brier 差”做研究性 date-block bootstrap；重抽交易日块而非把同日个股当独立样本。结果只做 exploratory/pending_review，不自动通过 T6、发布或改权重。

## 合同

- `block_days` 不得小于 3 个交易会话；`replicates` 预注册下限 10,000；seed、method_id/version、estimand、输入日行集和报告 hash 全部保留。
- 输出点估计、95% percentile 区间、独立日期数、paired row 分母、块长敏感性入口和 MDE（若已登记）；没有独立统计审查时 `inference_status=exploratory_only`，未批准审查为 `pending_review`。
- 日期不足、非有限差值、乱序、无 paired 分母、方法未版本化时 `not_confirmed`，不补数据、不声称显著。

## 验收

- `tests/test_paired_daily_brier_block_bootstrap.py`：3 passed / 0 failed。
- 覆盖固定 seed 可复现、未审查状态、最小块长/重抽次数失败关闭。
- 未联网、未启动服务、未调用真实模型；没有成熟确认集和独立签署时不输出正式结论。

## 文件所有权

- 代码：`analysis/research/paired_daily_brier_block_bootstrap.py`
- 测试：`tests/test_paired_daily_brier_block_bootstrap.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改既有 T6 gate 或正式评估路由。

## 文件 SHA-256

- `analysis/research/paired_daily_brier_block_bootstrap.py`: `EDD69DD10CD6634F29D68AC2EFE6597CDF3AB2BF57E28B7ED9F7C67B927BBA7A`
- `tests/test_paired_daily_brier_block_bootstrap.py`: `1C59768ADC9AE0D71B4A4C27D2E291D45BF1EDC57B53D6A408A39D2FA980394F`
