# Lumo Trade DeepSeek-V3 大模型接入验收报告（2026-12-13）

## 1. 接入范围与安全设计
- **密钥安全存储**：DeepSeek API Key 落盘在容器持久化卷 `/data/user/data/llm_config.json`（权限 `0600`），**零硬编码进任何源码或 Git 仓库**，且状态接口绝不返回密钥字段。
- **核心服务**：[ai_brief_service.py](file:///e:/lumo-trade/analysis/ai_brief_service.py)
  - 基于 100% 本地真实数据（中文名、最新前复权行情、排雷引擎结果、持仓调仓体检、近 90 天关联公告/新闻）调用 DeepSeek-V3（`deepseek-chat`）输出严格 JSON：立场定调、一句话核心总结、3 句话人话研判简报、隐蔽公告排雷、核心正催化。
  - 内置 SQLite 当日缓存表 `ai_brief_cache`，同日同股二次查询 `< 50ms` 零 token 消耗，并支持前端「强制刷新」。
- **后端 API**：[robyn_app.py](file:///e:/lumo-trade/webui/robyn_app.py) 新增 `GET /api/ai-brief/status`、`POST /api/ai-brief/analyze`。
- **前端交互**：[stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html) 在核心决策工作台新增第 ④ 区 `#aiBriefBox`（「DeepSeek-V3 人话研判简报与隐蔽公告排雷」），并在每张持仓体检卡片右上角新增一键 **`AI简报`** 快捷按钮。

## 2. 三轮多角度深度自测记录
| 轮次 | 测试视角 | 执行内容与真实结果 | 结论 |
|---|---|---|---|
| **第 1 轮** | 真实大模型链路与缓存闭环 | `GET /api/ai-brief/status` 返回 `HTTP 200`、`configured=true` 且不含 `sk-`；`POST /api/ai-brief/analyze` 实测 `000538`（云南白药）成功调用 DeepSeek 生成结构化 3 句话简报 + 隐蔽风险 + 核心催化（扫描 12 条近 90 天资讯，仅耗 `1,127 tokens`）；二次查询立即命中当日缓存 `cached=true` | **PASS** |
| **第 2 轮** | 边界条件、异常输入与语法安全 | 非法代码 `abc` 规范返回 `HTTP 400`；`python -m py_compile` 与 Node 全量内联 JS 语法零错误 | **PASS** |
| **第 3 轮** | 真实浏览器用户视角全流程实测 | 1440×900 强制刷新：Console 报错 `0`、HTTP >= 400 为 `0`、`NaN/undefined` 为 `0`；`#aiBriefBox` 正常显示 `已接入 DeepSeek-V3 (deepseek-chat)`，输入 `000538` 点击「生成 AI 简报」完整渲染绿色立场胶囊 `偏多跟踪`、一句话定调、3 条编号简报及左右并排的隐蔽风险红框与正催化绿框，排版清晰无挤压 | **PASS** |

## 3. 验收报告独立回测核验
- **主机核验截图证据**：[final_step_572.png](file:///C:/Users/Admin123/.gemini/antigravity/brain/2a53bf04-0ef8-4b44-af4c-196c6ca76a4e/browser_evidence/da37304e-0166-4e3b-8379-42c2d10dde14/final_step_572.png)（Host 核验源 `http://127.0.0.1:7070`，无阻断）。
- **实时线上响应复核**：独立校验 `/api/ai-brief/status` 返回 `HTTP 200`、`configured=true`、零密钥泄漏。
