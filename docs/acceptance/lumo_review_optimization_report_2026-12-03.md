# Lumo Trade 研判优化与 W哥候选机制融合完成报告（2026-12-03）

> **执行范围**：承接 Codex 交接任务（[codex_handoff_2026-12-03.md](codex_handoff_2026-12-03.md)），完成运行态阻塞根因定位、E 盘安全垃圾清理、接口性能修复、W哥 3 项可量化研判机制工程落地、20,621 条实证只读回测及全量隔离回归。  
> **安全边界**：零侵入已冻结的 `daily-p0-v1` 与正式 70/20/10 研判权重；未覆盖工作区既有未提交修复；因 C 盘仅剩 ~0.01–0.06 GB，严格遵守交接纪律未贸然构建或重启 Docker 容器。

---

## 一、已完成修复与产出清单

### 1. 运行态阻塞根因定位与接口优化
- **已查明根因**：
  - `eod_collector_control.json` 已处于 `enabled: false`（安全暂停）；
  - 主页 `/` 本身仅耗时 569 ms（200，548 KB），但 `/api/prediction-history` 单次返回 **6.05 MB** JSON 耗时 **7,995 ms** 且每次请求均全量 `read_text + json.loads`；`/api/jobs` 在旧容器中读取 119.44 MB 的 `webui_jobs.sqlite` 导致 5s 超时（新工作区 `webui/core.py` 已改用 `list_recent_summaries` 解决，待重建生效）；`docker compose ps` 卡死系 C 盘空间耗尽引起。
- **已落地修复**：
  - [webui/services/prediction_history_service.py](../../webui/services/prediction_history_service.py)：新增 `(st_mtime_ns, st_size)` 内存缓存与写后刷新机制，避免重复请求反复全量读取和解析 6 MB JSON，且返回深拷贝防止外部调用污染缓存。
  - 核验确认 `scripts/auto_backtest.py` 已处于 `applied: False, proposal_only: True` 保护态，且 `chase_risk` 已从 `factor_dims` 移除，无需重复改动。

### 2. E 盘安全垃圾清理
- 已清理 `E:\lumo-trade\lab_tmp\`（156,041 个临时文件）与 `E:\lumo-trade\_t\`，E 盘可用空间由 **30.71 GB 提升至 37.61 GB（+6.90 GB）**。

### 3. W哥 3 项可量化机制落地与风控层安全接入
- **新增独立候选因子模块**：[analysis/factors/daily_structure.py](../../analysis/factors/daily_structure.py)（`daily-p1-structure-v1`，零 pandas、纯确定性、严格 fail-closed）：
  1. 20 日 / 60 日 TPO 近似价格-时间价值中枢（POC / `va_low` / `va_high` / 位置状态 / 5 日支撑上移幅度）；
  2. TD 九转（`D9` / `U9`）+ MACD DIF 背离钝化跨日状态机（`none` / `left_passivation` / `passivation_broken` / `structure_confirmed`）与硬失效防守价；
  3. 20 日前高缩量滞涨（`resistance_low_vol_stall`）与急跌量价分类（`low_vol_panic_drop` / `high_vol_distribution_drop`）。
- **只读实证回测**：[scripts/eval_daily_structure_candidates.py](../../scripts/eval_daily_structure_candidates.py) 在 `runtime/data/lumo_data.sqlite`（`mode=ro`，沪深主板 150 只股、20,621 条 PIT 观测，剔除次日一字涨停，扣 0.20% 双向成本）实测产出 [W哥候选因子实证回测报告_2026-12-03.md](../research/W哥候选因子实证回测报告_2026-12-03.md)：
  - `tpo60:above_va`（n=3,827）：T+5 胜率 **42.36%**、扣费净均值 **-0.545%**（vs `tpo60:below_va` 51.10% / +0.296%，强单调高位风控信号）；
  - `bottom:left_passivation`（n=143）：T+5 胜率 **55.24%**、净均值 **+0.606%**；`top:left_passivation`（n=74）：T+5 胜率 **44.59%**、净均值 **-0.832%**；
  - `resistance_low_vol_stall`（n=416）：T+5 胜率 **44.23%**、中位数 **-0.425%**。
- **风控层无侵入接入**：[analysis/short_heat_assessment.py](../../analysis/short_heat_assessment.py) 新增可选 `details["structure_factors"]` 消费，仅在传入该字段时输出上述已实证验证的 3 类风控线索（`tpo60:above_va` 高位区、`resistance_low_vol_stall` 合并入 `price` 组去重、`top_structure_state` 独立入 `structure` 组），未传入时输出与原版逐字段一致。

---

## 二、验收测试结果（全绿）

所有测试均使用 `E:\lumo-trade\runtime\tmp` 作为隔离临时目录与测试库：

1. **隔离 pytest 回归（8 个测试文件，含无效 `SSLKEYLOGFILE` 故障注入）**：
   - `tests/test_daily_structure_factors.py`（新增，5 用例）
   - `tests/test_review_optimizations_20261203.py`（新增，2 用例）
   - `tests/test_decision_score_completion_contract.py`
   - `tests/test_review_evidence.py`
   - `tests/test_daily_candidate_slot_service.py`
   - `tests/test_legacy_partial_score_display.py`
   - `tests/test_review_no_invented_evidence.py`
   - `tests/test_risk_opportunity_engine.py`
   - **结果**：**`66 passed, 5 subtests passed in 20.95s`**。
2. **页面 Node 脚本回归**：
   - `node tests/review_home_regression.cjs`：**PASS**
   - `node tests/quick_review_processing_error.cjs`：**PASS**
3. **代码格式与差异检查**：`git diff --check` 针对本轮所有新增与改动文件退出码 **0**。

---

## 三、待用户配合的唯一阻塞项（上线前）

- **释放 C 盘空间**：当前 C 盘仅剩 ~0.01–0.06 GB，导致 Docker Desktop 后端挂起。待 C 盘释放足够空间（建议 ≥ 5–10 GB）后，再按以下顺序完成在线服务部署与 `600460` / `002617` / `600418` 单股端到端验收：
  1. 确认 `runtime/config/eod_collector_control.json` 仍为 `"enabled": false`；
  2. 执行 `docker compose up -d --build --no-deps lumo-trade`；
  3. 执行 `docker compose ps` 与单股四项指标验收。
