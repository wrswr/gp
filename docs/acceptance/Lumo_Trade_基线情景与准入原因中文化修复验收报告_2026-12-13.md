# Lumo Trade 基线情景与准入原因中文化修复验收报告（2026-12-13）

## 1. 变更范围与根因说明
- **修改文件**：[stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html)
  - `renderDailyCandidateSlotRow`（L5110–5214）：将 `reasonLabels` 从 6 条补齐至覆盖 [quant_contracts.py](file:///e:/lumo-trade/analysis/quant_contracts.py) 全部 37 条静态原因码，新增 `gapStatusLabels` 与 `translateReason()` 支持 `existing_gap_status:*`、`invalid_*`、`*_alias_conflict` 动态前缀/后缀翻译与中文去重，并在原因列增加 `white-space:normal;word-break:break-word;min-width:220px;` 防止横向截断。
  - `customerReviewReason`（L4975–4993）：补充替换 `candidate_model_not_supplied`、`gate_blocked`、`completeness_unknown`、`current_review_existing_gates_not_satisfied`、`data_as_of_not_provided`、`existing_gap_status:*` 为清晰中文。
- **部署状态**：已同步至运行中容器 `lumo-trade` 并重启生效（`HTTP 200`）。

## 2. 三轮多角度深度自测记录
| 轮次 | 测试视角 | 执行内容与真实结果 | 结论 |
|---|---|---|---|
| **第 1 轮** | 全量原因码静态与逻辑覆盖 | 提取 `analysis/quant_contracts.py` 全部 **37 条** 静态 `reasons.add(...)` 代码注入 `renderDailyCandidateSlotRow`，实测 `leaked_count = 0`（37/37 全部翻译为中文，0 条英文泄漏） | **PASS** |
| **第 2 轮** | 边界条件、去重与动态前缀 | 模拟 `002617` 报错场景（含重复 `completeness_unknown`、`existing_gap_status:incomplete_or_blocked`）及异常边界（`existing_gap_status:missing`、`existing_gap_status:weird_gap`、`invalid_close`、`open_alias_conflict`、`""`、`null`），确认去重准确、无 `undefined`/`NaN`、不报错 | **PASS** |
| **第 3 轮** | 真实浏览器用户视角全页面巡检 | 强制刷新 `http://127.0.0.1:7070/`（1440×900），实测输入 `002617`（露笑科技）完成研判（任务 `c6328c0f8e4b`）：Console 报错 `0`、HTTP >= 400 为 `0`、`NaN/undefined` 为 `0`；「本批三日基线情景与候选状态」表横向溢出 `0px`、0 条英文错误码；同时在第 3 轮巡检中发现主表准入列仍残留 `candidate_model_not_supplied`，已立即在 `customerReviewReason` 中补修并回归验证 | **PASS（含第 3 轮发现并立即回归修复）** |

## 3. 验收报告独立回测核验
- **实时线上页面校验**：`GET http://127.0.0.1:7070/` 返回 `HTTP 200`，响应正文同时包含 `completeness_unknown: '历史行情完整度未知` 与 `正式候选模型尚未启用`。
- **主机核验截图证据**：[final_step_484.png](file:///C:/Users/Admin123/.gemini/antigravity/brain/2a53bf04-0ef8-4b44-af4c-196c6ca76a4e/browser_evidence/da37304e-0166-4e3b-8379-42c2d10dde14/final_step_484.png)（Host 核验源 `http://127.0.0.1:7070`，无阻断）。
- **已知边界（如实记录）**：若外部接口未来新增未登记的全新英文原因码，`translateReason()` 会原样回退显示以便排查，不会静默吞错。
