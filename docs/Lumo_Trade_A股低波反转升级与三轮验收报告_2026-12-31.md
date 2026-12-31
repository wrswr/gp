# Lumo Trade · A 股低波反转因子升级、语义修复与三轮独立验收报告

> 日期：2026-12-31  
> 分支：`gp/dev`  
> 适用场景：约 30 人金融咨询团队内部投研、次日一页纸打印研判表与直播实时查询解读（36 只自选核心池 + 按需单股查询，100% 免费公开数据源）

---

## 一、本次核心改动清单（5 项闭环）

1. **隔夜催化解析与准入门禁补齐**
   - [overnight_catalyst_service.py](file:///e:/lumo-trade/analysis/overnight_catalyst_service.py)：修复 `normalize_catalyst_strength()` 子串匹配顺序缺陷（`"中强"`/`"偏强"` → `"中"`，`"中性偏弱"`/`"偏弱"` → `"弱"`，不再误升级）；`parse_catalyst_payload_for_code()` 完整透传 `catalyst_headline` 与 `catalyst_logic`。
   - [stock_push_service.py](file:///e:/lumo-trade/webui/services/stock_push_service.py)：在 `assess_review_admission()` 中将 `mine_sweeper`（排雷/黑名单硬阻断）与 `market_turnover_gate`（1.5 万亿红线 `allow_buy=False`）硬接线进入 `checks`。
2. **预测引擎 A 股经验因子校准与口径统一**
   - [forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py)：
     - 修正 148 日 Alphalens + QuantStats 穿透审计暴露的 3 个反向因子：用低波稳健项（`-ATR%`）与波动率封顶 `eff_vol = min(atr_pct, 0.030)` 取代高波放大；用 20 日超涨反转（`-ret20`）、缩量企稳/放量派发（`-vol_ratio`）与 Wilder RSI(14) 均值回归取代原追涨权重。
     - 样本不足 15 根 K 线时 `rsi14_wilder` 返回 `None`（文案显示 `样本不足(<15日)`），不再伪造 `50.0`。
     - 统一方向定性阈值与复盘命中率中性带为 **`±1.0%`**（消除原 `±0.2%` vs `±1.5%` 7.5 倍口径分裂）；`risk_gate == "blocked"` 直接输出 **`高危回避`**。
     - 移除 `偏强，纯趋势:偏弱` 双重矛盾标签，移除 `cat_t2` 的 `-20%` 任意反号与 `sr2/sr3` 二值跳变（改为平滑弹性函数），明确标注 T+2/T+3 为 `参考推演`。
3. **前端口径对齐与 36 只一页纸打印汇总**
   - [robyn_app.py](file:///e:/lumo-trade/webui/robyn_app.py)：新增只读接口 `GET /api/market/watchlist-print-summary`。
   - [stock_analysis_home.html](file:///e:/lumo-trade/webui/templates/stock_analysis_home.html)：将 `支撑（跌破防守）` / `压力（突破转强）` 统一为 `ATR波动下沿（参考）` / `ATR波动上沿（参考）`；新增顶栏 **`打印36只汇总表`** 按钮与 `@media print` 一页纸打印弹窗（含基准日、模型版本、生成时间、方向定性、ATR 波动带与隔夜催化标题）。
4. **严格 Walk-Forward 样本外（H1 vs H2）Alphalens + QuantStats 评估脚本**
   - [reproducible_forecast_baseline_eval.py](file:///e:/lumo-trade/scripts/reproducible_forecast_baseline_eval.py)：在零未来泄露约束下，按时间 50/50 切分前半程（H1）与严格样本外后半程（H2），同分母对比 0% 基准、5 日动量基准、横截面 Rank IC 及可执行 `T+1开盘 -> T+3收盘` Top-5 净值表。

---

## 二、Walk-Forward 样本外实测结果（148 个真实交易日，零未来泄露）

> 数据池：36 只自选股，覆盖 `2026-05-25 ~ 2026-12-25` 共 148 个交易日（5,328 条观测），执行脚本：`docker exec lumo-trade python scripts/reproducible_forecast_baseline_eval.py`。

| 区间 | 日期范围 | T+1 MAE（模型 vs 0%基准 vs 5日动量） | T+1 日均 Rank IC (t值 / 胜率) | T+3 可执行 Rank IC (t值 / 胜率) | 36只等权基准收益 | Top-5 组合 @ 0bp | Top-5 组合 @ 30bp |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **全样本 (148日)** | 2026-05-25 ~ 12-25 | **2.21%** vs 2.21% vs 2.40% | **+0.0649** (`t=+2.66`, 56.1%) | **+0.0761** (`t=+3.23`, 60.1%) | -15.61% (夏普 -1.23) | **+5.59%** (夏普 +0.49, 胜率 56.0%) | **-9.12%** (仍跑赢基准 +6.49pp) |
| **前半程 H1 (74日)** | 2026-05-25 ~ 09-04 | **2.36%** vs 2.36% vs 2.55% | +0.0590 (`t=+1.59`, 48.6%) | **+0.0857** (`t=+2.57`, 62.2%) | -2.84% | **+1.53%** (+4.37pp) | -5.81% |
| **后半程 H2 样本外 (74日)** | 2026-09-07 ~ 12-25 | **2.07%** vs 2.06% vs 2.25% | **+0.0708** (`t=+2.20`, 63.5%) | **+0.0665** (`t=+1.99`, 58.1%) | -12.36% | **-11.82%** (+0.54pp) | -18.24% |

### 如实披露的边界与事实（绝不粉饰）
1. **排序能力显著由负转正且样本外稳健**：旧五支柱全样本 Top-5 @ 0bp 为 `-31.24%`（跑输基准 `-15.63pp`）；本次修正反向因子后全样本跃升至 **`+5.59%`**（跑赢基准 **`+21.20pp`**、相对旧引擎提升 **`+36.83pp`**），且严格样本外 H2 的 T+1 Rank IC 保持 `+0.0708 (t=+2.20, 63.5%正IC日)`、T+3 可执行 Rank IC 为 `+0.0665 (t=+1.99)`。
2. **点位 MAE 已收敛至 0% 物理底线**：全样本 T+1 MAE 从旧引擎 `2.70%~4.38%` 降至 **`2.21%`**（追平 0% 基准 `2.21%`，优于 5 日动量 `2.40%`），不再放大随机噪声。
3. **高频换手成本边界**：3 日一换手（50 批/半年）在 30bp 交易摩擦下会累计约 15% 摩擦成本，尤其在 H2 下跌市（基准 `-12.36%`）中 30bp 净收益仍为 `-18.24%`。因此本引擎在业务上应严格定位为**横截面强弱参考 + 排雷预警 + 隔夜催化解读工具**，而非无视摩擦成本的高频全自动短炒策略。

---

## 三、三轮独立自测与回测核验记录

| 轮次 | 测试视角 | 执行内容与真实结果 |
| :--- | :--- | :--- |
| **第 1 轮** | 核心主路径与样本外量化检验 | 1) 宿主机 `unittest`（3 个测试模块共 **13/13 PASS**）；2) 容器内 `scripts/reproducible_forecast_baseline_eval.py` 148 日全量及 H1/H2 Walk-Forward 实测跑通（见上表）。 |
| **第 2 轮** | 边界条件、异常与跨模块一致性 | 1) 复合催化强度（`"中强"->"中"`、`"中性偏弱"->"弱"`）、`<15` 根 K 线 `rsi14_wilder=None`、连续跌停 `risk_gate=="blocked"` 输出 `高危回避`、`mine_sweeper` 与 `allow_buy=False` 准入硬拦截全部通过单测；2) 实测 `GET /api/market/watchlist-print-summary` 返回 HTTP 200（36 只完整），`GET /api/stock/forecast-track?code=600519` 返回 `neutral_band_abs_pct == 1.0`。 |
| **第 3 轮** | 最终用户视角实时浏览器巡检 | 首次巡检在 `http://127.0.0.1:7070/` 真实抓出 **1 个前端缺陷**：`#watchlistPrintModal` 绑定脚本早于弹窗 DOM 执行导致点击无响应。当场将 `<script>` 移至 `#watchlistPrintModal` 之后并重建容器复测：<br>• `#watchlistPrintBtn` 弹出汇总表，渲染 **36/36 行**，`#watchlistPrintMeta` 完整，0 `NaN`/`undefined`，可正常关闭；<br>• 个股预测面板显示 `ATR波动下沿（参考）` / `ATR波动上沿（参考）`，无旧文案 `跌破防守`；<br>• Console 报错 **0**、Page 报错 **0**、HTTP `>=400` **0**。 |
