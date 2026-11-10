# P6 任务卡修订 6：训练截止、运行状态与统一槽位分类

日期：2026-10-27（Asia/Shanghai）  
状态：补充修订；与基卡及 Rev 2—5 一并适用，既有文件保持冻结。  
基卡 SHA-256：`D992EDFCB89A4D8F33449F206DF14C2C84D8F29B56E8EDFEE5748309387223EC`。  
Rev 4 SHA-256：`0E58FB2F9BD2E8C1D616A3B9B21A96EF821CDC6906FC2EB8ABA6C81F819747C1`。  
Rev 5 SHA-256：`69B0B2C2036F44EF9575B3F2FE0E12B04B3E20E728CE2F640FC51E77035A20F2`。

本修订来自 Worker 3 对 Rev 5 的只读复核；P5 与此前已冻结任务卡不改写。

## 强制规则

1. **训练截止实际约束样本。** `training_end` 必须落在 train 区间内。train 样本的 `trading_date` 或 `label_end_date` 超过 `training_end` 时分类为 `purged`，原因 `training_cutoff_exceeded`，仍留在固定请求分母，不得进入训练/校准。跨越 confirmation 起点的标签继续按已有更严格规则拒绝整个任务。Rev 2 日期块切分与同日一致性检查继续适用。
2. **Runner 使用适配器的槽位分类。** 对验证通过的批次，runner 必须以 adapter 的完整 `sample_dispositions` 为权威来源，或证明其重算结果逐槽完全一致。特别是 rank 日期任一成员 key OHLCV 缺失/无效时，整日槽位都应记 `rejected` 或 `missing`，不能因为 Qlib 被阻塞而改记成 `blocked`；其它健康日期的有效候选槽可记 `blocked`。每槽状态互斥、总数等于 manifest 分母。
3. **模型实现状态持久化。** 即使 Qlib 未安装或资源限制未能实施，run record 也必须单独持久记录 `MODEL_EXECUTION_NOT_IMPLEMENTED`（如 `implementation_blockers`），并同时保留当前 primary error（例如 `DEPENDENCY_UNAVAILABLE`）和其他阻塞项。不能依赖 Python docstring 说明此功能未实现。

合成验收新增：`training_end` 前后起点/标签清除；rank 无效 OHLCV 后检查 runner 与 adapter 每槽分类完全相同；Qlib 缺失 run manifest 同时包含 `DEPENDENCY_UNAVAILABLE` 与 `MODEL_EXECUTION_NOT_IMPLEMENTED`。Worker 3/4 在最终哈希冻结后再次只读复核；任何 P0/P1 未关闭不得验收。

仍不得声称真实 Qlib 模型训练/推理已可运行；本轮只可验收隔离适配和预检脚手架，效果仍为 `not_confirmed`。
