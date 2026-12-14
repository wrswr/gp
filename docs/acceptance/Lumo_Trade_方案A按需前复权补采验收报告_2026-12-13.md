# Lumo Trade 方案 A（手动研判按需前复权核验补采）测试与验收报告

- **验收日期**：2026-12-13
- **验收对象**：任意 A 股手动页面研判按需拉取并核验前复权日线（以 `002242` 九阳股份、`000001` 平安银行、`600460` 士兰微为代表）
- **改动文件**：
  - `data_store/review_qfq_fallback.py`：新增 `_expected_sessions_from_calendar`（支持本地无历史 QFQ 行的冷启动个股）与 `ensure_verified_qfq_for_review`（按需顺序核验并写入 `baostock-qfq-reconciled-v1` 不可变观测批次；已完整本地股零网络请求直接返回 `already_complete`）。
  - `webui/core.py`：在 `_run_batch_analysis_job` 中仅对非 PIT、非历史回放（无 `history_end`）、非全市场扩展扫描的手动页面研判开启 `allow_on_demand_market_fetch=True`，在进入 `BatchProcessor` 前执行 `ensure_verified_qfq_for_review`，并将 `allow_market_fetch=allow_on_demand_market_fetch` 传入 `BatchProcessor`。

---

## 一、三轮不同视角深度自测结果

### 第 1 轮：核心主路径与数据完整性（`002242` 九阳股份端到端）
- **测试入口**：`POST /api/batch-analysis/start`（`{"stock_codes": ["002242"]}`），任务 ID `b9273433ba33`。
- **结果**：**PASS**
  - **SQLite `ohlcv_observation_batch` 核验入库**：写入 `('baostock', 'known', '2024-12-11 00:00:00', '2026-12-11 00:00:00', 486, 'baostock-qfq-reconciled-v1')`（前复权基准 `front_adjusted_as_of_2026-12-11`，经当日独立 raw 锚点与非 ST/正常交易状态核验）。
  - **阶段 1/2 批处理**：采集成功 `1/1`，评分完成 `1/1`（0 通过、1 未通过、`0 异常`；`processing_status = 风险红线拦截`）。
  - **短线数据驱动输入**：`short_term_data_driven.input_data.status == 'available'`，`source == 'baostock'`，`bar_count == 486`，`data_as_of == '2026-12-11'`，`verified_contract == True`，`coverage_status == 'complete'`。
  - **日线候选复核归档**：`requested_units=1, terminal_units=1, blocked_data=0, protocol_broken=0, run_failed=0`；正式 B0 零漂移基线 `zero-return-b0-v1` 已归档（`forecast_status='available'`, `forecast_persistence_status='saved'`）。

### 第 2 轮：边界条件、滞后股升级、缓存命中与 PIT 隔离
- **滞后/未核验股按需升级（`000001` 平安银行）**：**PASS**
  - 升级前本地仅存在 `2026-12-01` 的 `unknown` 批次；调用 `ensure_verified_qfq_for_review(['000001'])` 后成功写入 `baostock-qfq-reconciled-v1`（486 根日线，截至 `2026-12-11`），`_load_local_pit_bars_for_short_term('000001')` 立即返回 `status='available', verified_contract=True, data_as_of='2026-12-11'`。
- **已有完整本地股缓存命中（`600460` 士兰微）**：**PASS**
  - `ensure_verified_qfq_for_review(['600460'])` 返回 `already_complete=1, written=0, failed=[]`，零网络请求。
- **PIT / 历史回放 / 全市场扩展隔离与单元测试**：**PASS**
  - `pit_mode=True`、`history_end` 非空、`market_expansion_codes` 非空三种场景 `allow_on_demand_market_fetch` 均为 `False`。
  - `tests/test_review_page_local_qfq_only.py` 对应 `allow_fetch=False` 门禁测试及前端回归脚本 `tests/review_home_regression.cjs`、`tests/quick_review_processing_error.cjs` 全部通过。

### 第 3 轮：用户视角实时浏览器全页面验收（`http://127.0.0.1:7070/`）
- **测试入口**：实时浏览器在 `1440×900` 视口下输入 `002242` 点击「研判个股」，生成任务 `6f096d224adb`。
- **结果**：核心功能与数据链路 **PASS**（含 1 项已知窄容器表格横向溢出提示）
  - **页面健康度**：Console 报错 `0`，HTTP >= 400 请求 `0`（50 个请求全部正常），页面文本 `NaN` / `undefined` 均为 `0`。
  - **主表展示**：`002242` 九阳股份正常展示前复权日线 `486` 根（`baostock` · 截止 `2026-12-11`）、`short_term_data_driven` `available 1/1`、处理异常 `0`、无「缺少行情 / 评分异常」。
  - **交互与抽屉**：
    - `查看走势` / `收起走势`：正常渲染 `2026-12-09`、`2026-12-10`、`2026-12-11` 实际日线与未来 3 根 B0 基准线。
    - `依据`：正常展开技术面与待核验材料明细（1186 字）。
    - `平台观点`：请求 `/api/platform-ratings/002242` HTTP 200，正常展开新浪/同花顺机构评级（2547 字）。
    - `报告`：正常触发 `九阳股份-002242-研判报告-2026-12-13.html` 报告生成，无卡死无报错。
  - **已知非阻塞边界**：
    1. T4 候选模型未配置、Kronos 未加载（当前正式预测输出为 `zero-return-b0-v1` 零漂移基线），属模型配置现状，非行情缺失。
    2. 代理浏览器实际渲染主体宽 `914px` 时，主表第 9 列按钮（`平台观点`）与三日基线槽位表存在容器内横向滚动条，不影响功能与数据正确性。

---

## 二、验收报告独立回测记录
- **回测方式**：独立查询实时 SQLite（`lumo_data.sqlite`）与实时 API（`/api/jobs/b9273433ba33`、`/api/jobs/6f096d224adb`），逐项核对 `002242`、`000001` 的 `baostock-qfq-reconciled-v1` 批次状态、行数、截止日期、短线输入状态与 `blocked_data=0` 计数。
- **回测结论**：报告中所有通过项、数值与线上实际状态 100% 一致。
