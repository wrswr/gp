# Lumo Trade 自选异动日报与攻防卡语义事件验收报告（2026-12-13）

## 1. 变更范围
- [ai_brief_service.py](file:///e:/lumo-trade/analysis/ai_brief_service.py)：
  - 新增 `generate_watchlist_daily_digest()`：本地零成本先对全部自选股跑规则体检，仅提取重点异动/调仓股 + 前 3 只强势 `M1.0` 标的送 DeepSeek-V3 生成今日盘后日报，落盘 SQLite `ai_daily_digest_cache` 当日缓存。
  - 新增 `classify_stock_news_events()`：对单股近 90 天真实资讯做语义分类（真利好 / 真利空与隐蔽风险 / 噪音过滤），落盘 SQLite `ai_news_events_cache` 当日缓存。
- [robyn_app.py](file:///e:/lumo-trade/webui/robyn_app.py)：新增 `GET /api/ai-brief/watchlist-digest`、`POST /api/ai-brief/watchlist-digest/refresh`、`POST /api/ai-brief/news-events`。
- [stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html)：
  - 第 ④ 区新增 **「今日自选日报」** 按钮与 `#aiDigestResult` 卡片；
  - 盘面攻防卡（`[data-tactical-defense-cards]`）左右卡自动异步加载 DeepSeek 语义利好催化与隐蔽风险。

## 2. 三轮多角度深度自测记录
| 轮次 | 测试视角 | 执行内容与真实结果 | 结论 |
|---|---|---|---|
| **第 1 轮** | 真实大模型链路与缓存闭环 | `GET /api/ai-brief/watchlist-digest` 扫描 35 只自选股（23 持有 / 12 调仓），仅耗 `1,051 tokens` 生成日报，二次请求命中缓存 `cached=true`；`POST /api/ai-brief/news-events` 实测 `000538` 扫描 15 条资讯、过滤 12 条噪音、精准拎出 3 条真利好（仅耗 `928 tokens`），二次请求命中缓存 | **PASS** |
| **第 2 轮** | 边界条件与语法完整性 | 非法代码 `abc` 规范返回 `HTTP 400`；`python -m py_compile` 与 Node 全量内联 JS 语法零错误 | **PASS** |
| **第 3 轮** | 真实浏览器用户视角全流程实测 + 回归 | 初次实测「今日自选日报」一次通过，同时抓出盘面攻防卡中引用未定义变量 `code` 的前端 bug（`code is not defined`）；立即修复为 `const aiEventCode = String(scenarioStock?.code \|\| '').trim()` 重新部署并回归复测：Console 报错 `0`、HTTP >= 400 为 `0`、`NaN/undefined` 为 `0`；`000538` 左卡成功渲染 `DeepSeek 识别利好催化（3 条）`，右卡渲染 `近90天已扫描 15 条资讯，未发现明显隐蔽利空` | **PASS（含发现并立即回归修复）** |

## 3. 验收报告独立回测核验
- **主机核验截图证据**：[final_step_601.png](file:///C:/Users/Admin123/.gemini/antigravity/brain/2a53bf04-0ef8-4b44-af4c-196c6ca76a4e/browser_evidence/da37304e-0166-4e3b-8379-42c2d10dde14/final_step_601.png)（Host 核验源 `http://127.0.0.1:7070`，无阻断）。
- **实时线上响应复核**：独立校验 `GET /api/ai-brief/watchlist-digest` 返回 `HTTP 200` + `watchlist_total=35` + `cached=true`。
