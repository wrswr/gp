# Lumo Trade · UI 全量清理、单一产品宇宙收敛与冷血静态审计回执

> 日期：2026-12-31  
> 分支：`gp/dev`  
> 自动化冷血审计脚本：[ui_static_audit.py](file:///e:/lumo-trade/scripts/ui_static_audit.py)（运行 `python scripts/ui_static_audit.py` 一键复现）

---

## 一、核心整改（针对《UI展示逻辑全量审计》高严重度项逐一清零）

### 1. 彻底收敛为「单一产品宇宙」（物理删除 10 个遗留/冲突页面与 5 条旧路由）
- **物理删除冲突宇宙文件**：
  - 演示/玄学宇宙：`webui/gann_square_chart.html`、`webui/gann_time_space_forecast.html`、`webui/templates/market_particles.html`、`webui/templates/index.html`（Kronos 120日点预测）
  - 假门禁/付费源：`webui/templates/activation.html`、`webui/templates/jvquant_settings_panel.html`、`webui/static/lumo_jvquant_settings.js`
  - desktop 旧综合分/自动跟单第二宇宙：`webui/templates/desktop.html`、`webui/static/lumo_desktop_app.js`、`webui/static/lumo_desktop_shell.js`
- **物理下线冲突路由**（[robyn_app.py](file:///e:/lumo-trade/webui/robyn_app.py)）：`/desktop`、`/desktop/:page`、`/particles`、`/prediction`、`/activate`、`/api/settings/jvquant` 全部移除，实测均返回 HTTP `404`。

### 2. 主页高严重度结论冲突与假状态清零（[stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html)）
- **#1 & #2（`高危回避` 与方向缺失）**：新增 `td.direction === '高危回避'` 专属红色警报分支（`触发硬风控红线 · 高危回避，严禁抄底`），彻底杜绝雷股掉进 `else` 显示「高抛低吸」；后端未产出方向时显示 `待研判`，绝不伪造 `震荡`。
- **#3（编造理由与旧文案）**：移除未核验量能的 `量能达标 · 可结合支撑关注`，改为 `结构偏强 · 结合ATR波动带观察`。
- **#5（轨迹卡互抹）**：`mountCompositeForecastTrack` 改为 `panel.prepend(box)`，不再执行 `panel.innerHTML = ''` 抹掉已有条件路径与归档对账。
- **#6（96 个死 DOM ID 与 `#toast` 死亡）**：清理全部 96 个指向已删除面板的死 JS 引用（`missing_js_id_count: 96 -> 0`），修复 `renderSummary` 抛错（顶部 `#modelStatus`、`#moduleStatus`、`#lastUpdated` 恢复实时刷新），补回 `<div id="toast">` 让全站提示恢复工作。
- **#7 & #8（假护盾与空红线假已核验）**：移除 `#kpiShieldCard` 静态「6条硬规则 / 排雷护盾运行中」，点击改为展开真实 `#researchHealthWatchdogPanel`；`reviewRedlineStatusText()` 当 `items.length === 0` 时明确返回 `未核验（缺少红线明细）`，并对 `evidence_status !== 'verified'` 项明确提示未核验数量。
- **#12 & #15（冻结窗统一与高危回避不刷方向命中）**（[forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py)）：`_is_before_next_open` 统一收紧至 `09:20`（与 `09:20:00` 集合竞价前截止窗 100% 一致）；`高危回避` 不再计入方向命中率分母，防止排雷效果虚增方向战绩。
- **#14–#17 & #19（主表方向列与诚实战绩卡）**：主表新增 **`方向 / T+1参考`** 列；战绩卡明确展示 **`T+1 历史复盘（中性带 ±1.0%）`**、已复盘/总预测分母与同分母 5 日动量基线；明确标注 `T+2/T+3 为参考推演，非独立样本`。

---

## 二、三轮独立验证结果

| 轮次 | 验证方式 | 真实结果 |
| :--- | :--- | :--- |
| **第 1 轮** | 对方同款冷血全仓静态审计 + 单元测试 | `python scripts/ui_static_audit.py`：**`pass: true`**（`legacy_files_remaining: []`、`legacy_routes_remaining: []`、`missing_js_id_count: 0`、`failed_semantic_checks: []`）；`node --check` 全部 3 个内联脚本 0 语法错误；`unittest` **13/13 PASS**。 |
| **第 2 轮** | 实时容器路由与接口核验 | `/desktop`、`/particles`、`/prediction`、`/activate` 均返回 **HTTP 404**；`/` 返回 HTTP 200；`/api/market/watchlist-print-summary` 返回 36 只完整汇总（基准日已更新至 `2026-12-31`）；`/api/system/research-health` 返回 HTTP 200。 |
| **第 3 轮** | 实时浏览器全流程巡检（两轮抓 Bug + 复测清零） | 首轮抓出 4 处清理死代码残留引用（`lumo_jvquant_settings.js` 404、`metaEl`、`saveWatchAutoArchive`、`renderQuickIntel`）与 `sampleTimer`/`loadStockPushBoard`；全部修复重建后复测：**Console 报错 0、Page 报错 0、HTTP `>=400` 0**、`#modelStatus`/`#moduleStatus`/`#lastUpdated` 实时更新、36 只打印汇总表正常弹出（36/36 行）、主表含 `方向 / T+1参考` 列、三日卡片显示 `ATR波动下沿/上沿（参考）` 与 `T+1 历史复盘（中性带 ±1.0%）`，全页 0 `NaN`/`undefined`。 |
