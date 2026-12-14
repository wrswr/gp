# Lumo Trade 垃圾股硬排雷与永久黑名单验收报告（2026-12-13）

## 1. 功能与代码变更范围
- **核心引擎**：[mine_sweeper.py](file:///e:/lumo-trade/analysis/mine_sweeper.py)
  - 持久化黑名单表 `stock_blacklist`（位于 `/data/user/data/lumo_data.sqlite`），支持增删查与幂等覆盖更新。
  - 6 条真实本地数据驱动的硬排雷规则：
    1. **手动永久黑名单**：用户拉黑的标的永久屏蔽；
    2. **ST / \*ST / 退市警示股**直接剔除；
    3. **低价面值退市高危**：最新收盘价 `< 3.00 元`；
    4. **僵尸股流动性雷**：近 20 日日均成交额 `< 5000 万元` 或零成交天数 `>= 3 天`；
    5. **资不抵债雷**：`daily_basic.pb < 0`（净资产为负）；
    6. **近 90 天高危公告一票否决**：`stock_related_news` 命中 `证监会立案 / 立案调查 / 退市风险警示 / 财务造假 / 实控人被留置 / 清仓式减持`；
    - 另附 2 条风险预警：`pe_ttm < 0`（滚动净利润亏损）与 `stock_unlock_schedule.next_unlock_ratio >= 10%`（大额限售股解禁）。
- **影子账本与调仓体检联动**：[forward_ledger.py](file:///e:/lumo-trade/analysis/forward_ledger.py)
  - `get_forward_ledger_summary`：自动从 `M1.0 Top-10` 榜单中剔除永久黑名单标的；
  - `evaluate_holding_rebalance`：持仓体检自动调用 `evaluate_stock_mines`，命中硬排雷或黑名单直接标红输出 `建议调出（排雷拦截）`。
- **后端 API**：[robyn_app.py](file:///e:/lumo-trade/webui/robyn_app.py) 新增 `GET /api/mine-sweeper/blacklist`、`POST /api/mine-sweeper/blacklist/add`、`POST /api/mine-sweeper/blacklist/remove`、`POST /api/mine-sweeper/check`。
- **前端交互**：[stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html) 新增 `#mineSweeperBox`（「垃圾股硬排雷与永久黑名单」）与持仓体检卡片一键「拉黑」按钮。
- **单元测试**：[test_mine_sweeper.py](file:///e:/lumo-trade/tests/test_mine_sweeper.py)。

## 2. 三轮多角度深度自测记录
| 轮次 | 测试视角 | 执行内容与真实结果 | 结论 |
|---|---|---|---|
| **第 1 轮** | 核心主路径与跨模块一致性 | 对真实线上服务执行完整闭环：拉黑 `000538` → `GET /api/forward-ledger/summary` 中 `latest_top10` 自动从 `10` 变为 `9`（剔除 `000538`）；`POST /api/holding-rebalance/check` 将 `000538` 标红为 `建议调出（排雷拦截）`；`POST /api/mine-sweeper/check` 扫描 `000538, 600460, 002617` 准确返回拦截与通过明细；移出黑名单后 `latest_top10` 立即恢复为 `10` | **PASS** |
| **第 2 轮** | 边界条件、异常输入与脚本完整性 | 单元测试 `test_mine_sweeper.py` 验证低价（`<3元`）、僵尸流动性（`<5000万`）、负 PB、立案公告、手动黑名单增删全过；线上实测重复拉黑 `000538.SZ` 幂等覆盖（`count=1`）、非法代码 `abc` 规范返回 `HTTP 400`；Node 全量内联 JS 语法校验通过 | **PASS** |
| **第 3 轮** | 真实浏览器用户视角全页面实测 | 强制刷新 `http://127.0.0.1:7070/`（1440×900）：Console 报错 `0`、HTTP >= 400 为 `0`、`NaN/undefined` 为 `0`、横向溢出 `0px`；实测输入 `002617` + `测试拉黑验证` 点击「永久拉黑」→ 红色胶囊立即出现 → 排雷扫描显示红色 `硬排雷拦截` → 一键体检显示 `建议调出（排雷拦截）` 及未拉黑项快捷「拉黑」按钮 → 点击 `×` 移出恢复黑名单为 `0` 条 | **PASS** |

## 3. 验收报告独立回测核验
- **主机核验截图证据**：[final_step_512.png](file:///C:/Users/Admin123/.gemini/antigravity/brain/2a53bf04-0ef8-4b44-af4c-196c6ca76a4e/browser_evidence/da37304e-0166-4e3b-8379-42c2d10dde14/final_step_512.png)（Host 核验源 `http://127.0.0.1:7070`，无阻断）。
- **实时线上状态复核**：独立校验线上 `GET /api/mine-sweeper/blacklist` 返回 `HTTP 200`、`count = 0`（无脏测试数据残留），`GET /api/forward-ledger/summary` 恢复 10 只完整 Top-10。
- **已知边界（如实记录）**：`daily_basic`（PB/PE_TTM）与 `stock_related_news`（近90天公告）仅对本地库已有记录的标的生效；尚未同步基本面或新闻的新标的仍会完整执行黑名单、ST、低价（<3元）与近 20 日流动性硬排雷。
