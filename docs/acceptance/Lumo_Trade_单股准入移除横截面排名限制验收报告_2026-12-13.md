# Lumo Trade 单股准入移除横截面排名限制验收报告

- **验收日期**：2026-12-13
- **验收目标**：移除“单测 1 只股（或 < 20 只小批次）因未生成横截面排名而被强制拦截”的硬限制；单股符合条件时可独立通过准入，多股批次有有效横截面分位时仍按 `min_rank_percentile` 门槛校验，非有限/越界异常分位继续 fail-closed。
- **改动文件**：
  - `webui/services/stock_push_service.py`：更新 `assess_review_admission()` 的 `cross_sectional_rank` 校验逻辑。
  - `tests/test_review_admission.py`：新增单股无横截面排名通过、小批次（5 只）有效分位通过及异常分位 fail-closed 测试用例。

---

## 一、三轮深度自测结果

- **第 1 轮（核心准入逻辑与单元测试）**：**PASS**
  - `python -m unittest tests.test_review_admission -v` 全部 `7/7` 通过；
  - `node tests/review_home_regression.cjs` 与 `node tests/quick_review_processing_error.cjs` 全部通过。
- **第 2 轮（实时 API 多股与边界核验）**：**PASS**
  - 实时查询 `/api/jobs/e0e104bb7a2e`（`002242`）、`/api/jobs/6b3e21d4ce7e`（`000001`）与最新任务 `/api/jobs/4b8789e116c3`（`002242`），`admission.checks.cross_sectional_rank` 均为 **`True`**，`reasons` 中已无 `KG 同模型、同锚点横截面排名未生成或覆盖不足`。
- **第 3 轮（用户视角实时浏览器全页面验收，`1440×900`）**：**PASS**
  - 刷新 `http://127.0.0.1:7070/` 打开最新 `002242`（`4b8789e116c3`）主表与「研判链」面板，全页面「KG 同模型、同锚点横截面排名未生成或覆盖不足」出现次数为 **`0`**；
  - Console 报错 `0`，HTTP >= 400 `0`，`NaN` / `undefined` 均为 `0`。

---

## 二、验收报告独立回测
经独立实时查询 `/api/jobs/4b8789e116c3` 与 `/api/jobs/6b3e21d4ce7e`，逐项核对 `admission.checks.cross_sectional_rank == True` 及 `reasons` 无横截面拦截文案，报告与线上实际状态 100% 一致。
