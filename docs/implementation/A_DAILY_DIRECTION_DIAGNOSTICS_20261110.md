# A：日线方向只读诊断（dev）

现有 `/api/daily-forecast/evaluation` 保留原有 MAE、RMSE 和非零方向准确率字段，
并附加 `horizons[*].direction_diagnostics`。该字段只读取已经通过归档/标签门禁的
`predicted_pp` 与 `actual_pp` 对，不改变预测公式、模型身份或正式推荐。

新增字段包括：

- `confusion_actual_rows_predicted_columns`：上涨/下跌/平盘三分类混淆矩阵；
- `predicted_direction_counts`、`actual_direction_counts`；
- `requested_denominator`、`scored_denominator`、`mature_label_n`、`label_state_counts`；
- `reverse_n`、`reverse_rate`、`reverse_side_counts`（看涨转跌、看跌转涨）；
- `diagnostic_status=descriptive_only`、`effect_status=not_confirmed`。

反向率分母只包含预测和实际都为非平盘的已评分对；缺失、未成熟、平盘和无效对
分别保留，不能合并成“方向错误”。没有成熟标签时结果仍为空/`not_confirmed`，不能
据此宣称三日预测准确率提升。
