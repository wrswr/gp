# Lumo Trade 预测历史交互优化与 DeepSeek-V3 恢复验收报告（2026-12-17）

## 1. 变更范围
- [stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html)：
  - `togglePredictionHistory()`：点击「预测历史」后立刻高亮切换为 `收起预测历史` 并平滑滚动使 `#predictionHistoryPanel` 进入可视区顶部；再次点击收起并恢复按钮原态。
  - `#aiBriefBox` 及底部 JS：移除对方硬编码的 4 控件 `disabled = true`，恢复 `loadAiBriefStatus()`、`runAiBrief()`、`runAiDigest()` 完整交互逻辑。
- [ai_brief_service.py](file:///e:/lumo-trade/analysis/ai_brief_service.py)：移除 `generate_stock_ai_brief`、`classify_stock_news_events`、`generate_watchlist_daily_digest` 中的 `_blocked_stock_research_ai()` 拦截，恢复 `stock_research_decisions_enabled: true`。

## 2. 三轮多角度深度自测记录
| 轮次 | 测试视角 | 执行内容与真实结果 | 结论 |
|---|---|---|---|
| **第 1 轮** | 线上接口主链路 | `GET /api/ai-brief/status` 返回 `HTTP 200`、`stock_research_decisions_enabled=true`；`GET /` 返回 `HTTP 200` 且含 `收起预测历史` 与 `loadAiBriefStatus()` | **PASS** |
| **第 2 轮** | 语法完整性与回归校验 | `python -m py_compile analysis/ai_brief_service.py` 0 错；Node `new Function` 全量内联 JS 零语法错误 | **PASS** |
| **第 3 轮** | 真实浏览器用户视角全流程实测 + 回归 | 1440×900 强制刷新：Console 报错 `0`、HTTP >= 400 为 `0`；① 点击「预测历史」立刻蓝色高亮变 `收起预测历史`、自动滚入视野（`panelBox.y = 0.03px`）并加载 50 条历史，再点正常收起；② 初次回归抓出前端残留 `disabled = true` 并立即修复复测：第 ④ 区显示 `已接入 DeepSeek-V3 (deepseek-chat)`，全部 4 控件 `disabled=false`，实测 `000538` 点击 `生成 AI 简报` 返回 `HTTP 200` 并完整渲染 `云南白药 000538` 简报卡片（扫描 12 条资讯，1,396 tokens） | **PASS（含发现并立即回归修复）** |

## 3. 验收报告独立回测核验
- **主机核验截图证据**：[final_step_85.png](file:///C:/Users/Admin123/.gemini/antigravity/brain/2a53bf04-0ef8-4b44-af4c-196c6ca76a4e/browser_evidence/ebf71cfc-7d0c-4eea-bef3-abbaa6a0b24d/final_step_85.png)（Host 核验源 `http://127.0.0.1:7070`，无阻断）。
- **实时线上响应复核**：独立校验 `/api/ai-brief/status` 返回 `HTTP 200`、`stock_research_decisions_enabled: true`。
