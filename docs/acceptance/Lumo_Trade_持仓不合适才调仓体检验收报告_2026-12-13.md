# Lumo Trade「持仓 / 自选调仓体检（不合适才调仓）」验收报告

- **验收日期**：2026-12-13
- **验收环境**：Docker 容器 `lumo-trade`（`http://127.0.0.1:7070/`）+ 本地已核验前复权日线库 `/data/user/data/lumo_data.sqlite`

---

## 一、实证依据与规则契约

经 60 股 2 年严格 T+1 次日开盘成交回测（`scripts/backtest_hold_until_unsuitable.py`，扣 `25 bps` 成本）：
- **`hold_risk_or_rank50`（不合适才调仓）** 在 `dev`（360 交易日）累计净收益 **`+10.81%`**（最大回撤 `-14.55%`，年化成本 `3.45%`），在严格留出 `holdout_60d`（60 日暴跌 `-19.94%` 熊市）逆势净收益 **`+1.69%`**（跑赢基准 `+21.63%`，最大回撤 `-8.87%`）。
- **上线规则契约（`hold-until-unsuitable-v1`）**：持仓股只要未触发以下任意一条即提示 **`继续持有`**（0 换仓成本），触发任意一条即提示 **`建议调仓`** 并列出精确触发原因：
  1. 触发 **`退潮高风险`**（`fade_blocked == True`）
  2. **`规则风险分 >= 75`**
  3. **`M1.0 横截面分位 < 50%`**

---

## 二、交付改动

| 文件 | 改动说明 |
|---|---|
| `analysis/forward_ledger.py` | 新增 `evaluate_holding_rebalance(raw_codes, db_path)`；同时修复 `_load_latest_verified_qfq` 批次选择逻辑（由 `MAX(batch_id)` 改为严格按 `received_at DESC` 去重，杜绝 UUID 字典序误选旧批次）。 |
| `tests/test_forward_ledger.py` | 新增 `test_holding_rebalance_check_hold_rebalance_and_missing`（3/3 PASS）。 |
| `webui/robyn_app.py` | 新增 `POST /api/holding-rebalance/check`。 |
| `webui/templates/stock_analysis_home.html` | 在首页 `#forwardLedgerCard` 内新增 `#holdingRebalanceBox`（支持本地记住持仓代码、`一键体检`、绿/红/黄卡片展示、点击代码直接回填 `#quickStockCodes`）。 |

---

## 三、三轮深度自测与修复记录

1. **第 1 轮（核心主路径与性能）**：
   - `POST /api/holding-rebalance/check` 实测响应 **`325ms`**（HTTP 200），`tests/test_forward_ledger.py` **3/3 PASS**。
2. **第 2 轮（日期血缘与边界条件）**：
   - 核查发现 `MAX(batch_id)` 因 UUID 非时间单调导致 `as_of` 滞后在 11 月底；立即改为 `ORDER BY received_at DESC, batch_id DESC` 去重后复测，`000538 / 600460 / 002242` 全部精确对齐 `2026-12-11`（与 `m1_rank_date` 完全一致）。
   - 验证本地无日线股票返回 `missing_data / 数据待补`（绝不伪造持有结论）。
3. **第 3 轮（真实浏览器全页面巡检）**：
   - 访问 `http://127.0.0.1:7070/`（`1440×900`），点击 `#holdingRebalanceBtn`（默认 `000538, 600460, 002242`）：
     - 汇总显示：`体检完成：继续持有 2 只 · 建议调仓 1 只`
     - `000538`：`继续持有`（现价 `57.68 (2026-12-11)` · 风险分 `30` · M1.0 分位 `98.5%`）
     - `600460`：`继续持有`（现价 `23.18 (2026-12-11)` · 风险分 `30` · M1.0 分位 `55.9%`）
     - `002242`：`建议调仓`（现价 `37.67 (2026-12-11)` · 风险分 `40` · M1.0 分位 `33.8% < 50%`）
   - 点击卡片内 `002242` 成功回填 `#quickStockCodes = "002242"`。
   - Console 报错 **0**、HTTP >= 400 **0**、横向溢出 **0px**、`NaN/undefined` **0**。
   - 截图证据：`final_step_461.png`。
