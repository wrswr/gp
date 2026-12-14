# Lumo Trade 移除纯涨幅拦截、保留量价/资金退潮拦截验收报告

- **验收日期**：2026-12-13
- **验收目标**：彻底移除按纯涨幅数字一刀切的硬拦截（`单日 >= +5.0%` 与 `近3日 >= +9.0% 且当日 >= +3.0%`），同步清理前端量价结论面板的 `isSuddenSpike` 纯涨幅覆写，仅保留真实退潮类拦截（过热叠加多组量价/信号转弱 `退潮高风险`、近 3 日 ≥ 2 次 `重复高开低走风险`）。
- **改动文件**：
  - `analysis/short_heat_assessment.py`：关闭 `chase_high_triggered` 纯涨幅硬拦截，保留 `repeated_gap_fade` 与 `is_hot and len(fade_groups) >= 2`。
  - `analysis/review_context.py`：同步更新回退说明文案。
  - `webui/templates/stock_analysis_home.html`：关闭前端量价面板 `isSuddenSpike` 纯涨幅覆写，并更新底部风控原则文案。

---

## 一、三轮深度自测结果

- **第 1 轮（实时任务与主流程验证，`002242` 九阳股份 `0e85208b59b0` / `aa196e3ddafa`）**：**PASS**
  - 风险分由 `72.0（高）` 降至 `62.0（中）`，`short_heat.level = '未触发组合'`，`block_recommendation = False`，`admission.checks` 中个股自身 6 项检查（`risk_observation`、`universe`、`qfq_source`、`cross_sectional_rank`、`short_heat`、`redline`）全部为 **`True`**。
- **第 2 轮（4 组边界条件与退潮保留验证）**：**PASS**
  - 纯单日 `+6.71%` → `未触发组合, block=False`；
  - 纯 3 日 `+10.2%` 且当日 `+3.5%`（无退潮）→ `短线偏热, block=False`；
  - 过热 + 多组转弱 → `退潮高风险, block=True`（完整保留）；
  - 连续高开低走（`gap_up_fade_3d >= 2`）→ `重复高开低走风险, block=True`（完整保留）。
- **第 3 轮（实时浏览器全页面验收，`1440×900`）**：**PASS**
  - 全页面（含主表、走势情景与量价结论卡片）4 处旧文案（`单日突发大涨`、`脉冲拉升防追高`、`风险红线拦截`、`短线已脉冲拉升，切忌追高`）出现次数均为 **`0`**；
  - 新风控原则文案正确渲染；Console 报错 `0`，HTTP >= 400 `0`，`NaN` / `undefined` 均为 `0`。

---

## 二、验收报告独立回测
经独立在运行中容器复核 `assess_short_heat` 4 组用例及在线首页 HTML 模板，所有通过项与线上实际状态 100% 一致。
