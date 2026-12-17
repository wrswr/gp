# Lumo Trade 前复权兜底与定时采集去限流优化验收报告（2026-12-17）

## 1. 优化内容
1. **前复权日线尾根兜底（防 `DailyRangeUnavailableError` 阻断研判）**：
   - 修改 [opportunity_scorer.py](file:///e:/lumo-trade/analysis/opportunity_scorer.py#L1559-L1606)：当盘后本地快照模式（`allow_fetch=False`）下本地前复权日线已有 `>= 60` 根但恰好滞后最新交易日时，自动从 `market_daily` 补齐尾根（带 `±22%` 除权跳空安全校验），避免单日复权滞后直接阻断研判评分。
2. **定时采集器去除东方财富 `cyq` 限流撞墙**：
   - 修改 [eod_collector_scheduler.py](file:///e:/lumo-trade/scripts/eod_collector_scheduler.py#L731)：将 `_collect_eod_cyq` 改为默认关闭（仅在显式配置 `EOD_CYQ_FORCE_ENABLE=1` 且具备有效 Tushare Pro Token 时启用），彻底消除 `lumo-trade-eod-collector` 反复撞击东方财富 `push2` 导致的 IP 限流与退出码 `2`。

## 2. 验证与回测结果
- **静态编译**：`python -m py_compile` 通过（退出码 0）。
- **研判实测**：`OpportunityScorer._fetch_historical_data('600460', allow_fetch=False)` 成功返回 `485` 根完整日线（`max_ts = 2026-12-17`），无 `DailyRangeUnavailableError`。
- **采集器实测**：`_collect_eod_cyq('20261217')` 返回 `{'status': 'disabled', 'trade_date': '20261217', 'source': 'institutional_cyq_adapter'}`，零东方财富限流告警。
- **线上服务回测**：`lumo-trade` 与 `lumo-trade-eod-collector` 均正常运行。
