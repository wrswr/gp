# Lumo Trade 全链路研判逻辑与参数判断条件详解（2026-12-24）

> 本文档严格对照当前线上运行代码（`e:\lumo-trade` 正式镜像 `lumo-trade:local`）逐模块、逐参数、逐判断条件编写，不省略任何阈值、权重、边界与依赖关系。

---

## 一、全局架构总览

Lumo Trade 的研判体系由 **5 大核心引擎** 组成，分别负责“能不能买（宏观硬闸门）”“未来 3 天怎么走（5 维度无封顶预测线）”“外围与隔夜催化”“个股综合评分与排雷”“数据完整性与冻结校验”：

1. **全市场 1.5 万亿成交额硬闸门**（`analysis/market_turnover_gate.py`）
2. **外围风向标（A50 / 纳指 / 离岸人民币）**（`analysis/external_market_service.py`）
3. **隔夜催化扫描（金十快讯 + DeepSeek-V3 自选产业链映射）**（`analysis/overnight_catalyst_service.py`）
4. **5 维度全研判融合三日预测折线与冻结引擎**（`analysis/forecast_track_service.py`）
5. **个股多维度综合评分、排雷红线与健康度补齐**（`analysis/opportunity_scorer.py`、`analysis/scoring_rules.py`、`analysis/health_indicator_hydrator.py`）

---

## 二、模块一：全市场 1.5 万亿成交额硬闸门（`analysis/market_turnover_gate.py`）

### 1. 数据源与单位换算
- **在线主源（新浪指数实时接口）**：拉取上证（`s_sh000001`）、深证（`s_sz399001`）、北证50（`s_bj899050`）。
  - 单位换算：上证/深证返回单位为**万元**，北证50返回单位为**元**（代码强制 `/ 10000` 统一转为万元），三市相加后 `/ 1e8` 得到**万亿元**（保留 3 位小数）。
- **在线备源（腾讯指数实时接口）**：当新浪超时（`timeout = 4s`）或异常时自动降级。
- **离线兜底（本地 SQLite `market_daily`）**：汇总最新 `trade_date` 全部股票成交额，连接超时 `15.0s` + `PRAGMA busy_timeout=15000`。

### 2. 参数与判断条件
| 参数名 | 默认值 / 范围 | 判断条件与动作 |
|---|---|---|
| `DEFAULT_THRESHOLD_TRILLION` | `1.50` 万亿（页面可配范围 `0.30 ~ 10.00` 万亿） | `turnover_trillion < threshold_trillion` → **`is_depressed = True`（市场低迷期）** |
| `enabled` | `True`（可开关） | `enabled == True` 且 `is_depressed == True` 时触发全局硬闸门 |
| **推荐准入拦截** | 强制执行 | 低迷期内**强制暂停所有买入推荐**（主表上方红框警示，即使个股技术达标也不输出买入建议） |
| **结论卡文案联动** | 结合方向 `direction` | `偏弱` →「大盘低迷且结构偏弱 · 坚决回避不抄底」；`偏强/震荡` →「大盘低迷期 · 暂观望不追高」 |
| **预测线单边压制** | `raw_drift > 0` | 仅对**上涨预期**乘以 `0.75`（打 7.5 折）；`raw_drift <= 0`（下跌）**完全不打折** |

---

## 三、模块二：外围风向标（`analysis/external_market_service.py`）

### 1. 监控标的与极端预警条件（`extreme_warning`）
只要满足以下 **任意 1 条**，即触发 `extreme_warning = True`（红牌预警「防次日低开与冲高回落，严控追高仓位」）：
- **纳斯达克指数**：`nasdaq_pct <= -2.0%`
- **富时中国 A50**：`a50_pct <= -2.0%`
- **离岸人民币（USD/CNH）**：`cnh_pct >= +0.60%`（人民币急贬）

### 2. 综合风向打分（`score`）与信号评级
| 指标 | 加分条件（利好 A 股） | 扣分条件（利空 A 股） | 中性区间 |
|---|---|---|---|
| **富时 A50** | `a50_pct >= +0.5%` → **`+2`** | `a50_pct <= -0.5%` → **`-2`** | `(-0.5%, +0.5%)` → `0` |
| **纳斯达克** | `nasdaq_pct >= +0.8%` → **`+1`** | `nasdaq_pct <= -0.8%` → **`-1`** | `(-0.8%, +0.8%)` → `0` |
| **离岸人民币** | `cnh_pct <= -0.25%`（升值）→ **`+1`** | `cnh_pct >= +0.25%`（贬值）→ **`-1`** | `(-0.25%, +0.25%)` → `0` |

- **最终信号判定**：
  - `extreme_warning == True` 或 `score <= -2` → **`外围逆风`**（`level = "warn"`）
  - `score >= +2` → **`外围顺风`**（`level = "ok"`）
  - 其余 → **`外围中性`**（`level = "neutral"`）
- **持久化**：按日写入 SQLite `external_windvane_history`（`UNIQUE(trade_date)`）。

---

## 四、模块三：隔夜催化扫描（`analysis/overnight_catalyst_service.py`）

- **数据采集**：拉取金十快讯（`flash-api.jin10.com`，`timeout = 6s`），汇总当日/隔夜最新财经快讯，结合用户自选股列表（36 只）送入 **DeepSeek-V3** 做产业链与个股关联映射。
- **输出字段**：每条命中催化包含 `code`、`impact`（利好/利空/中性）、`strength`（强/重/高/普通）、`reason`，按日缓存入 SQLite `overnight_catalyst_cache`（`trade_date` 主键）。

---

## 五、模块四：5 维度全研判融合三日预测折线与冻结引擎（`analysis/forecast_track_service.py`）

> **核心原则**：彻底取消所有人为 `±2%` 步长封顶、取消 `ATR <= 4.5%` 封顶、取消暴跌反向加分、取消支撑/压力夹逼；**仅保留 A 股板块物理涨跌停边界**，完全由真实行情与 5 大研判维度驱动。

### 1. 输入数据与去重防污染
- 从 `market_daily` 加载 `<= anchor_date` 的最近 120 根前复权日线（绝不偷看未来 K 线），按标准化 `YYYY-MM-DD` 日期去重（防止 `002269` 与 `002269.SZ` 重复计日）。
- 计算基础量价指标：
  - `ma5`：近 5 日收盘均价；`ma20`：近 20 日收盘均价
  - `ret5`：近 5 个交易日累计涨跌幅；`ret5_daily = ret5 / min(5, n-1)`（近 5 日真实日均涨跌幅）
  - `ret20`：近 20 个交易日累计涨跌幅
  - `atr_pct`：近 14 日真实波幅均值占比 `max(0.001, mean(TR / prev_close))`（**无上限封顶**）
  - `vol_ratio = vol5 / vol20`（5 日均量 / 20 日均量）
  - `support_price = round(max(0.01, max(low_20d, close * (1 - 2.2 * atr_pct))), 2)`（若 `>= close` 则取 `close * (1 - 1.5 * atr_pct)`）
  - `resistance_price = round(min(high_20d, close * (1 + 2.5 * atr_pct)), 2)`（若 `<= close` 则取 `close * (1 + 1.5 * atr_pct)`）

### 2. 5 大研判维度精确打分公式

#### 维度 ①：量价趋势结构（`pv_score`，范围 `-0.80 ~ +0.80`）
- 收盘价站上 5 日线（`close >= ma5`）：**`+0.30`**，否则 **`-0.30`**
- 均线多头（`ma5 >= ma20`）：**`+0.25`**，否则 **`-0.25`**
- 5 日动量贡献：`max(-0.25, min(0.25, ret5 * 2.5))`

#### 维度 ②：多周期有效因子（`factor_score`，范围 `-0.35 ~ +0.35`）
- **20 日趋势斜率因子**：`ret20 > +5%` → **`+0.15`**；`ret20 < -5%` → **`-0.15`**；中间区间 → `ret20 * 2.0`
- **量价共振因子**：`vol_ratio >= 1.15` 且 `ret5 > 0` → **`+0.10`**；`vol_ratio >= 1.15` 且 `ret5 < -2%` → **`-0.10`**
- **5 日收盘位置强度因子**：`pos5 = (close - low5) / (high5 - low5)`；`pos5 >= 0.75` → **`+0.10`**；`pos5 <= 0.25` → **`-0.10`**

#### 维度 ③：风险排雷红线（`risk_score`，范围 `-0.45 ~ 0.00`）
- **近 5 日跌停计数**（单日跌幅 `<= -9.5%`）：`>= 2` 次 → **`-0.25`**；`== 1` 次 → **`-0.10`**
- **面值退市风险区**：`close < 1.05` 元 且 `ret5 < -5%` → **`-0.15`**
- **20 日深度破位**：相对 20 日最高价回撤 `dd20 <= -22%` → **`-0.10`**
- 汇总截断于 `[-0.45, 0.00]`。

#### 综合方向判定（`score`）
- `score = max(-1.0, min(1.0, pv_score + factor_score + risk_score))`
- **`score >= +0.22`** → **`偏强`**
- **`score <= -0.22`** → **`偏弱`**
- **`-0.22 < score < +0.22`** → **`震荡`**

#### 维度 ④：隔夜催化 + 外围风向标（仅修正次日 `T+1`，且强制校验 `trade_date >= anchor_date` 新鲜度）
- **隔夜催化**（`overnight_catalyst_cache`）：
  - 强利好（含“强/重/高”）→ **`+2.5%`**；普通利好 → **`+1.5%`**
  - 强利空 → **`-2.5%`**；普通利空 → **`-1.5%`**
- **外围风向标**（`external_windvane_history`）：
  - `extreme_warning == True` 且 `a50_pct < 0` → **`-1.0%`**
  - `a50_pct >= +1.0%` → **`+0.5%`**；`a50_pct <= -1.0%` → **`-0.5%`**

#### 维度 ⑤：1.5 万亿大盘成交额环境 + 物理涨跌停边界
- **真实基础日斜率**：`raw_drift = 0.5 * (score * atr_pct) + 0.5 * ret5_daily`
- **大盘低迷单边压制**：若 `market_depressed == True` 且 `raw_drift > 0`，则 `raw_drift *= 0.75`（下跌不压制）
- **A 股板块物理涨跌停上限（`limit_pct`）**：
  - 创业板（`30xxxx`）/ 科创板（`688xxx`）：**`±20%`**
  - 北交所（`8xxxxx` / `4xxxxx` / `92xxxx`）：**`±30%`**
  - 主板（`00xxxx` / `60xxxx`）：**`±10%`**
- **未来 3 日预测点递推（价格下限 `0.01` 元）**：
  - `daily_drift = clamp(raw_drift, -limit_pct, +limit_pct)`
  - **`target_1d`**（第 1 日）：`close * (1 + clamp(daily_drift + catalyst_boost + external_boost, -limit_pct, +limit_pct))`
  - **`target_2d`**（第 2 日）：`target_1d * (1 + clamp(daily_drift * 0.85, -limit_pct, +limit_pct))`
  - **`target_3d`**（第 3 日）：`target_2d * (1 + clamp(daily_drift * 0.70, -limit_pct, +limit_pct))`

### 3. 冻结、锁盘与依赖校验规则
- **盘前覆盖、开盘永锁**（`_is_before_next_open`，统一 `Asia/Shanghai` 时区）：
  - 基准日 `anchor_date` 当天盘后及次一交易日 **`09:30` 之前**（且无次日 K 线），每次重新研判均更新并保留最新冻结值；
  - 一旦到达次日 `09:30` 或已有次日 K 线，记录在 `stock_forecast_tracks`（`UNIQUE(code, anchor_date)`）**永久锁定不可篡改**。
- **盘后日线强依赖校验**（`batch_freeze_watchlist_tracks`）：
  - 批量冻结前逐股核验 `market_daily` 是否已有 `anchor_date` 日线；若 `0` 只入库，直接返回 `status = "waiting_eod_data"` 并在页面红字提示「依赖未就绪：今日盘后日线尚未采集入库」，绝不盲跑制造假失败。
  - 状态文件 `watchlist_freeze_status.json` 采用 `.tmp + os.replace` 原子写入。

---

## 六、模块五：个股综合评分、排雷与健康度补齐

### 1. 综合评分权重与评级阈值（`analysis/opportunity_scorer.py:325-352`）
- **评级阈值（`RATING_THRESHOLDS`）**：
  - `S` 级：`>= 85`（强烈推荐）
  - `A+` 级：`82 ~ 85`
  - `A` 级：`78 ~ 82`
  - `B` 级：`70 ~ 78`
  - `C` 级：`< 70`
- **维度权重（`DIMENSION_WEIGHTS`，总和 `1.00`）**：
  - 量化信号 `quantitative`：`0.30`
  - 量价健康 `volume_health`：`0.24`
  - 位置时机 `position_timing`：`0.12`
  - 技术分析 `technical`：`0.12`
  - 板块强度 `sector`：`0.08`
  - 龙虎榜 `dragon_tiger`：`0.06`
  - 流动性 `liquidity`：`0.05`
  - 基本面 `fundamental`：`0.03`
  - 事件 `events` / 情绪 `sentiment`：`0.00`（回测中性，不加权）
- **风险与口径约束**：
  - 连续跌停红牌：近期连续跌停 `>= 2` 次触发重大风险排除标记；
  - RSI 超买阈值：`> 90`（底部启动放宽至 `> 98`）；
  - 惩罚封顶 `V54_PENALTY_CAP = 25`；单调性保护：基础七维分 `< 70` 时总分压回 `81.5`；
  - 规则校准（`analysis/scoring_rules.py`）：`sim_score_high_threshold = 76`、`sim_adj_cap = 95`、`fut_bear_threshold = -8000`。

### 2. 健康度与估值流动性自动补齐（`analysis/health_indicator_hydrator.py`）
- 优先拉取腾讯批量行情补齐 `PE / PB / 总市值 / 流通市值 / 换手率`；
- 本地 `market_daily` 计算 20 日日均成交额与流动性指标；
- 结合 `daily_basic` 与 `financial_statement` 补齐基本面覆盖（典型个股如 `002269` / `002617` 达 `8/15`，`601800` 达 `9/15`）。
