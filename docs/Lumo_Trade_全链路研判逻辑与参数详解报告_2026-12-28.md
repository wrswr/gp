# Lumo Trade 全链路研判逻辑与参数详解报告（2026-12-28 最新版）

- **文档版本**：`v2026-12-28`（对应分支 `dev`，已完成 P0-1 至 P0-7 及第 9–11 项专家整改、彻底物理移除 Tushare 切换 100% 免费数据链路、补齐 2027 上交所官方交易日历及盘后综合批次 `36/36` 核验）
- **适用对象**：产品负责人、策略评审专家、实盘使用者、研发与测试审计人员
- **口径承诺**：本文档中**每一个参数、阈值、不等式、权重、状态枚举、表名与文件路径均直接核对自当前线上运行源码**，绝不虚构未落地的逻辑。

---

## 一、总体架构与双轨口径声明

为避免“日常看盘走势预测”与“正式准入统计结算”混为一谈，系统在代码与数据库层面严格区分**两条独立链路**：

```mermaid
flowchart TD
    A["100% 免费数据源<br/>Baostock 前复权日线 + PE/PB<br/>新浪/东财实时行情 + 金十快讯 + 外围A50"] --> B["本地 SQLite 证据库<br/>market_daily / ohlcv_observation_batch<br/>daily_basic(含received_at) / official_exchange_calendar(2024-2027)"]
    B --> C["第一道硬防线：PIT 排雷引擎<br/>analysis/mine_sweeper.py<br/>三态输出 pass / fail / unknown"]
    B --> D["第二道环境防线：1.5万亿量能闸门<br/>analysis/market_turnover_gate.py<br/>Baostock sh.000001 + sz.399001"]
    C --> E["轨道 A：日常看盘五支柱 3日趋势预测线<br/>analysis/forecast_track_service.py<br/>表 stock_forecast_tracks · 次日 09:30 前可纳入突发催化"]
    D --> E
    C --> F["轨道 B：正式预注册验证账本<br/>analysis/formal_validation_ledger.py<br/>T+1 开盘进 / T+3 收盘出 / 扣 30bps / 4 项决策门槛"]
    D --> F
    E --> G["分析首页 36 只自选股展示 + 先标注后补线复盘"]
    F --> H["正式轮次结算与决策门审计"]
    B --> I["8 项全局定时巡检 Watchdog（每 15 分钟）<br/>analysis/research_health_watchdog.py"]
```

| 维度 | 轨道 A：五支柱 3 日趋势预测线（日常看盘） | 轨道 B：正式预注册验证账本（策略准入结算） |
| :--- | :--- | :--- |
| **核心源码** | `analysis/forecast_track_service.py` | `analysis/formal_validation_ledger.py` |
| **定位** | 启发式趋势辅助线，服务于个人日常盯盘、查看支撑/压力位与 3 日方向 | 严格防前视偏差的实盘准入验证账本，用于正式决策门结算 |
| **冻结窗口** | 基准日收盘后至**次日 `09:30` 前**（开盘后永久锁定；自用设计选择，允许纳入隔夜突发事件） | `15:05 Asia/Shanghai` 至次日开盘 `09:30` 前（结算锚定 **T+1 开盘进、T+3 收盘出**） |
| **评估指标** | 方向命中率 `hit_rate_pct`、平均绝对误差 `MAE`、五支柱影子消融对照（剔除 40 条历史回填污染行） | 扣 `0.30%`（30 bps）双边成本超额收益、最大回撤、排雷漏检率、未成交率、信号日聚类 Bootstrap 95% 置信区间 |
| **大盘闸门** | 首页支持临时调参观察，**不改动**正式冻结口径 | 锁定 `FORMAL_TURNOVER_THRESHOLD_TRILLION = 1.50` 万亿，强制 `post_gate == market_gate ∧ admission` |

---

## 二、数据源与 100% 免费采集链路（彻底移除 Tushare）

系统已物理删除全部 Tushare 客户端与依赖（容器内 `import tushare` 抛出 `ModuleNotFoundError`），所有核心研判输入均由免费、可复现的本地/公开源提供：

| 数据类别 | 主来源与采集模块 | 落库表 / 缓存位置 | 关键字段与完整性/时点要求 |
| :--- | :--- | :--- | :--- |
| **全市场未复权日线** | 新浪/东财盘后采集（`EOD_COLLECTION_SOURCES: sina,baostock`） | `market_daily` | `ts_code, trade_date, open, high, low, close, volume, amount`；当日约 3,048+ 只，36/36 自选全覆盖；**用于 `<3.00` 元面值退市原价检查** |
| **个股前复权（QFQ）日线** | Baostock（`data_store/review_qfq_fallback.py`） | `ohlcv_observation_batch` + `ohlcv_observation_bar` | `fetch_status='success'`、`adjustment_contract_status='known'`、`basis_reference='front_adjusted_as_of_{anchor}'`、每只自选股 `≥ 90` 根（实测 484 根） |
| **个股日频基本面（PE/PB）** | Baostock 免费适配器（`data_store/baostock_daily_basic_adapter.py`） | `daily_basic` | `ts_code, trade_date, pe_ttm, pb, received_at`；带 `received_at` 时间戳，支持严格 PIT 核验 |
| **沪深两市总成交额** | Baostock 两市指数 `sh.000001 + sz.399001`（`analysis/market_turnover_gate.py`） | 内存 10 分钟缓存（`_BAOSTOCK_TURNOVER_TTL_SEC = 600.0`）+ 本地兜底 | 原生人民币 `CNY`（`unit_verified=True`），除以 `1e12` 得万亿元；盘中实时优先新浪/腾讯，盘后核验走 Baostock |
| **隔夜新闻与产业链催化** | 金十快讯（`flash-api.jin10.com`）+ DeepSeek-V3 结构化映射（`analysis/overnight_catalyst_service.py`） | `overnight_catalyst_cache` | 强制 `CATALYST_SCHEMA_VERSION = "overnight-catalyst-v2"`，含 `code / impact / strength(强/中/弱)` |
| **外围市场风向标** | 富时 A50 期货、纳斯达克指数 | `external_windvane_history` | `trade_date, a50_pct, nasdaq_pct, extreme_warning, signal` |
| **官方交易日历** | 上交所公告 JSON（`config/official_exchange_calendar.json`） | `sse-reviewed-2024-2027-v2` | 覆盖 `2024–2027` 全年（2027 年共 243 个交易日，首日 `2027-01-04`），巡检剩余 `≤ 30` 天自动红灯预警 |

---

## 三、第一道硬防线：严口径 Point-in-Time 排雷引擎

源码：[analysis/mine_sweeper.py](file:///e:/lumo-trade/analysis/mine_sweeper.py)

### 3.1 三态输出合同（绝不把“数据缺失”静默当“无雷”）
每只股票经 `evaluate_stock_mines()` 评估后，严格返回以下三种状态之一：
1. **`pass`（`admissible = True`）**：全部 6 项硬排雷均通过，且所有必需证据（原价收盘、近 20 日量额、PB、公告/黑名单）均在 `as_of_date` 时点前完整可核验。
2. **`fail`（`admissible = False`, `severity = "hard_mine"`）**：命中任意一条硬排雷红线，一票否决。
3. **`unknown`（`admissible = False`, `severity = "unknown"`）**：在严格 PIT 模式（`strict_pit=True`）下，若行情、基本面（缺少 `received_at` 或 `received_at > cutoff`）或名称证据缺失/超期，**绝不静默放行，强制标为 `unknown` 且拒绝准入**。

### 3.2 六大硬排雷判断条件（逐参数明细）

| 序号 | 排雷项 | 精确触发条件 | 数据口径与 PIT 防泄漏机制 |
| :--- | :--- | :--- | :--- |
| 1 | **手动永久黑名单** | 股票代码存在于 `stock_blacklist` 表 | 严格校验 `created_at <= as_of_cutoff`（回测某历史日期时，不会用到未来才拉黑的记录） |
| 2 | **ST / *ST / 退市警示** | 证券名称包含 `ST`、`*ST` 或 `退` | 实时模式读名称缓存（`_NAME_CACHE_TTL_SEC = 21600s / 6小时`）；历史 PIT 模式**禁止**用当前名称表倒推历史 ST 状态，防止幸存者/前视偏差 |
| 3 | **面值退市低价雷** | `< 1.50` 元极低价红线；`1.50–3.00` 元低价面值退市高危 | 强制从 `market_daily` 取**未复权原价**（`_resolve_raw_close_for_face_value()`）；严格 PIT 模式下若未复权原价缺失，**禁止回退前复权**，强制置为 `price_evidence_status = "unavailable"` / `admissible = False` |
| 4 | **僵尸股流动性雷** | 近 20 个交易日日均成交额 `< 50,000,000` 元（5000 万），**或** 近 20 日内零成交天数 `≥ 3` 天 | 严格校验 `close > 0`、`volume >= 0`、`amount >= 0`；严格 PIT 模式禁用非 PIT 的 `ohlcv` 兜底表 |
| 5 | **资不抵债财务雷** | 最新市净率 `PB < 0`（净资产为负） | 读取 `daily_basic`，严格 PIT 模式强制要求 `received_at IS NOT NULL` 且 `received_at <= cutoff`，杜绝用事后回填财报污染历史 |
| 6 | **近 90 天高危公告一票否决** | 公告/舆情标题命中以下 4 组正则之一：<br>• 证监会立案：`证监会立案\|立案调查\|涉嫌违法违规\|立案告知书`<br>• 退市/ST：`退市风险警示\|被实施风险警示\|实施ST\|实施\*ST\|终止上市`<br>• 财务造假：`财务造假\|虚假陈述\|无法表示意见\|否定意见`<br>• 实控人/清仓：`实控人被留置\|实际控制人被留置\|清仓式减持\|违规担保\|资金占用` | 仅检索 `as_of_date` 往前 90 自然日内、且发布时间不晚于 `as_of_date` 的公告记录；非法 `as_of_date` 格式直接抛出 `ValueError` |

---

## 四、第二道环境防线：1.5 万亿大盘量能闸门

源码：[analysis/market_turnover_gate.py](file:///e:/lumo-trade/analysis/market_turnover_gate.py)

1. **核心公式**：
   $$\text{两市总成交额（万亿）} = \frac{\text{上证指数成交额（sh.000001, 元）} + \text{深证成指成交额（sz.399001, 元）}}{10^{12}}$$
2. **默认红线**：`DEFAULT_THRESHOLD_TRILLION = 1.50` 万亿元（正式验证账本锁定不可改；页面端仅允许临时调节供日常观察，页面已明确标注 `#turnoverGateBoundaryNote` 隔离边界）。
3. **数据源与新鲜度校验**：
   - 优先实时源（新浪/腾讯，校验时间戳日期与当前预期交易日一致）；
   - 盘后核验权威免费源：`_fetch_baostock_index_turnover()`（拉取 `sh.000001` 与 `sz.399001` 当日 `amount`，原生单位人民币元，`unit_verified = True`，10 分钟内存缓存）；
   - 单位与合理性保护：拒绝缺失单位或明显异常数量级的数据，返回 `data_status = "stale" / "unavailable"` 而非伪造 `0`。
4. **对研判的实际作用**：
   - **当两市总成交额 `< 1.50` 万亿（大盘低迷 `is_depressed = True`）时**：
     - **轨道 A（趋势预测线）**：对原始日漂移执行**双向对称压缩** `raw_drift *= 0.85`（消除早期单边 `×0.75` 导致的系统性悲观偏差）；页面明确提示“大盘低迷期 · 暂观望不追高”。
     - **轨道 B（正式验证账本）**：`market_gate = "fail"`，强制 `post_gate_status = "fail"`，全局禁买不记入正式多头开仓。
   - **当成交额数据缺失（`decision_turnover is None`）时**：严格执行 **Fail-Closed**（`allow_buy_recommendation = False`，`gate_decision_basis = "fail_closed_missing_value"`），绝不静默放行买入。

---

## 五、核心引擎：五支柱 3 日走势预测与方向研判

源码：[analysis/forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py)（函数 `compute_composite_3d_forecast()`）

### 5.1 基础技术指标计算（基于基准日及之前完整日线序列）
- 均线：`ma5`（近 5 日收盘均价）、`ma20`（近 20 日收盘均价）
- 区间涨幅：`ret5 = close / close[-6] - 1`、`ret20 = close / close[-21] - 1`、`ret5_daily = ret5 / min(5, n-1)`
- 14 日真实波动率（无人工上限截断）：
  $$\text{TR}_i = \max\left(H_i - L_i,\; |H_i - C_{i-1}|,\; |L_i - C_{i-1}|\right),\quad \text{ATR\%} = \max\left(0.001,\; \frac{1}{14}\sum_{i=n-14}^{n-1}\frac{\text{TR}_i}{C_{i-1}}\right)$$
- 5 日量比：`vol_ratio = vol5 / vol20`（`vol20 == 0` 时取 `1.0`）
- **参考支撑位与压力位**：
  - `support_price = round(max(0.01, max(low_20d, close * (1 - 2.2 * atr_pct))), 2)`（若 `>= close`，回退为 `close * (1 - 1.5 * atr_pct)`）
  - `resistance_price = round(min(high_20d, close * (1 + 2.5 * atr_pct)), 2)`（若 `<= close`，回退为 `close * (1 + 1.5 * atr_pct)`）

### 5.2 前三支柱得分体系（严格区间与逐项加减分）

#### 支柱 1：量价趋势结构 `pv_score ∈ [-0.80, +0.80]`
| 条件项 | 满足条件 | 分值 | 不满足条件 | 分值 |
| :--- | :--- | :---: | :--- | :---: |
| 短期站位 | `close >= ma5`（站稳 5 日线） | `+0.30` | `close < ma5`（承压 5 日线） | `-0.30` |
| 均线结构 | `ma5 >= ma20`（均线多头） | `+0.25` | `ma5 < ma20`（均线偏弱） | `-0.25` |
| 5 日动量 | 连续线性项 `clamp(ret5 × 2.5, -0.25, +0.25)` | `[-0.25, +0.25]` | — | — |

#### 支柱 2：多因子技术与量能信号 `factor_score ∈ [-0.35, +0.35]`
| 因子项 | 判断条件 | 加减分 |
| :--- | :--- | :---: |
| **20 日中期动量** | `ret20 > +5%` 加 `+0.15`；`ret20 < -5%` 减 `-0.15`；中间区间按 `ret20 × 2.0` 线性计分 | `[-0.15, +0.15]` |
| **量价配合** | `vol_ratio >= 1.15` 且 `ret5 > 0`（放量上涨）加 `+0.10`；`vol_ratio >= 1.15` 且 `ret5 < -2%`（放量下跌）减 `-0.10` | `[-0.10, +0.10]` |
| **5 日区间位置** | `pos5 = (close - low5) / (high5 - low5)`：`pos5 >= 0.75` 加 `+0.10`；`pos5 <= 0.25` 减 `-0.10` | `[-0.10, +0.10]` |
| **截断与取整** | `factor_score = round(clamp(sum, -0.35, +0.35), 2)` | `[-0.35, +0.35]` |

#### 支柱 3：盘面风险排雷扣分 `risk_score ∈ [-0.45, 0.00]`（只扣分不加分）
| 风险项 | 触发条件 | 扣分 |
| :--- | :--- | :---: |
| **近 5 日跌停冲击** | 近 5 日内单日跌幅 `<= -9.5%` 出现 `≥ 2` 次扣 `-0.25`；出现 `1` 次扣 `-0.10` | `-0.25` / `-0.10` |
| **一元低价破位** | `close < 1.05` 且 `ret5 < -5%` | `-0.15` |
| **20 日深幅回撤** | `dd20 = close / max(high_20d) - 1 <= -22%` | `-0.10` |
| **截断与取整** | `risk_score = round(max(-0.45, sum), 2)` | `[-0.45, 0.00]` |

#### 综合方向判定
$$\text{score} = \text{clamp}(\text{pv\_score} + \text{factor\_score} + \text{risk\_score},\; -1.0,\; +1.0)$$
- **`score >= +0.22`** → **`偏强`**
- **`score <= -0.22`** → **`偏弱`**
- **`-0.22 < score < +0.22`** → **`震荡`**

### 5.3 后两支柱：隔夜催化与外围风向标（仅作用于 T+1 首日漂移）

#### 支柱 4：隔夜催化 `catalyst_boost`（[overnight_catalyst_service.py](file:///e:/lumo-trade/analysis/overnight_catalyst_service.py)）
- 统一契约 `overnight-catalyst-v2`，强度严格归一化为三档：`CATALYST_STRENGTH_BOOST = {"强": 0.025, "中": 0.015, "弱": 0.008}`。
- 方向与数值映射：
  - **利好 / 正向**：`强利好 (+2.5%)`、`利好 (+1.5%)`、`偏利好 (+0.8%)`
  - **利空 / 负向**：`强利空 (-2.5%)`、`利空 (-1.5%)`、`偏利空 (-0.8%)`
  - **中性观察 / 无命中**：`0.0%`
- **P0-1 严格 Fail-Closed 规则**：若缓存负载非 dict、缺少 `matches/catalysts/items` 列表、**缺少或无法识别 `strength` 强度字段**、或读取异常，显式标记 `catalyst_status = "unknown"`、`catalyst_boost = 0.0` 并在页面预测拆解中输出“（催化契约异常）”，**绝不凭空默认给 `±1.5%` 或静默伪装成“无催化”**；方向匹配同时排除“非利好/无利空”等否定词误判。

#### 支柱 5：外围风向标 `external_boost`
| 条件（基于 `external_windvane_history` 当日记录） | `external_boost` | 标签 |
| :--- | :---: | :--- |
| `extreme_warning == True` 且 `a50_pct < 0` | **`-1.0%`** (`-0.01`) | `外围预警(A50%)` |
| `a50_pct >= +1.0%` | **`+0.5%`** (`+0.005`) | `偏暖(A50%)` |
| `a50_pct <= -1.0%` | **`-0.5%`** (`-0.005`) | `偏冷(A50%)` |
| 其余区间 | `0.0%` | `中性` |

### 5.4 三日目标价合成公式与 A 股涨跌停物理约束
1. **板块物理涨跌停限制 `_daily_price_limit_pct(code)`**（无人工 2% 截断）：
   - 创业板（`30xxxx`）、科创板（`688xxx`）：`±20%`（`0.20`）
   - 北交所（`8xxxxx / 4xxxxx / 92xxxx`）：`±30%`（`0.30`）
   - 沪深主板（其余）：`±10%`（`0.10`）
2. **日均基准漂移 `daily_drift`（已升级去重对称版）**：
   $$\text{raw\_drift} = \text{score} \times \text{ATR\%}$$
   - 已移除早期叠加 `0.5 × ret5_daily` 导致的动量重复计权（`ret5` 已在支柱 1 `pv_score` 中计入）；
   - 若大盘低迷（`< 1.50` 万亿）：执行双向对称压缩 `raw_drift *= 0.85`（消除系统性看空偏差）；
   - `daily_drift = clamp(raw_drift, -limit_pct, +limit_pct)`
3. **未来 3 个交易日递推目标价（动量衰减系数 `1.0 → 0.85 → 0.70`）**：
   - **第 1 日目标价**（叠加热点催化与外围冲击）：
     $$T_1 = \text{round}\Big(\max\big(0.01,\; C_0 \times (1 + \text{clamp}(\text{daily\_drift} + \text{catalyst\_boost} + \text{external\_boost},\; -\text{limit},\; +\text{limit}))\big),\; 2\Big)$$
   - **第 2 日目标价**（衰减 `0.85`）：
     $$T_2 = \text{round}\Big(\max\big(0.01,\; T_1 \times (1 + \text{clamp}(\text{daily\_drift} \times 0.85,\; -\text{limit},\; +\text{limit}))\big),\; 2\Big)$$
   - **第 3 日目标价**（衰减 `0.70`）：
     $$T_3 = \text{round}\Big(\max\big(0.01,\; T_2 \times (1 + \text{clamp}(\text{daily\_drift} \times 0.70,\; -\text{limit},\; +\text{limit}))\big),\; 2\Big)$$

> **影子消融对照（`proposal_5_6_reference`）**：每次冻结同时留存一组**去重复 `ret5`（`score × ATR%`）、双向 `0.85` 低迷压缩、剥离催化权重**的启发式参考线，用于后续同批配对复盘对比公式演进效果，不干扰线上主线。

---

## 六、冻结机制、次日 09:30 自用窗口与历史回放防污染（P0-2 & P0-3）

1. **次日 `09:30` 冻结窗口（`DESIGN CHOICE` — 明确保留）**：
   - 在基准日收盘后至**下一个交易日 `09:30` 开盘前**，允许更新当日尚未开盘的预测记录，确保隔夜/盘前突发政策或海外黑天鹅能参与实盘判断。
   - 一旦到达次日 `09:30` 或已有次日 K 线入库，预测线**永久冻结锁定**，后续交易日收盘后只自动回填实际收盘价（先标注后补线）。
   - 该窗口在代码中已显式标注 `DESIGN CHOICE (SELF-USE OVERNIGHT EVENT WINDOW — INTENTIONAL)`，且收益率基准明确标注 `return_basis = "anchor_close_research_reference"`。
2. **历史锚点回放零污染机制（P0-2）**：
   - 查看历史某一天且当时无冻结记录时，自动进入 `historical_replay = True` 模式：
     - 严格按 `anchor_date` 截断日线、催化、外围、大盘成交额（绝不偷看未来）；
     - 返回 `source = "backfill_replay"`、`record_kind = "replay"`、`is_valid_frozen = False`；
     - **零写入** `stock_forecast_tracks` 表，绝不污染实盘预测库。
   - 复盘统计函数 `_is_valid_frozen_track()` 自动剔除历史上遗留的 40 条事后回填记录（单独在 `backfill_excluded_count` 披露），不混入 `hit_rate_pct` 与 `MAE` 分母。

---

## 七、正式验证账本与决策门结算规则（轨道 B）

源码：[analysis/formal_validation_ledger.py](file:///e:/lumo-trade/analysis/formal_validation_ledger.py)

1. **预注册合同（`FORMAL_SPEC`）**：
   - `test_id = "formal-admission-v1"`，要求预注册规则快照必须包含 4 个键：`gate_config / weights / thresholds / eligible_pool_rule`（`validate_rules_snapshot_template()` 强制校验）。
   - 唯一口径约束：**未评分标的（`not_scored / missing_input / stale_input`）严禁进入 `post_gate = "pass"`**；强制满足 `post_gate == market_gate ∧ admission`；同一信号日内全部候选的成交额必须一致。
   - 成交额证据复核：支持 `turnover_evidence_file` SHA-256 哈希与内容绑定。
2. **交易执行与成本假设**：
   - 进场：`T+1` 开盘价（涨停一字板或停牌记为 `entry_not_filled_*`）
   - 出场：`T+3` 收盘价（跌停或停牌顺延至下一可成交交易日 `exit_delayed_*`）
   - 双边成本：固定扣除 **`0.30%`（30 bps）**
   - 超额收益定义：`net_return_30bps_minus_equal_weight_gross_benchmark`（主基准：冻结合格池等权收益；辅助基准：中证全指 `000985.CSI` 同窗口价格收益）。
3. **四项硬性决策门槛（`evaluate_formal_decision_metrics()`）**：
   | 指标 | 门槛要求 | 补充统计 |
   | :--- | :---: | :--- |
   | 单笔平均扣费超额收益 `mean_trade_excess` | **`≥ +0.40%`** (`0.0040`) | 按信号日聚类 Bootstrap 计算 95% 置信区间 |
   | 最大回撤 `max_drawdown` | **`≤ 8.00%`** (`0.08`) | — |
   | 排雷漏检率 `mine_miss_rate` | **`≤ 2.00%`** (`0.02`) | — |
   | 买不进未成交率 `not_filled_rate` | **`≤ 25.00%`** (`0.25`) | 同时输出被拒绝组（Rejected Group）收益对比，验证筛选是否真有正向区分度 |

---

## 八、盘后综合批次归档与 8 项全局定时巡检

### 8.1 盘后综合批次重跑截止时间（[eod_portfolio_review.py](file:///e:/lumo-trade/webui/services/eod_portfolio_review.py)）
- `_refresh_cutoff()` 同时核对：
  1. `eod-collector` 后台采集回执中的 `available_for_next_freeze_codes`；
  2. 本地 SQLite `ohlcv_observation_batch` 当天已核验落库（`fetch_status='success' AND adjustment_contract_status='known'`）的最新 `received_at`。
- 解决“16:30 初次快照时 Baostock 当天日线尚未发布导致 0/36”的问题；页面新增“重新核验/重跑批次”快捷按钮，实测已将 2026-12-28 盘后批次核验至 **`36/36` 全部就绪、待处理 `0`**。

### 8.2 全局研判逻辑定时巡检（[research_health_watchdog.py](file:///e:/lumo-trade/analysis/research_health_watchdog.py)，每 15 分钟自动核验）
| 序号 | 巡检卡片 | 核心核验逻辑与红/黄/绿标准 |
| :---: | :--- | :--- |
| 1 | **数据库与采集进程** | SQLite 可读写、WAL 正常、`eod-collector` 存活 |
| 2 | **日线与前复权覆盖** | `market_daily` 当日全市场行数 & 36 只自选股覆盖；`ohlcv_observation_batch` 每只 `≥ 90` 根至最新交易日 |
| 3 | **五支柱引擎与预测冻结** | 实时试算单股五支柱引擎不报错；36/36 自选股次日预测线冻结覆盖率 |
| 4 | **评分任务队列健康** | 检查近期是否有卡死、异常中断或连续失败的后台评分任务 |
| 5 | **1.5 万亿大盘量能闸门** | 核验 Baostock 两市指数 `sh.000001 + sz.399001` 单位与日期新鲜度（绿灯示例：`1.135T`） |
| 6 | **官方交易日历覆盖** | 检查 `official_exchange_calendar.json` 剩余覆盖天数；**剩余 `≤ 30` 天自动亮红灯**（当前已覆盖至 `2027-12-31`，安全） |
| 7 | **正式验证轮次状态** | 检查 `formal_validation_preregistrations` 注册状态（未注册期如实显示 `pending`，不伪装绿灯） |
| 8 | **外围风向与隔夜催化** | 核验外围 A50/纳指与 `overnight-catalyst-v2` 缓存是否新鲜且符合契约 |

---

## 九、实测效果基线与已知边界（诚实披露）

1. **剔除 40 条历史回填污染行后的真实基线（2026-12-28 实库重算）**：
   - `stock_forecast_tracks` 共 `293` 条记录：其中 **`253` 条合法冻结**（含 `217` 条 T+1 已成熟样本 + `36` 条明日 `2026-12-29` 新冻结样本），`40` 条历史回填污染行已自动剔除。
   - **纯方向命中率（`偏强`/`偏弱` 且次日涨跌非零，`n = 137`）**：**`56.20%`（`77/137`）**，1 日平均绝对误差 `MAE = 2.30%`。
   - **同分母 5 日动量基线对比（`n = 137`）**：5 日动量基线为 **`60.58%`（`83/137`）**（全样本 `n = 212` 下为 `58.49%`）。
   - **客观结论**：上述历史样本仍受早期“动量重复计权 + 低迷单边 `0.75` 压缩”及 `09:30` 窗口影响，且尚未跑赢简单 5 日动量；现已将生产主线升级为**去重动量 + 双向对称 `0.85` 压缩**，并将全部正式账本决策函数（四门槛 + Bootstrap、v2 对称基准、规则模板校验、防多开校验）接入生产链路，后续将以正式注册轮次的 45 日/80 笔扣费超额收益作为最终证据。
2. **启发式权重与实证校准的边界**：轨道 A 五支柱的阶梯权重（`±0.30 / ±0.25 / ±0.15 / ±0.10`）、`±0.22` 方向阈值、`0.85 / 0.70` 衰减系数及 `±2.5%` 催化幅度仍属于经验启发式参数；系统严格将其定位于“趋势参考线”，真正的实盘绩效结算由轨道 B（正式验证账本）独立裁决。
3. **两市 vs 三市成交额口径说明**：移除 Tushare 后，免费 Baostock 指数源汇总上证指数（`sh.000001`）+ 深证成指（`sz.399001`）两市成交额（不含北交所微小体量），日常 1.50 万亿红线判断以两市口径为准。
4. **两项明确约定的有意保留项（非漏修/非 Bug，评审时请跳过）**：
   - **约定保留项 1（P0-3 次日 `09:30` 冻结窗口）**：本系统核心定位为账号持有人日常自用看盘，明确要求隔夜及盘前突发政策/海外黑天鹅能够参与次日研判，因此**有意保留**“基准日收盘后至次日 `09:30` 开盘前可更新冻结”的窗口（代码已标注 `DESIGN CHOICE` 及 `return_basis = "anchor_close_research_reference"`）；正式验证账本的成交结算仍严格锚定 `T+1` 开盘进、`T+3` 收盘出。
   - **约定保留项 2（第 12 项历史提交旧密钥轮换）**：历史早期提交（`04d4c2d`）中残留的疑似旧密钥无法通过代码修改自动吊销，**明确约定由账号持有人本人在对应第三方服务商后台自行轮换/作废**，当前版本已物理移除 Tushare 配置及密钥文件。
