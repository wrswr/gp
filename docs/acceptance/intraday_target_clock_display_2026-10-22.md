# 5分钟预测目标时间口径展示验收（隔离实验版）

日期：2026-10-22  
范围：仅 `E:\lumo-trade-lab-20261022` 隔离副本；不含生产环境部署。

## 改动目的

现有模型按交易时段的 5 分钟 K 线槽位推进预测目标。午休期间没有 K 线，因此 11:30 的 `+5` 交易分钟目标是 13:05，实际墙钟间隔为 95 分钟。此前界面只标 `+5 交易分钟` 和目标时间，容易被误读成严格墙钟 `+5 分钟` 预测。

## 行为定义

- 保留模型原有目标、概率、价格点估计、评分、成熟标签和复盘目标，不改变任何计算或阈值。
- API 对每个已有目标附加展示元数据：`target_time_basis=next_trading_slot`、名义交易分钟、墙钟实际间隔、是否跨午休、严格墙钟目标时间、该目标时刻是否存在交易 K 线、严格墙钟目标是否与模型目标重合。
- 冻结预测快照继续保存以上展示字段，刷新后仍显示同一预测和时间口径。读取旧快照时，服务层根据锚点和目标时间即时补齐元数据；不修改旧快照或其评估结果。
- 界面卡片同时说明“交易时段推进”的目标时间和实际墙钟跨度。对 5 分钟预测另外列出严格墙钟 +5 分钟目标；如果该时刻处于午休且没有对应 K 线，明确标记“无该口径的独立预测”。
- 图表说明午休跨越按交易槽位压缩显示，避免把图上的 +1 个交易槽误当成墙钟 5 分钟。

## 示例

锚点 `11:30`：模型目标仍为 `13:05`，墙钟间隔 `95` 分钟、跨午休；严格墙钟目标为 `11:35`，该时刻无交易 K 线，因此不会伪造一份严格墙钟预测。

锚点 `11:25`：模型目标仍为 `11:30`，墙钟间隔 `5` 分钟；严格墙钟目标与该模型目标相同，但输出仍标明是交易时段模型的一份预测。

## 改动文件

- `webui/services/intraday_prediction_service.py`：将显示用目标时钟元数据附加到服务响应与已有冻结预测的响应。
- `webui/services/intraday_forecast_journal.py`：把展示元数据纳入冻结快照的 JSON 白名单。
- `webui/templates/stock_analysis_home.html`：显示目标时间、真实墙钟间隔、午休标记及严格墙钟 +5 口径状态。
- `tests/test_intraday_calibrated_model.py`：增加元数据、API 返回和冻结快照保留的回归验证。

## 基线与验收

测试命令（基线和改后保持相同）：

```powershell
python -m pytest -p no:cacheprovider --basetemp "E:\lumo-trade-lab-20261022\lab_tmp\target-clock-ui-20261022\pytest-baseline-final" tests/test_intraday_calibrated_model.py -q
```

运行前将 `KRONOS_PROJECT_ROOT`、`KRONOS_USER_DIR`、`KRONOS_SQLITE_PATH`、`KRONOS_DATA_DIR`、`KRONOS_CONFIG_DIR`、`KRONOS_RESULTS_DIR`、`KRONOS_LOGS_DIR`、`KRONOS_MODELS_DIR` 都指向实验副本或其 `lab_tmp\target-clock-ui-20261022` 目录；`TUSHARE_TOKEN` 置空，`PYTHONDONTWRITEBYTECODE=1`，`PYTHONPATH` 使用该 `lab_tmp` 内的 pytest 依赖与实验副本根目录。没有启用并行测试、后台采集或生产数据源。pytest 8.4.2 仅安装在本次 `lab_tmp\...\pydeps` 目录，未改全局 Python 或项目依赖清单。

- 基线：`16 passed in 3.15s`；单进程串行执行；命令墙钟约 `7.36s`。
- 改后：`19 passed in 3.28s`；单进程串行执行；命令墙钟约 `7.39s`。
- 内联 JavaScript：从模板提取后执行 `node --check`，通过。
- 隔离数据库：`E:\lumo-trade-lab-20261022\lab_tmp\target-clock-ui-20261022\data\isolated.sqlite`。

## 限制

这是时间语义和显示一致性的验收，不是预测准确率验收。未在浏览器中手动验收布局，也未将实验副本部署到生产；页面运行效果应在后续集成检查中确认。
