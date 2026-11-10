# 5 分钟方向诊断补充（dev）

## 目的

在已有 `review_day()` 逐快照评估结果上增加只读汇总，补齐与日线诊断一致的：

- 看涨转跌、看跌转涨的反向侧别；
- 已成熟/已评分/未知槽位的完整分母；
- 方向覆盖率、成熟覆盖率和反向率。

## 边界

- 不修改 `analysis.intraday_calibrated_model`、预测阈值、概率、5 分钟模型输入或正式评分链路。
- 不把缺失、未成熟、无方向和中性实际结果填成涨跌；它们留在 `unknown_slots` 或独立计数中。
- `metric_scope=diagnostic_only`，没有成熟真实标签时不能据此宣称准确率提升。
- 诊断使用已持久化的 `evaluation` 与 `predictions`，不联网、不触发补数、不改变快照。

## 调用链

`GET /api/intraday-forecast/review/:trade_date` → `intraday_forecast_journal.review_day()` →
`build_intraday_direction_diagnostics()` → `direction_diagnostics_by_horizon`。

实现文件：`analysis/intraday_direction_diagnostics.py`、`webui/services/intraday_forecast_journal.py`。
