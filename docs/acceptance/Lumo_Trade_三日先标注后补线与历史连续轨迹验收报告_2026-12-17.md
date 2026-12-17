# Lumo Trade「三日先标注·后补线」与「历史连续轨迹」验收报告（2026-12-17）

## 1. 交付内容
1. **后端冻结标注与多日轨迹服务**：[forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py)
   - 在本地 SQLite（`/data/user/data/lumo_data.sqlite`）建立不可篡改表 `stock_forecast_tracks`（`UNIQUE(code, anchor_date)`，`INSERT OR IGNORE` 永久冻结，事后绝不改写）；
   - 按**综合研判口径**（5/20 日均线结构、量比、14 日 ATR 限幅步长、20 日支撑/压力位）基于 `<= anchor_date` 的真实历史日线（`market_daily`）计算并冻结未来 3 日预测路径；
   - 后续交易日收盘后自动从 `market_daily` 补画真实收盘价、计算偏差百分比与方向命中（`✓` / `✗`）；
   - 汇总单股近 N 个交易日全部冻结预测记录，输出连续轨迹与命中率/平均绝对误差统计。
2. **后端 API 路由**：[robyn_app.py](file:///e:/lumo-trade/webui/robyn_app.py#L2387-L2395)
   - 新增 `GET /api/stock/forecast-track?code=<code>&anchor_date=<YYYY-MM-DD>&days=15`。
3. **前端双页签交互图表**：[stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html#L4355-L4575) 与 [L6434-L6438](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html#L6434-L6438)
   - 点击任意股票的「查看走势」时，在面板顶部挂载 `.composite-track-box`：
     - **三日先标注·后补线**：左侧近 3 日实际 K 线 + 冻结标注分界线 + 蓝色虚线（冻结预测标注）+ 橙色实线（事后真实补线，`✓`/`✗` 或 `待补线`）+ 支撑/压力虚线；
     - **历史连续轨迹**：近 N 个交易日真实收盘实线 + 各日冻结预测节点与次日虚线段 + 顶部命中率/误差统计。

## 2. 三轮独立自测结果

| 轮次 | 验证视角 | 核心结果 | 状态 |
|---|---|---|---|
| **第 1 轮** | 后端 API、自动补线与不可篡改性 | 以 `601800 中国交建` 实测：`2026-12-16` 冻结标注 `偏强 / 第1日目标 6.47`，`2026-12-17` 真实收盘 `6.42` 自动补线（`filled_days=1`、`error_pct=-0.78%`、`hit=True`）；`2026-12-17` 冻结 `filled_days=0`；重复查询 `2026-12-16` 返回完全一致的 `created_at` 与目标价。 | **PASS** |
| **第 2 轮** | 语法与静态完整性 | `python -m py_compile` 通过；Node 全量内联 JS 校验 `JS_OK`。 | **PASS** |
| **第 3 轮** | 1440×900 真实浏览器全链路验收 | 首次发现旧版 `renderThreeDayScenario` 早退分支跳过挂载，当场修复并热部署；复测 Console 报错 `0`、HTTP >= 400 为 `0`；`.composite-track-box` 顶部渲染完整（蓝虚线冻结标注 + 橙实线 `实6.42 ✓` + `待补线` + 支撑 `6.03` / 压力 `6.74`）；切换「历史连续轨迹」正常展示 `已冻结预测 2 次`、`次日方向命中率 100%`、`平均绝对误差 0.78%` 与多日走势 SVG。 | **PASS** |

## 3. 验收报告独立回测
- 实时核验 `GET /api/stock/forecast-track?code=601800&anchor_date=2026-12-16&days=15` 与实时浏览器截图一致，确认无回退。
