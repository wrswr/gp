# Lumo Trade 全站客户视角体验审查与修复验收报告

- **日期**：2026-12-28
- **审查范围**：顶部主导航全部 5 个页面 + 后台配置页（`http://127.0.0.1:7070/`）
  1. 分析首页（`/`）
  2. 市场总览（`/desktop/overview`）
  3. C6 历史研究（`/research/c6`）
  4. 量化模型（`/desktop/workbench#quantModels`）
  5. 报告库（`/desktop/reports`）
  6. 后台配置（`/desktop/settings`）
- **核心结论**：**全部 6 个页面通过客户视角体验验收**。全站 Console 报错 `0`、Page 报错 `0`、HTTP ≥ 400 为 `0`、原生 `alert()` 报错弹窗 `0`，16/16 项核心单元测试通过，`lumo-trade` 容器内存稳定在 `411.1 MiB / 1.861 GiB (21.57%)`。

---

## 一、初检发现的全部客户体验缺陷与修复清单

| 所属页面 | 发现问题（初检 / 第3轮复测） | 修复措施 | 涉及文件 | 复验结果 |
| :--- | :--- | :--- | :--- | :--- |
| **分析首页** `/` | 顶栏“最新报告”无报告时仍显示 `href="#" target="_blank"`，点击新开重复首页 | 默认 `display:none`，仅当存在有效非 `#` 报告 URL 时才显示 | `webui/templates/stock_analysis_home.html` | **PASS** |
| **分析首页** `/` | 000538 三日预测图“压力 59.74”与右侧预测点“59.63/待补线”重叠；Y 轴刻度压住“收58.28” | 增加防碰撞检测（距离 < 22px 时自动移至左侧）+ 白色描边光晕 + 锚点右移 | `webui/templates/stock_analysis_home.html` | **PASS** |
| **分析首页** `/` | 图表下方暴露原始英文码 `label_unmatured:3` | 映射为中文“尚在3日验证期内（未到期）（3天）” | `webui/templates/stock_analysis_home.html` | **PASS** |
| **分析首页** `/` | “数据检查”饼图中心“23 项 / 点击扇区查看”直接压在深色扇区上难以辨认 | 中心增加白色内圆（`r=46`）升级为清晰环形图 | `webui/templates/stock_analysis_home.html` | **PASS** |
| **分析首页** `/` | “形态搜股”弹窗在 `973x792` 窄视口下，手绘画布压住工具栏及下方卡片边框 | 窄屏改为 `flex-direction: column; overflow-y: auto`，画布高度收缩至 `240px` 并加 `flex-shrink: 0` | `webui/templates/stock_analysis_home.html` | **PASS** |
| **市场总览** `/desktop/overview` | 顶部徽章仍显示虚假的 `TuShare 已配置` | 改为 `AI 已配置 · 免费行情源已就绪` | `webui/static/lumo_desktop_app.js` | **PASS** |
| **市场总览** `/desktop/overview` | 顶部“上证指数”KPI 卡片显示 `-- / 指数接口暂不可用`，与下方指数风向自相矛盾 | `_build_market_dashboard` 兜底读取 `_market_pulse_index_quotes(['sh000001'])` 的 `close / pct_chg`，实时显示 `3553.67 (-0.11%)` | `webui/core.py` | **PASS** |
| **市场总览等控制台页** | 左侧栏残留“知识网研判”（点击报 `Research authentication required`）；缺少返回首页按钮；底部双浮层遮挡页脚 | 移除“知识网研判”入口；顶栏新增 `← 分析首页`；`.content` 增加 `padding-bottom: 112px` | `webui/templates/desktop.html`, `webui/static/lumo_desktop.css` | **PASS** |
| **C6 历史研究** `/research/c6` | 顶部缺少主导航；状态徽章暴露英文 `not_confirmed` | 补齐 5 项统一主导航；文案改为中文“研究状态：历史回放待验证（仅供参考）” | `webui/templates/c6_research.html` | **PASS** |
| **量化模型** `/desktop/workbench#quantModels` | 切换历史快照（`run_id=5`）触发 **HTTP 500** 导致前端 `JSON.parse` 报错；点击“导出Excel”触发 **HTTP 500** 暴露 Python `AttributeError` | 修复 `/api/opportunity-canvas` 与 `/api/opportunity-canvas/export`：缺失已下线执行器时稳定返回 HTTP 200 合法 JSON 及友好 toast 提示 | `webui/robyn_app.py`, `webui/static/lumo_desktop_app.js` | **PASS** |
| **量化模型** `/desktop/workbench#quantModels` | 锚点跳转 `#quantModels` 被吸顶栏遮挡；“机会挖掘 / 量化模型 / 投资机会”3 处空态按钮点击触发 **HTTP 410** + 原生 `alert()` | 增加 `scroll-margin-top: 92px`；全部 3 处替换为“前往分析首页”引导链接（全页 217 个按钮/链接 0 残留 410） | `webui/templates/desktop.html`, `webui/static/lumo_desktop.css`, `webui/static/lumo_desktop_app.js` | **PASS** |
| **报告库** `/desktop/reports` | 顶栏冗余 `📊 报告库` 按钮；底部“生成机会报告”触发 **HTTP 410**；暴露“降级run = quant_score=0 ... 污染样本”黑话 | 报告库页隐藏冗余按钮；替换 410 按钮为“前往分析首页”；改写为清晰中文说明 | `webui/templates/desktop.html`, `webui/static/lumo_desktop_app.js` | **PASS** |
| **后台配置** `/desktop/settings` | 仍残留已下线的 `TuShare 数据源` 表单 | 替换为“免费行情数据源（Baostock + 新浪/东财）”说明卡片，并对 JS 绑定做空值安全保护 | `webui/templates/desktop.html`, `webui/static/lumo_desktop_app.js`, `webui/core.py` | **PASS** |
| **分析首页** `/`（盘后综合批次） | 16:30 旧快照导致 `QFQ行情核验 0 / 综合就绪 0`，首页铺开 36 行“前复权日线不完整或未核验” | `_refresh_cutoff()` 增加本地 `ohlcv_observation_batch` 当日最新已核验落库时间识别；首页收敛为单行状态条 + 新增“重新核验/重跑批次”快捷按钮 + 明细默认折叠 | `webui/services/eod_portfolio_review.py`, `webui/templates/stock_analysis_home.html` | **PASS**（已实测跑通 **`36/36` 全部归档就绪，待处理 `0`**） |

---

## 二、三轮不同视角深度自测记录

### 第 1 轮：核心主路径、单元测试与后端路由完整性
- **单元测试**：`tests/test_p0_1_2_3_catalyst_and_replay.py` 等 5 个测试集共 **16/16 项 PASS**（`0.280s`）。
- **语法与静态校验**：`node --check webui/static/lumo_desktop_app.js`（退出码 `0`）；`python -m py_compile webui/core.py webui/robyn_app.py`（退出码 `0`）。
- **全站 6 页面 & 原 500 接口探测**：
  - `/`, `/desktop/overview`, `/research/c6`, `/desktop/workbench`, `/desktop/reports`, `/desktop/settings` 均返回 `HTTP 200`。
  - `GET /api/opportunity-canvas?run_id=5` 返回 `HTTP 200` 合法 JSON；`POST /api/opportunity-canvas/export` 返回 `HTTP 200` 友好提示 JSON。

### 第 2 轮：边界条件、并发安全、内存与无 Tushare 校验
- **异常参数与并发**：并发请求 `/api/opportunity-canvas?run_id=999999`、`run_id=bad_id`、`/api/stock/forecast-track?code=000538&days=15` 均返回 `HTTP 200`，无锁死、无 500。
- **容器资源**：`lumo-trade` 运行内存 `411.1 MiB / 1.861 GiB (21.57%)`，远低于 OOM 警戒线。
- **无 Tushare 隔离**：容器内 `import tushare` 抛出 `ModuleNotFoundError`。

### 第 3 轮：全站 6 页面真实客户视角浏览器巡检与收尾复验
- **初轮全站巡检**：覆盖 `1280x800` 与 `973x792` 双视口，18 项直接 PASS，同时抓出 3 处收尾瑕疵（上证指数 `close/pct_chg` 字段名差异、工作台左侧空态最后一颗 410 按钮、`973x792` 形态搜股画布高度）。
- **修补重建后最终复验**：上述 3 项全部 **PASS**，复验期间 **Console error = 0、HTTP >= 400 = 0、native alert() = 0**，工作台全部 217 个按钮/链接 0 残留 410 入口。

---

## 三、如实说明的已知边界（未掩饰）
1. **控制台旧页定位**：`市场总览`、`量化模型`、`报告库` 属于早期全市场扫股控制台遗留页。目前系统已按用户要求下线全市场扫股、聚焦于 `分析首页` 的 36 只自选股五支柱研判；本次已确保这些旧页**零报错、零 410/500、零 TuShare 残留、一键回分析首页**，但旧全市场机会表本身不再产生新记录。
2. **C6 历史研究定位**：`C6 历史研究` 是离线 Qlib 历史回放对照实验室，已明确标注“离线研究对照，非实盘推荐”；其中的“只读评估本机归档”会对 2521 条历史归档逐条评估，耗时较长，日常看盘无需点击。
