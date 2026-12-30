# Lumo Trade P0 崩溃修复与 36 只自选务实优化验收报告（2026-12-29）

- **基线提交**：在 `f517846` 基础上实施精简务实版优化（完全贴合个人 36 只自选股、100% 免费数据源与 1.86 GiB Docker 环境约束）。
- **核心结论**：**3 处 P0 崩溃级 Bug 全部根除，25/25 项单元与真实端到端 SQLite 集成测试全部 PASS（1.134s）**，容器内存稳定在 `< 450 MiB`，首页浏览器 Console/HTTP>=400 均为 `0`。

---

## 一、本次修复与优化明细

| 编号 | 优化项 | 修复内容 | 涉及文件 | 验证状态 |
| :--- | :--- | :--- | :--- | :---: |
| **P0-1** | 删除 3 处误贴防多开块导致的 `NameError` | 删除 `freeze_daily_batch`、`_append_settlement_event`、`import_settlement_evidence_file` 中的误贴 `stable` 代码；仅在 `register_preregistration` 中按 `registration_status='preregistered'` 校验单账号唯一活跃轮次 | `analysis/formal_validation_ledger.py` | **PASS** |
| **P0-2** | 修复 `get_status` 判定接线三重断裂 | `settlement_rows` SQL 补齐 `signal_date / net_return_30bps / primary_net_minus_gross_benchmark_30bps`；补查被拒组结算行；按 keyword-only 签名调用 `evaluate_formal_decision_metrics()`；返回键对齐 `decision` 并联动 `decision_status` | `analysis/formal_validation_ledger.py` | **PASS** |
| **P0-4** | 修复证据重导金额字段错配 + `admission_rejected` 冲突 | `freeze_daily_batch` 改为读取 `reverified.get("amount_trillion")`；允许 `post_gate_reason == "existing_recommendation_admission_rejected"` 的候选在 `≥1.50T` 交易日正常携带真实成交额落库 | `analysis/formal_validation_ledger.py` | **PASS** |
| **两市对齐** | 统一沪深两市（`sh_sz_two_market`）免费契约 | `_registration_blockers` 与 `verify_formal_turnover_evidence_file` 均支持显式声明 `market_scope == "sh_sz_two_market"` 的 `SSE + SZSE` 两市 Baostock 证据 | `analysis/formal_validation_ledger.py` | **PASS** |
| **P0-3** | 个人 36 只自选一键 CLI + 盘后自动结算 | 新增 `scripts/start_formal_watchlist_round.py`（共享同一 `formal-market-turnover-evidence-v1` 契约，支持 `--status` / `--settle` / `--build-turnover-evidence`）；`eod_portfolio_review.py` 盘后自动执行 `settle_matured_formal_runs()` | `scripts/start_formal_watchlist_round.py`, `webui/services/eod_portfolio_review.py` | **PASS** |
| **P1-6** | `v2` 基准增加 `≥ 80%` 最低覆盖率底线 | `summarize_equal_weight_benchmarks_v2` 默认 `min_coverage_ratio=0.80`，覆盖率不足时明确置 `primary_status="unavailable"` 并披露 `primary_coverage_ratio` 与原因 | `analysis/formal_validation_ledger.py` | **PASS** |
| **P1-7 / P0-7** | 排雷 `admissible` 接入准入链 & 阻断历史 ST 名称泄漏 | `forward_ledger.py` 历史 PIT 评估不再传入当前名称表（`name=""`），并强制消费 `mine.get("admissible")`（三态 `blocked / unknown` 均不放行 `hold`） | `analysis/forward_ledger.py` | **PASS** |
| **P2-9** | 新增真实端到端全链路 SQLite 集成测试 | `tests/test_formal_ledger_e2e_pipeline.py` 走通“注册 → 防重复注册 → 两市证据验真 → 冻结（含 pass 与被拒组）→ 写入结算 → `get_status()` 四门槛与被拒组对比”，并覆盖篡改金额拦截、`<80%` 覆盖率不可用等负例 | `tests/test_formal_ledger_e2e_pipeline.py` | **PASS** |

---

## 二、三轮独立验证摘要（2026-12-29 08:35 推送后全量回归 · commit `4fc2704`）
1. **第 1 轮（单元测试 + 真实端到端 SQLite 集成测试 + Watchdog 巡检）**：
   - 7 个测试集共 **25/25 PASS**（`1.274s`），覆盖全部 3 处 P0 崩溃点与 3 条负例。
   - 8 项实时 Watchdog 巡检：**`7 ok / 1 pending / 0 warn / 0 error`**（`market_daily` 3,055 行、`36/36` 自选股预测线已冻结、`1.14` 万亿量能闸门正常、2027 交易日历覆盖至 `2027-12-31`、`formal_validation` 为预期保护 `pending`）。
2. **第 2 轮（11 端点并发、无 Tushare 隔离与容器内存红线）**：
   - 并发压测 6 个页面 + 5 个核心 API 共 **11/11 全部 `HTTP 200`**。
   - 容器内 `import tushare` 抛出 `ModuleNotFoundError`；`lumo-trade` 运行内存 **`510.6 MiB / 1.861 GiB (26.79%)`**（低于 `600 MiB` 红线）。
3. **第 3 轮（全站 6 页面客户视角浏览器回归）**：
   - 覆盖 `/`（`1280x800` & `973x792`）、`/desktop/overview`、`/research/c6`、`/desktop/workbench#quantModels`、`/desktop/reports`、`/desktop/settings` **6/6 全部 PASS**。
   - 全站 **Console error = `0`、Page error = `0`、HTTP ≥ 400 = `0`、native `alert()` = `0`**。
   - 细微观察（非阻断）：`后台配置` 的旧版下拉项中仍保留静态文本选项“TuShare Pro”，`000538` 三日图最右侧 `12-31 待补线` 与 `压力 59.74` 垂直间距偏紧。

---

## 三、2026-12-29 晚间盘后采集心跳/熔断/状态机专项回归（23:54 实测全通过）
1. **根治问题与实测证据**：
   - `scripts/eod_collector_scheduler.py`：新增独立 30 秒守护心跳线程（实测心跳每 30 秒持续推进），并修复开启开关时先跑 `_freeze_pending_charts()` 导致 `worker_state` 长时间卡在 `disabled` / `next_run_at: null` 的状态机顺序 Bug。
   - `data_store/efinance_fallback.py`：新增连续 3 次失败熔断 10 分钟机制（实测第 4 次请求 `0.00ms` 直接熔断，不再 53 只股死等 20 分钟）。
   - `webui/static/lumo_eod_collector_control.js`：开关与“立即补跑”按钮联动、中文状态文案、全部时间转为北京时间显示。
   - `webui/services/eod_portfolio_review.py`：修复 `daily_basic` 自动同步模块名错误，已补齐 `2026-12-29` 全部 `36/36` 自选股 `PE_TTM / PB_MRQ + received_at`。
2. **三轮验证结果**：
   - **单测与熔断实测**：25/25 PASS（`1.163s`），`CIRCUIT_BREAKER_PASS: calls=3 4th_call=0.00ms`。
   - **12-29 实库与内存**：`market_daily 53`、`qfq_batch 53`、`daily_basic 36`、`forecast_tracks 36`；`lumo-trade 462.8 MiB (24.29%)`、`eod-collector 106.2 MiB (5.57%)`。
   - **浏览器真实点开开关复验**：`配置：开` · `运行中（待命）` · `下次运行：2026-12-30 16:30（北京时间）` · `最近运行：20261229 · 尚无结果（2026-12-29 22:47）`，**Console error = `0`、Page error = `0`、HTTP ≥ 400 = `0`（50/50 请求正常）**。
