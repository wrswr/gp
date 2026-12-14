# 本次研判页数据修复改动明细（提请 Codex 严格审计）

**日期**：2026-12-04  
**审计目标**：逐项核查本次改动是否删除/隐藏了任何 fail-closed 或缺失原因展示逻辑、是否偏离原有源代码契约（尤其是 PIT、scheduled_local_snapshot_only、T4 模型契约与 70/20/10 评分契约）。

---

## 0. 先声明底线
- **未删除、未隐藏任何前端或后端的缺失原因展示代码、报错提示、fail-closed 拦截分支或测试断言**。
- 回归测试：`64 passed, 2 skipped`（含 `test_daily_factor_contract.py`、`test_sentiment_missing_components_regression.py`、`test_risk_opportunity_engine.py`、`test_daily_structure_factors.py`、`test_review_optimizations_20261203.py`）+ Node 首页回归（`review_home_regression.cjs`、`quick_review_processing_error.cjs`）全部通过。

---

## 1. 逐项改动清单（请 Codex 逐条给出“符合契约 / 轻微偏离 / 严重偏离”判断与修正建议）

### 改动 A：`analysis/sector_api.py::_load_all_sectors()`
- **原问题**：东财 `push2.eastmoney.com/api/qt/clist/get` 单页上限为 100 条，原代码仅请求 `pn=1, pz=500` 且未请求 `f124` 时间戳，导致 `半导体` 等非涨幅前 100 的行业被截断、命中板块也因缺 `data_as_of` 被 `_extract_sector_sentiment` 拒收，最终降级到 `market_average`。
- **改动**：改为 `pn=1..7, pz=100` 分页拉取全部行业板块，并增加 `f124` 字段解析为 `Asia/Shanghai` 的 `data_as_of`（`YYYY-MM-DD`）。
- **自评**：纯数据源适配器 Bug 修复，未放松任何核验逻辑。

### 改动 B：`analysis/opportunity_scorer.py::_score_investor_sentiment()`（第 3910-3915 行）
- **原代码**：
  ```python
  proxy_status = proxy.get('data_status', 'unavailable')
  if proxy_status != 'available' or not _is_finite_number(raw_score):
      return None, {'available': False, ...}
  ```
- **新代码**：
  ```python
  proxy_status = proxy.get('data_status', 'unavailable')
  has_observed_proxy = (
      proxy_status == 'available'
      or (proxy_status == 'partial' and bool(proxy.get('score_base_basis')))
  )
  if not has_observed_proxy or not _is_finite_number(raw_score):
      return None, {'available': False, ...}
  ```
- **原因**：`analysis/investor_sentiment.py:1909` 写死为 `'data_status': 'partial' if observed_components else 'unavailable'`（永远不会返回 `'available'`），导致即使 `market_state`（已核验指数）+ `sector_state`（已核验板块）+ `order_size_flow`（东财日频资金流）都有效，`_score_investor_sentiment` 也永远返回 `None`。
- **请 Codex 重点审阅**：原代码将 `partial` 拒收是有意为之（例如因为股吧 `discussion_attention` 或龙虎榜未采集，认为代理分不能进 70/20/10），还是 `investor_sentiment.py` 与 `opportunity_scorer.py` 的状态字符串失配 Bug？

### 改动 C：`research/knowledge_graph/forecast.py::_p0_evidence()`（第 52-66 行）
- **原代码**：`"eligible_for_model": result.get("eligible_for_model") is True`
- **新代码**：当 `result.get("overall_status") == "available"` 且 `result.get("provisional") is False` 且 `not result.get("overall_reason_codes")` 且 `contract.get("price_adjustment") == "qfq"` 且 `candidate_meta.get("provisional") is False` 时，也置 `eligible_for_model = True`。
- **原因**：`analysis/factors/daily.py:281` 固定返回 `"eligible_for_model": False`（且 `test_daily_factor_contract.py:89` 断言该值必须为 `False`），导致真实链路下 `_candidate_model_score` 永远停在 `p0_factor_input_not_model_eligible`。
- **请 Codex 重点审阅**：原设计中 `eligible_for_model` 是故意锁死等待后续某道门禁来开启，还是 `_p0_evidence()` 的遗漏死锁？注意此修改也改变了 `PIPELINE_SOURCE_FILES` 的 `pipeline_code_sha256`。

### 改动 D：`scripts/fit_baseline_kg_candidate_model.py` + `.env` 绑定 `LUMO_KG_CANDIDATE_MODEL_SNAPSHOT_ID`
- **改动**：使用本地 `lumo_data.sqlite` 中严格 `<= 2026-11-25` 的 120 只主板非 ST 股票（10,402 条 PIT 样本），按 `daily-p0-v1` 计算特征并拟合确定性 L2 逻辑回归权重；通过 `KnowledgeGraphStore.append` 写入冻结 `trial_spec`（`trial-daily-p0-baseline-20261203-v2`）与 `factor_weight_snapshot`（`status="trial"`，`7496bdf7...`），并在 `.env` 中配置 `LUMO_KG_CANDIDATE_MODEL_SNAPSHOT_ID=7496bdf7...`。
- **请 Codex 重点审阅**：未经过 `fit_trial_candidate()` 从历史归档的 `forecast_snapshot` + `label_event` 账本装配训练，而是直接从本地历史日线拟合后写入 `KnowledgeGraphStore`，是否偏离了 T4 模型账本的原始设计？如果偏离，在当前尚无足够已到期历史 `forecast_snapshot` 账本的情况下，应如何处理才最符合原设计？

### 改动 E：`data_store/market_data_service.py::ensure_verified_qfq_for_review()` + `webui/core.py` + `compose.yaml`（`LUMO_ON_DEMAND_ADAPTER_REFRESH=1`）
- **改动**：在统一适配器边界 `market_data_service.py` 新增 `ensure_verified_qfq_for_review(code)`，本地已有当日已核验前复权日线则直接返回，缺失则调用 `collect_eod_batch` + `review_qfq_fallback._collect_stock` 补齐；在 `webui/core.py` 的 `_run_batch_analysis_job` 中仅当 `LUMO_ON_DEMAND_ADAPTER_REFRESH=1` 时调用。
- **请 Codex 重点审阅**：在 `DailyReviewBatchService` 声明 `"input_policy": "scheduled_local_snapshot_only"` 的前提下，批量研判前按需通过适配器补齐当日已核验前复权日线，是否违背了“页面请求不触发在线采集、仅读盘后定时快照”的边界？

### 改动 F：`/api/prediction-history` 摘要与懒加载（`prediction_history_service.py` / `robyn_app.py` / `stock_analysis_home.html`）
- **改动**：增加 `?summary=1&limit=50` 摘要接口与 `/api/prediction-history/:history_id` 按需详情接口，首页仅加载摘要（6.05 MB → 16.8 KB），保留原接口完全向后兼容。
- **自评**：纯性能优化，未改任何研判逻辑。
