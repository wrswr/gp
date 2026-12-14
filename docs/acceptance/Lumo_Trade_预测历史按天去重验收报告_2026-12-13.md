# Lumo Trade 预测历史按天去重验收报告（2026-12-13）

## 1. 变更范围
- [stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html) `loadPredictionHistory()`：
  - 拉取最近 200 条摘要，按 `created_at` 倒序后以「日期 + 股票代码集合」为键分组，每组只保留最新一条，最多展示 50 组。
  - 顶部提示显示被折叠的重复条数。
  - 仅影响展示，不删除 `prediction_history.json` 中的归档快照。

## 2. 三轮自测
| 轮次 | 视角 | 结果 | 结论 |
|---|---|---|---|
| 第 1 轮 | 线上真实数据 | `/api/prediction-history?summary=1&limit=200` 返回 200 条，含 `result.stocks[].code` | PASS |
| 第 2 轮 | 去重逻辑与 JS 语法 | Node 对线上真实 200 条复算：去重后 49 组、折叠 151 条、无重复组、每组保留项均为组内最新；12-13 九阳股份仅保留 `19:02:54`；内联 JS 语法零错误 | PASS |
| 第 3 轮 | 浏览器用户视角 | 1440×900：Console 0 报错、HTTP>=400 为 0；页面显示「最近 49 次」「已折叠 151 条」；12-13 九阳股份仅 1 条（19:02:54）；49 条中同日同组合重复 0；「查看本次结果」正常展开 | PASS |

## 3. 独立回测
- 第 2 轮脚本独立计算的 49 / 151 / 19:02:54 与浏览器页面实测完全一致。
- 主机截图：[final_step_558.png](file:///C:/Users/Admin123/.gemini/antigravity/brain/2a53bf04-0ef8-4b44-af4c-196c6ca76a4e/browser_evidence/da37304e-0166-4e3b-8379-42c2d10dde14/final_step_558.png)

## 4. 已知边界
- 分组键是「日期 + 股票组合」：同一天研判不同股票会分别保留各自最新一条。
- 若当天较早一条打过分而最新一条没有，较早那条会被折叠（评分数据仍在归档中）。
