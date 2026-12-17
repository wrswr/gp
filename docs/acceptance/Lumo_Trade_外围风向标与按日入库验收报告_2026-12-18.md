# Lumo Trade「外围风向标 + 按日入库」验收报告（2026-12-18）

## 1. 交付内容
1. **外围风向标与 SQLite 按日入库服务**：[external_market_service.py](file:///e:/lumo-trade/analysis/external_market_service.py)
   - 实时读取 **富时中国 A50 期指（`hf_CHA50CFD`）**、**纳斯达克（`gb_ixic`）**、**离岸人民币汇率（`fx_susdcnh`）**；
   - 自动判定 `外围顺风 / 外围中性 / 外围逆风`，并在纳指或 A50 暴跌 `≥ 2%`、或离岸人民币急贬 `≥ 0.6%` 时触发极端波动预警；
   - 自动按日写入 SQLite 表 `external_windvane_history`（按 `trade_date` 主键更新），留存历史记录用于后续规律回溯。
2. **后端接口**：`GET /api/market/external-windvane`（[robyn_app.py](file:///e:/lumo-trade/webui/robyn_app.py#L2422-L2425)）。
3. **前端顶部风向标条**：[stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html#L2200-L2207) 与 [L9492-L9528](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html#L9492-L9528)
   - 紧邻 `#marketTurnoverGateBar` 下方展示 `#externalWindvaneBar`，实时呈现状态徽章、三项指标与更新时间。

## 2. 三轮独立自测结果
- **第 1 轮（线上 API + 数据库入库）**：PASS（`GET /api/market/external-windvane` 返回 `HTTP 200`，`A50 +0.46% · 纳指 +3.67% · 离岸人民币 6.7128`，SQLite `external_windvane_history` 成功入库 `2026-12-18` 记录）。
- **第 2 轮（静态编译校验）**：PASS（`py_compile` + Node JS `ROUND2_SYNTAX=PASS`）。
- **第 3 轮（1440×900 真实浏览器验收）**：PASS（Console 报错 `0`，复测 HTTP >= 400 为 `0`，`#externalWindvaneBar` 位置、徽章、实时数值与更新时间全部正常）。
