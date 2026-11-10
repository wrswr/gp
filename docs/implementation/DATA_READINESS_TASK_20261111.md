# W1 行业广度数据就绪合同（2026-11-11）

## 目标与边界

在计算 `industry_breadth_3d` 之前，统一核验行业成分、历史价格、交易日历和复权口径是否具备点时可得性及来源权利。合同只读本地证据，不联网、不推断权限、不填补缺失；任何不确定都阻断 B 值计算。

## 合同

- `rights_status` 只有 `allowed`、`denied`、`unconfirmed`；后两者返回 `blocked_permission`。即使标记 `allowed`，也必须提供 evidence_ref、证据/条款 SHA-256、verified_by 和带时区 verified_at。
- 行业成分、证券交易状态、历史价格、交易日历和复权口径五类数据逐项要求 `available=true`、`point_in_time=true`、带时区 `available_at <= as_of` 和 64 位 artifact SHA-256。
- 任一资料缺失、点时未证实、首次可得晚于 cutoff 或哈希缺失，返回 `blocked_data`，`calculation_allowed=false`。
- 只有五类资料、权利证据和权限全部满足才返回 `ready`；输出保留完整数据分母、可得数、PIT 确认数、权利证据摘要、原因码和整体哈希。

## 验收

- `tests/test_data_readiness.py`：3 passed / 0 failed。
- 覆盖 ready、权限 unknown 阻断、资料晚于 cutoff 阻断。
- 仅使用合成元数据；未联网、未启动服务、未调用真实供应商/模型。

## 文件所有权

- 代码：`analysis/research/data_readiness.py`
- 测试：`tests/test_data_readiness.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改生产因子注册表、正式评分/推荐/交易路由。

## 文件 SHA-256

- `analysis/research/data_readiness.py`: `47312D8DC3B1A0CE43A872CC93733ADB345FCE54646B952B9F8BC391328E8B81`
- `tests/test_data_readiness.py`: `9F0B3E74FDD5F59CF1CC533EE6A78CE6C34D27C220236621B07E9BC52BDE59CF`
- 本任务卡自身不在自身内容中嵌入哈希；由进度台账记录其 SHA-256。
