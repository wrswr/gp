# Lumo Trade 股票中文名称全链路补齐验收报告（2026-12-13）

## 1. 变更范围
- [mine_sweeper.py](file:///e:/lumo-trade/analysis/mine_sweeper.py)：新增带进程级缓存的本地股票代码→中文名解析器 `resolve_stock_names`（按优先级读取 `market_flow_daily`、`external_moneyflow_observation`、`quant_radar_stock_daily`、`dragon_tiger_list`、`opportunity_item`，自动过滤纯数字脏名称），并接入黑名单增查与排雷扫描。
- [forward_ledger.py](file:///e:/lumo-trade/analysis/forward_ledger.py)：为 `latest_top10` 和 `evaluate_holding_rebalance`（含 `missing_data` 分支）统一补齐 `name` 字段。
- [stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html)：在「M1.0 Top10 榜单按钮」「持仓 / 自选调仓体检卡片」「永久黑名单胶囊」「排雷扫描卡片」4 处统一展示 `中文名 + 6位代码`。

## 2. 三轮多角度深度自测记录
| 轮次 | 测试视角 | 执行内容与真实结果 | 结论 |
|---|---|---|---|
| **第 1 轮** | 真实线上 API 与跨模块一致性 | 初次测试发现 `002242` 被 `opportunity_item` 中纯数字脏记录覆盖为 `002242`；立即修复表优先级并过滤 `nm == norm / nm.isdigit()` 后回归复测：`REBALANCE` 4/4（`云南白药`、`士兰微`、`九阳股份`、`露笑科技`）、`TOP10` 10/10、`MINE_CHECK` 4/4 全部返回真实中文名 | **PASS（含发现并立即修复）** |
| **第 2 轮** | 边界条件与脚本完整性 | 核验 `missing_data` 分支、重复代码与纯数字过滤逻辑，所有返回项均满足 `name != ""` 且非纯数字；内联 JS 语法零错误 | **PASS** |
| **第 3 轮** | 真实浏览器用户视角全页面实测 | 强制刷新 `http://127.0.0.1:7070/`（1440×900）：Console 报错 `0`、HTTP >= 400 为 `0`、`NaN/undefined` 为 `0`、横向溢出 `0px`；M1.0 Top10（10/10）、持仓体检（4/4：`云南白药 000538` / `士兰微 600460` / `九阳股份 002242` / `露笑科技 002617`）、排雷扫描（4/4）全部清晰展示中文名且无排版挤压 | **PASS** |

## 3. 验收报告独立回测核验
- **主机核验截图证据**：[final_step_520.png](file:///C:/Users/Admin123/.gemini/antigravity/brain/2a53bf04-0ef8-4b44-af4c-196c6ca76a4e/browser_evidence/da37304e-0166-4e3b-8379-42c2d10dde14/final_step_520.png)（Host 核验源 `http://127.0.0.1:7070`，无阻断）。
- **实时线上响应复核**：独立校验 `/api/holding-rebalance/check` 返回 `002242` 为 `九阳股份`、`000538` 为 `云南白药`、`600460` 为 `士兰微`、`002617` 为 `露笑科技`。
