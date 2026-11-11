# W7 前瞻 shadow 槽位合同（2026-11-11）

## 目标与边界

为研究候选快照建立只追加的前瞻槽位：在锚点时保存候选快照和来源/授权状态，待 `next_3_valid_stock_bars_v1` 到期后只接收同一快照、同一目标版本的成熟标签。该模块不请求数据、不写正式链路、不生成校准概率、不改变推荐或交易结果。

## 合同

- 快照 ledger 的 `record_id`、`revision`、`payload_sha256` 必须与 `forecast_snapshot` 载荷一致；快照必须声明 `formal_chain_touched=false`。
- 槽位固定记录锚点、捕获时钟、目标版本、来源合同、授权状态、快照 revision/payload hash 和 `research_candidate_shadow_only` 角色。
- 授权状态只允许 `unknown`、`pending`、`verified`；缺少真实授权时保持 `unknown`。
- 标签 ledger 必须身份/版本/哈希完整且与槽位精确匹配；未成熟标签只返回 `pending_label`，不填零、不回填、不提前计入效果。
- 只有 `status=matured` 的标签才进入 `complete`；错配、损坏、正式链路触碰均 fail closed 为 `unavailable`。

## 验收

- `tests/test_forward_shadow.py`：3 passed / 0 failed。
- 覆盖 pending→immature pending→mature complete、错配标签/损坏快照拒绝，以及采集时钟、来源合同和槽位不可变哈希边界。
- 仅使用合成 snapshot/label ledger；未联网、未启动服务、未调用真实供应商/模型。

## 文件所有权

- 代码：`analysis/research/forward_shadow.py`
- 测试：`tests/test_forward_shadow.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改正式 forecast 路由、生产因子注册表、推荐/交易链路。

## 文件 SHA-256

- `analysis/research/forward_shadow.py`: `3228ACC8C8B5675AA3C5ABD55156794E4D95123C38A2E088ACB98CA17DD65E09`
- `tests/test_forward_shadow.py`: `721029BA884AFBC45B3CF6A43A66A46D7CCE1F73BF51E8811FD5CDA925F5E168`
- 本任务卡自身不在自身内容中嵌入哈希；由进度台账记录其 SHA-256。
