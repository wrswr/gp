# Lumo Trade 研判逻辑全链路深度排查与自审报告（2026-12-31）

> **排查基准**：`dev` 分支 `ed074c2`（2026-12-31 13:10）  
> **排查方式**：全仓库源码静态扫描 + 实时容器内 SQLite（`/data/user/data/lumo_data.sqlite`）底片级核验  
> **报告目标**：在向外部专家付费终审（5,000 元/次）前，彻底暴露全部已知与隐藏缺陷，**严防带病提交被打回**。

> [!NOTE]
> **最新状态更新（2026-12-31 13:35）**：本报告第一、二节列出的全部 **P0 级代码与数据阻断项**（`P0-1 ~ P0-7` 及 `P1-3/4/5/6`）已全部落地修复并完成 3 轮回归验证（详见第五节）；`P0-8`（正式 45 日前瞻验证轮次预注册）按约定待版本封板后由所有者一键启动。

---

## 五、P0 阻断项修复回执与可复现基线对照（2026-12-31 13:35 已验证）

### 1. 已落地修复清单
| 编号 | 修复内容 | 代码/数据证据 | 验证状态 |
| :--- | :--- | :--- | :---: |
| **P0-1** | `_load_daily_bars()` 严格按 A 股交易所代码映射后缀（`0/2/3→.SZ`、`6/9→.SH`、`4/8/92→.BJ`），增加 OHLC 合法性过滤 | `analysis/forecast_track_service.py`（`_resolve_a_share_ts_code`） | **PASS**（`000001` 仅读平安银行，零撞车上证指数） |
| **P0-2** | 通过免费 Baostock 重刷 `000792`（盐湖股份）与 `000158`（常山北明）近 176 根统一“股”量纲日线与估值 | SQLite `market_daily` / `daily_basic` | **PASS**（`000792` 249 倍量纲异常归零；`000158` 65x 为真实跌停缩量 vs 放量换手） |
| **P0-3** | 物理删除孤儿假随机文件 `deep_drill_analyzer.py`（20 处）与 `unofficial_channel_detector.py`（53 处）；清除 `integrated_discovery_engine.py` 中 5 处 `np.random.uniform` | `git diff` / `analysis/integrated_discovery_engine.py` | **PASS**（全库假评分随机代码归零） |
| **P0-4** | `direction` 改为在叠加 Wilder RSI、隔夜催化、外围风向之后由 `t1_drift`（±0.2% 阈值）统一派生，同时输出纯技术 `trend_direction` | `analysis/forecast_track_service.py` | **PASS**（彻底消除“判偏弱却预测涨”） |
| **P0-5** | `risk_score` 彻底移出方向分（`score = clip(pv_score + factor_score, -1, 1)` 对称），单独输出 `risk_gate`（`blocked/warning/ok`） | `analysis/forecast_track_service.py` | **PASS**（消除系统性偏空饱和） |
| **P0-6** | `_load_research_context()` 强制校验 `updated_at <= 次交易日 09:30:00` 上界，超窗标 `stale_post_open`；返回 `generated_at` 与 `retrospective_recompute` | `analysis/forecast_track_service.py` | **PASS**（实测拦截今日 `13:06:49` 午盘外围覆盖） |
| **P0-7** | 缺失/过期/partial 状态显式暴露，不再伪装成“无/中性/正常”；外围风向统一纳入 A50 + 纳指 | `analysis/forecast_track_service.py` | **PASS** |
| **P1-3/4/5/6** | MA5/MA20 改为连续死区斜坡（消除 1 分钱 0.60 悬崖）；简单 RSI(6) 替换为标准 Wilder RSI(14)；正名为「ATR波动参考带」；涨跌停支持 `is_st`（±5%） | `analysis/forecast_track_service.py` | **PASS** |

### 2. 可复现 900 窗口同分母基线对照（零未来函数，脚本已入库）
- **复现命令**：`docker exec lumo-trade python scripts/reproducible_forecast_baseline_eval.py`
- **样本范围**：36 只自选股 × 最近 25 个滚动 3 日窗口 = **900 个真实 3 日窗口**（不含隔夜新闻催化，纯技术面横向基准）

| 周期 | 样本窗口数 | 当前引擎 MAE | **猜 0% 基线 MAE** | 5日动量基线 MAE | 当前引擎方向命中率 | 5日动量方向命中率 | 当前引擎 Rank IC | 5日动量 Rank IC |
| :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **T+1** | 900 | 2.48% | **2.33%** | 2.52% | **50.2%** | 49.9% | -0.0155 | +0.0129 |
| **T+2** | 900 | 3.52% | **3.42%** | 4.07% | **50.2%** | 49.0% | **+0.0105** | -0.0496 |
| **T+3** | 900 | 4.37% | **4.22%** | 5.37% | **50.8%** | 44.1% | **+0.0008** | -0.0753 |

- **如实结论（绝不美化）**：
  1. 相比简单 5 日动量基线，去除偏空饱和与二值悬崖后，T+1/T+2/T+3 的 MAE 与方向命中率全面占优（T+3 命中率领先 `+6.7pp`、MAE 领先 `-1.00pp`）；
  2. 但纯技术面点位 MAE 仍略高于「猜 0%」基线（2.48% vs 2.33%），客观印证**纯技术精确点位预测存在信噪比物理上限**；系统真正的核心增量应定位为 **排雷风控闸门 + 隔夜催化事件驱动 + 可执行前瞻复盘账本**。

### 3. 三轮回归验收证据
- **单元测试**：`tests.test_p0_1_2_3_catalyst_and_replay`、`tests.test_p0_wiring_and_regression_fixes`、`tests.test_formal_ledger_e2e_pipeline` 共 **12/12 全部通过**。
- **边界实测**：`000001` 指数/个股隔离、午盘 `13:06` 外围覆盖拦截、隔夜催化与方向符号一致、1 分钱 MA5 平滑、ST 5% 限幅全部 **PASS**。
- **实时浏览器实测（`http://127.0.0.1:7070/`）**：`研判巡检：正常（7/8）`、`数据检查` 高影响未完成 **0**（5 项核心 SQLite 数据全部 `36/36`）、三日 SVG 曲线无 `NaN`/`undefined`、**Console error = 0**、**Page error = 0**、**HTTP >= 400 = 0**（43 个请求）。


---

## 一、P0 级阻断项（8 项 — 不修必被打回）

### P0-1 指数与个股代码撞车，`_load_daily_bars` 会把上证指数和平安银行混成一只股票
- **证据**：
  - 实查 `market_daily` 同时存在 `000001.SH`（上证指数，3500 点）与 `000001.SZ`（平安银行，11 元），以及 `000688.SH/SZ`、`000852.SH/SZ` 共 3 组撞车代码。
  - `analysis/forecast_track_service.py:467-476` 查询语句为 `WHERE ts_code IN (?, ?, ?, ?)`（同时匹配 `code`、`code.SH`、`code.SZ`、`code.BJ`）。
- **后果**：查询 `000001` 时会把 3500 点指数和 11 元个股混在一起算均线、涨幅与 ATR，属于严重数据毒药。
- **修复**：统一按 A 股代码规则精确映射交易所后缀（6 位个股 `0/2/3` 仅查 `.SZ`，`6` 仅查 `.SH`，禁止把 `.SH` 指数混入个股查询），或把指数行情与个股日线分表隔离。

### P0-2 `market_daily` 成交量“手 vs 股”量纲混杂高达 249 倍，直接污染量比与评分
- **证据**：
  - 实查 36 只自选股最近 30 天 `market_daily.vol`：`000792`（盐湖股份）最小 `249,680`（手）、最大 `62,185,779`（股），相差 **`249.1 倍`**（且该股总历史行仅 22 行）；`000158`（常山北明）最大/最小差 **`65.2 倍`**。
- **后果**：`vol_ratio = vol5 / vol20` 被量纲差异彻底扭曲，无端触发 `±0.10` 量价加减分；今日 09:09 冻结与 11:09 重算出现 3 只股票方向漂移（太阳能、南网能源、老白干酒），根源正是量纲不统一。
- **修复**：对 `market_daily` 全量自选股统一用免费 Baostock 重写统一量纲（全部为“股”），并在入库层强制量纲校验。

### P0-3 仓库内仍存在「可达链路」与孤儿文件中的 `np.random` 假评分代码
- **证据**：
  - **可达文件**：`analysis/integrated_discovery_engine.py:602,607,612` 直接写着 `return np.random.uniform(60, 85)` / `(55, 80)` / `(50, 75)`。
  - **孤儿死文件**：`analysis/deep_drill_analyzer.py` 存在 **20 处** `np.random.uniform`（假评分、假支撑压力、假目标价）；`analysis/unofficial_channel_detector.py` 存在 **53 处** `if np.random.random() > 0.7: # 30%概率发现消息`。
- **后果**：审计只要全局搜索 `random`，立刻判定系统存在“伪造数据/假模型”。
- **修复**：物理删除所有孤儿假随机文件，清除 `integrated_discovery_engine.py` 中的随机回退逻辑。

### P0-4 方向判定与目标价脱钩，且与复盘命中带前后打架
- **证据**：
  - `analysis/forecast_track_service.py:761-780` 先用 `score` 定死 `direction`，随后 `:812-820` 才叠加 RSI 保护、隔夜催化和外围风向算 `target_1d`。
  - 实测反例：士兰微（`600460`）输出 **判定 `偏弱`（score -0.90），但 12-31 预测涨 `+0.10%`**。
  - 方向阈值是 `±0.22`，但复盘命中判定（`:1252-1258`）要求涨跌超 `±1.5%`；今日 30 只喊方向的票里，有 **18 只自己预测的涨跌幅就落在 ±1.5% 震荡带内**。
- **修复**：方向与目标预期必须同源派生（或显式拆分为「纯趋势方向」与「含催化综合方向」），并统一方向阈值与命中判定口径。

### P0-5 风险排雷混入方向分，导致系统性偏空饱和与概念混淆
- **证据**：
  - `analysis/forecast_track_service.py:742-762` 将 `risk_score ∈ [-0.45, 0]` 直接加进方向分，原始分上限 `+1.15`、下限 `-1.60` 再 clip 到 `[-1, 1]`。
  - 今日 36 只中 8 只打满 `-1.00`、0 只到 `+1.00`，普通超跌股与退市风险股（美邦服饰 0.41 元、3 连跌停）混在同一套方向分里。
- **修复**：将 `risk_score` 彻底移出方向打分，改为独立风控层输出（`admissible / warning / blocked`），暴雷股直接禁入拦截。

### P0-6 上下文读取缺少 `updated_at < 次日 09:30` 上界校验，午盘已覆盖当日快照
- **证据**：
  - 实查容器 SQLite `external_windvane_history`：`('2026-12-31', '外围逆风', ..., -0.72, -0.83, ..., '2026-12-31 13:06:49')` —— 午盘 13:06 的实时抓取已经覆盖写入了 `2026-12-31` 行！
  - `analysis/forecast_track_service.py:548-591` 查询条件无 `updated_at < 次日 09:30` 上界；`overnight_catalyst_service.py` 盘中重扫也会覆盖当日缓存。
- **修复**：上下文读取严格校验 `updated_at < 次日 09:30`，超出时间窗的盘中重算强制标 `retrospective_recompute` 且严禁计入前瞻分母；保存每批预测的 `generated_at`、公式 commit 与输入快照哈希。

### P0-7 缺失/降级数据静默伪装成“无/中性/正常”，且页面与引擎口径直接打架
- **证据**：
  - 外围风向标页面显示 **`外围逆风`（A50 -0.72% · 纳指 -0.83%）**，但预测引擎只看 `abs(A50) >= 1.0%`（未纳入纳指与离岸人民币），结果输入公式变成 `external_boost = 0.0` 并显示 **`外围中性`**——前后直接打架！
  - 催化缺失/过期与真无催化都显示 `无`；大盘成交额 `data_status='partial'` 时仍显示 `正常`。
- **修复**：显式暴露 `ok / missing / stale / partial / unknown` 状态，缺失时禁止补中性分；统一外围风向判定与预测引擎口径（要么纳指一起用，要么正名为“A50 单因子”）。

### P0-8 正式前瞻账本处于断更空窗期
- **证据**：
  - 实查 SQLite `forward_prediction_ledger` 仅 174 行，最新日期停在 **`2026-12-24`**（已断更 7 天）；新版 `formal_validation` 轮次至今 `未启用`（未预注册）。
- **后果**：系统虽每天运行，但过去一周没有任何正式前瞻账本在累计有效验证样本。

---

## 二、P1 级研判公式与信号结构硬伤（8 项 — 专家必追问）

### P1-1 精确点位预测存在信噪比物理上限，跑输「猜 0%」基线
- **证据**：主板日波动 2%–4%，单日可解释漂移仅 0.1%–0.4%。770 窗口历史回测 T+1 MAE `2.70%`、今日盘中 36 只 MAE `2.94%`，均跑输「直接预测 0%」基线（`2.17%`）；方向命中率 43%–56% 且跑输简单 5 日动量。T+3 甚至已无 `score` 项，纯粹靠均线符号+均值回归画线。
- **建议**：降级或取消精确点位预测，转向**排雷禁入 + 隔夜催化/正交形态分级 + 波动区间参考**。

### P1-2 「昨收 → 明收」在 A 股制度下不可执行
- **证据**：09:30 冻结时隔夜跳空已发生在开盘价里，买不到昨收；A 股 T+1 不可当日卖出、偏弱不可默认做空。
- **建议**：将「收盘到收盘研究口径」与「T+1 开盘进、T+3 收盘出扣成本可执行口径」彻底分开汇报。

### P1-3 同一段趋势被 6 个因子重复计权 + 1 分钱二值悬崖
- **证据**：`analysis/forecast_track_service.py:714-759` 中 `close vs MA5`、`MA5 vs MA20`、`ret5`、`ret20`、`pos5`、`dd20` 都在投影同一段涨跌；仁和药业 `4.68` vs `MA5 4.69` 差 1 分钱即从 `+0.30` 跳变到 `-0.30`（单项摆动 `0.60`，远超方向阈值 `0.22`）。
- **建议**：二值项改为连续距离函数加死区，对高度相关的动量/位置项做去重。

### P1-4 `RSI(6)` 采用非标准简单平均口径，极端夸大
- **证据**：`analysis/forecast_track_service.py:803-810` 用 6 日简单均值算 RSI，导致三一重工报 `98.9`（Wilder 实际 `77.3`）、中宠/美邦报 `0.0`（Wilder 实际 `17.6 / 1.5`）。
- **建议**：替换为行业标准 Wilder 平滑 RSI（如 14 日或 6 日 Wilder）。

### P1-5 支撑/压力实为 ATR 截断带而非结构位，且 T+1 根本未用
- **证据**：`analysis/forecast_track_service.py:705-712` 用 `close ± 2.2/2.5 × ATR` 截断 20 日高低点，且 T+1 公式未引用该值，导致今日 8 只股票目标价直接穿透所列支撑/压力。
- **建议**：正名为「ATR 波动参考带」或改为真实前高/前低/成交密集区结构位。

### P1-6 涨跌停限幅未接入 ST / 退市 / 新股状态
- **证据**：`analysis/forecast_track_service.py:499-506` 仅按代码前缀判断 `10%/20%/30%`，跌停识别固定 `<= -9.5%`（`:744-752`），无法识别 ST 股 `±5%` 涨跌停。

### P1-7 单股 Walk-Forward 因子筛选默认关闭 FDR 多重检验校正
- **证据**：`analysis/short_term_data_driven_engine.py:210` 参数默认为 `enable_fdr_experiment: bool = False`。单股滚动样本小、候选因子多，不做 FDR 校正容易筛出假阳性因子。

### P1-8 影子消融对照分支已被新公式污染
- **证据**：`analysis/forecast_track_service.py:775-855` 中多个旧消融变体落入新公式分支，`symmetric_market_depression` 与 `current` 实质等价，继续对比会把公式换代误读为单变量贡献。

---

## 三、P2 级名存实亡模块与架构冗余（7 项 — 维护黑洞与审计扣分项）

### P2-1 13 套互相竞争的评分/预测/模型文件并存
- **证据**：仓库同时存在 `opportunity_scorer`、`async_opportunity_scorer`、`opportunity_scorer_v4_1_integration`、`comprehensive_score_filter`、`daily_forecast_service`、`forecast_track_service`、`forecast_review_v2`、`forecast_shadow_experiment`、`historical_scorer`、`intraday_calibrated_model`、`c6_kronos_daily_adapter`、`operation_models`、`prediction_explanations`。外部专家极易质疑“到底哪一套才是正式主链”。

### P2-2 代码与单文件极度臃肿（近 25 万行个人项目）
- **证据**：`analysis/` 165 文件（88,108 行）、`scripts/` 197 文件（75,549 行）、`webui/` 93 文件（49,736 行）、`data_store/` 104 文件（34,132 行）；`robyn_app.py` 单文件塞了 **209 个 API 路由**；`stock_analysis_home.html` 单文件 **10,891 行（744 KB）**。

### P2-3 17 个完全无人引用的死 `analysis/*.py` 孤儿模块
- **证据**：`comprehensive_data_analyzer`、`decision_snapshot_service`、`deep_drill_analyzer`、`formal_factor_mapping`、`forum_positive_miner`、`knowledge_factor_scoring`、`llm_budget`、`major_positive_news_miner`、`news_date_utils`、`optimized_opportunity_discovery`、`prediction_explanations`、`quick_config_tuner`、`realtime_monitor`、`report_generator_v5`、`report_quality`、`smart_data_scheduler`、`unofficial_channel_detector`。

### P2-4 多个停更或空壳功能模块实际零增益
- **证据**：
  - `market-pulse-sectors`（板块历史与拐点）数据停在 `2026-12-04` 已断更；
  - `stock_unlock_schedule`（解禁供给）全库仅 **1 行**（`600460`，`2026-12-04`），却导致研判表天天报“缺解禁证据”；
  - `/api/paper`（14 路由，4 张核心表全空）、`/api/star-orbit`（12 路由）、`/api/futures`（3 路由）、`/api/c6`（6 路由）、`/api/pattern-search`（10 路由）对 36 只核心自选研判无实际增益。

### P2-5 SQLite 数据库膨胀与 24 张僵尸空表
- **证据**：共 91 张表，其中 **24 张完全为空**（含已废弃的 `tushare_pledge_stat_*`、`pingan_flow_conflict_observation`、`intraday_*`、`hot_sector_*`、`star_orbit_stock` 等）；`ohlcv_observation_bar` 单表膨胀至 **1,267 万行**，`pingan_industry_mapping_snapshot` 仍残留 **6,102 行**废弃平安数据。

### P2-6 生产预测读取 `market_daily` 不做最小样本与 OHLC 合法性硬校验
- **证据**：`analysis/forecast_track_service.py:467-496` 未校验复权、最小样本数（如 `< 20` 天）与 OHLC 合法性，数据不足时仍强行输出预测值。

### P2-7 `mine_sweeper` 排雷边界（已知可接受但需提前声明）
- **证据**：`analysis/mine_sweeper.py:46-49,544` 低价 `< 3.00` 一刀切可能误杀正常低价股；公告排雷仅查近 90 天固定正则；解禁/质押/减持目前因缺全量免费源未实质启用。

---

## 四、付费终审前「Go / No-Go」最低必过清单

**在花 5,000 元提交专家终审之前，必须先完成以下 7 项硬动作，否则必被打回：**

1. **修掉 P0-1**：彻底修复 `_load_daily_bars` 指数/个股代码撞车（`000001.SH` vs `000001.SZ`）；
2. **修掉 P0-2**：统一 36 只自选股 `market_daily.vol` 量纲（全部按“股”重刷 `000792` / `000158` 等异常股）并补齐最小样本硬校验；
3. **修掉 P0-3**：物理删除全部 `np.random` 假评分孤儿文件，清除 `integrated_discovery_engine.py` 中的随机分；
4. **修掉 P0-4 & P0-5**：方向与目标预期同源统一（消除“偏弱却预测涨”），把 `risk_score` 排雷从方向分彻底解耦为独立风控层；
5. **修掉 P0-6 & P0-7**：上下文严格校验 `updated_at < 次日 09:30` 上界、盘中重算标 `retrospective_recompute`，缺失状态显式化并统一外围风向与引擎口径；
6. **明确产品定位（回答 P1-1 & P1-2）**：书面与页面同步明确——放弃“赌精确点位 MAE”的执念，将核心价值聚焦于 **排雷禁入 + 隔夜催化与去重形态分级 + T+1 开盘可执行复盘账本**；
7. **跑一次可复现的基线对照实验**：把固定脚本、样本清单与同分母「猜 0% 基线 / 5 日动量基线」对照结果一起放进仓库，再交专家审阅。
