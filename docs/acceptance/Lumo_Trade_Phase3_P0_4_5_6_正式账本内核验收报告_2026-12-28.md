# Lumo Trade 第 3 阶段（P0-4 / P0-5 / P0-6 + 第 9 项正式账本内核）修复与三轮回归验收报告

- **验收日期**：`2026-12-28`（上海时区）
- **最终运行镜像**：`lumo-trade:local`（镜像 ID：`7798781eace3`）
- **验收范围**：[Lumo_Trade_P0修复清单_2026-12-28.md](file:///C:/Users/Admin123/Downloads/Lumo_Trade_P0修复清单_2026-12-28.md) 第 3 阶段（P0-4 正式账本结算对象唯一性、P0-5 收益/回撤/漏检率判定与聚类 bootstrap 置信区间、P0-6 证据真值重算/规则模板/多轮公开登记、第 9 项主基准成员剔除与涨停对称性及中证全指契约）。

---

## 一、核心改动清单

| 编号 | 修改文件 | 实现内容 |
|---|---|---|
| **P0-4** | [formal_validation_ledger.py](file:///e:/lumo-trade/analysis/formal_validation_ledger.py) | ① `_validate_candidate` 严禁未评分标的（`missing_input/not_scored` 等）通过 `post_gate`，并校验 `post_gate == market_gate ∧ admission`；② `freeze_daily_batch` 校验同日所有标的成交额证据唯一一致（源/金额/日期/哈希），不一致整日拒绝；③ `evaluate_formal_decision_metrics` 同步统计被拒组（`pre_gate_passed_post_rejected` 与 `admission_rejected`）超额收益对照 |
| **P0-5** | [formal_validation_ledger.py](file:///e:/lumo-trade/analysis/formal_validation_ledger.py) | ① `FORMAL_SPEC` 锁定唯一主统计量 `net_return_30bps_minus_equal_weight_gross_benchmark` 及 4 项门槛（`+0.40%` / `≤8%` / `≤2%` / `≤25%`）；② `evaluate_formal_decision_metrics` 完整落码 4 项判定与按信号日聚类的 bootstrap 95% 置信区间，样本不足强制判 `unproven` |
| **P0-6** | [formal_validation_ledger.py](file:///e:/lumo-trade/analysis/formal_validation_ledger.py) | ① `freeze_daily_batch` 支持传入 `turnover_evidence_file` 调用 `verify_formal_turnover_evidence_file` 重算原始分量并比对金额；② 新增固定模板校验 `validate_rules_snapshot_template()`（必填 `gate_config/weights/thresholds/eligible_pool_rule`）；③ 新增 `list_all_registered_rounds()` 公开全部已注册轮次及唯一主轮标识 |
| **第 9 项** | [formal_validation_ledger.py](file:///e:/lumo-trade/analysis/formal_validation_ledger.py) | ① `FORMAL_SPEC` 锁定副基准契约 `{"index_code": "000985.CSI", "name": "中证全指", "return_basis": "price_return"}`；② 新增 `summarize_equal_weight_benchmarks_v2()`，对缺失/停牌与涨停不可成交成员执行披露式对称剔除（不再因单只成员缺失导致整日作废） |

---

## 二、三轮不同视角深度自测记录

### 第 1 轮：全套单测与容器内核契约验证
- **累计 3 阶段单测**：[test_p0_1_2_3_catalyst_and_replay.py](file:///e:/lumo-trade/tests/test_p0_1_2_3_catalyst_and_replay.py) + [test_p0_7_and_item10_mine_sweeper.py](file:///e:/lumo-trade/tests/test_p0_7_and_item10_mine_sweeper.py) + [test_p0_4_5_6_and_item9_formal_ledger.py](file:///e:/lumo-trade/tests/test_p0_4_5_6_and_item9_formal_ledger.py) **11/11 PASS**（1.03s）。
- **容器内契约验证**：`FORMAL_SPEC`、`list_all_registered_rounds()`、`validate_rules_snapshot_template()`、`evaluate_formal_decision_metrics()`、`summarize_equal_weight_benchmarks_v2()`、`get_status()` 全部通过。

### 第 2 轮：实时接口、并发、安全与内存压测
- `GET /api/watchlist/samples`：`HTTP 200`（`128.8ms`） — **PASS**
- `GET /api/system/research-health`：`HTTP 200`（`6.7ms`） — **PASS**
- 10 路并发 `forecast-track`：全部 `HTTP 200`（`P50 = 801.4ms`） — **PASS**
- Caddy 伪造 `Host` / 跨源 `Origin` / 跨站 `Sec-Fetch-Site`：全部 `HTTP 403` — **PASS**
- 容器内存：`lumo-trade` 稳定在 **`438 MiB / 1.861 GiB (22.99%)`** — **PASS**

### 第 3 轮：全页面浏览器点击回归
- **执行会话**：`147c4a3d-f905-4807-9920-0205da6c8ca5`（真实访问 `http://127.0.0.1:7070/`）
- Console 报错 **0**、HTTP `>= 400` **0**（50 个请求）、`NaN`/`undefined` **0**；
- 巡检 8 项卡片全部正常渲染（且 `2026-12-28` 当日日线已采集完成 `自选 36/36 只` 转绿！）；
- `研判个股`（`000538`）、`预测历史`、`数据检查`、`我的自选股`（36 只）、`触发记录` 全部实点通过，0 功能缺陷。

---

## 三、验收报告独立回测与剩余阶段
- 本报告交付前已完成实时容器独立复核（`100%` 一致）。
- **P0-1 至 P0-7 及第 9、10 项已全部完成并验收**；剩余 **第 4 阶段（第 8 项生产管线接通 + 第 11 项界面生产闸门 vs 正式闸门边界标注）** 可按需继续推进（其中第 8 项正式前瞻启动需配齐 Tushare Token）。
