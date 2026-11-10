# 首屏分项证据状态适配（dev）

`contract=2` 现在附带 `evidence_sections_v1`，固定输出 `technical`、`capital_flow`、`fundamental`、`market_cycle`、`direction` 五类分项。

每项都带 `status`、`value`、`asof`、`source`、`reason_codes`、`evidence_ids`。状态只从已有 payload 的 `data_status/status` 映射；缺失不补值，方向默认 `not_qualified/research_only`。历史模式只在本地历史明确 `ready` 时让技术分项可用，来源未核验仍保留现有 `formal_usable_for_prediction` 边界。

适配层是展示契约，不改变旧响应字段、70/20/10、正式评分、推荐或量化交易链路；没有真实供应商请求，也不把分项状态当成预测准确率。
