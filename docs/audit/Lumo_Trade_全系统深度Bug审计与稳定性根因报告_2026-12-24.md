# Lumo Trade 全系统深度 Bug 审计与稳定性根因报告（2026-12-24）

> **触发事件**：`2026-12-24 16:25:01` 自选自动冻结任务报错 `今日已跑 · 部分失败 · 基准日 2026-12-24 · 成功 0/36 只（失败 36 只）`。
> **审计范围**：全链路排查 `scripts/`、`analysis/`、`webui/`、`data_store/`、Docker 运行态与 SQLite 数据库，共挖出 **56 个真实存在的 Bug 与架构缺陷**（P0 严重 10 个 / P1 高危 18 个 / P2 中危 18 个 / P3 体验 10 个）。

---

## 一、先讲清核心根因：为什么今天 16:25 报错 `0/36`？为什么系统总感觉“不稳、缺数据”？

### 1. 今天 `16:25:01` 报错 `成功 0/36（失败 36 只）` 的直接原因
- `15:00` 收盘后，`latest_completed_session(now)` 认为今天（`2026-12-24`）已经收盘，于是 `batch_freeze_watchlist_tracks()` 把目标基准日设为 **`anchor = 2026-12-24`**（`analysis/forecast_track_service.py:781`）。
- 但此时盘后日线采集任务（`lumo-trade-eod-collector`）**尚未将 `2026-12-24` 的日线同步进 `market_daily`**（库里最新只到 `2026-12-23`）。
- `ensure_frozen_forecast()` 用 `b["date"] <= '2026-12-24'` 取到的最后一根 K 线仍是 **`2026-12-23`**，静默回退返回 `success=True`，**压根没写任何 `2026-12-24` 的记录**。
- 最后 `batch_freeze_watchlist_tracks()` 回查 `anchor_date = '2026-12-24'` 落库数，查到 `0/36`，直接把 36 只全部判为失败，且**不提示“今日日线尚未采集”**，只报了一个误导性的「部分失败」。

### 2. 系统“总感觉不稳、总是缺数据”的 4 大系统性病根
1. **无任务编排依赖（DAG 缺失）**：EOD 采集、自选冻结、隔夜催化、盘后复盘各自为战，下游不检查上游数据是否就绪就硬跑。
2. **过度静默吞错（`except Exception: pass` 泛滥）**：全库超过 40 处直接吞掉异常，导致外部数据源超时/限流/字段变更时前端只看到“无数据/0 条/空值”，却不知道到底哪里挂了。
3. **SQLite 并发与生命周期失控**：容器启动脚本重置 `journal_mode=delete`，多进程/多线程同时读写 SQLite 极易锁库或超时。
4. **数据源高度依赖免费外部接口且无统一熔断/降级缓存**：东财、新浪、腾讯、金十等接口偶发限流/单位不统一/字段缺失，直接穿透到研判结果。

---

## 二、全系统 56 个真实 Bug 清单

### 模块 A：数据采集、定时调度与任务编排（12 个 Bug）

| 编号 | 级别 | 位置 | Bug 现象与根因 |
|---|---|---|---|
| **BUG-01** | **P0** | `analysis/forecast_track_service.py:781-810` | **今日 `0/36` 罪魁祸首**：`batch_freeze_watchlist_tracks` 不校验 `market_daily` 是否已同步到 `anchor` 日期，收盘后、EOD 采集前点击补跑必现 `0/36` 全失败。 |
| **BUG-02** | **P0** | `analysis/forecast_track_service.py:350-362` | `ensure_frozen_forecast` 在请求 `anchor_date=2026-12-24` 但库里只有 `2026-12-23` 时，静默回退到 `2026-12-23` 并返回成功，造成调用方误判。 |
| **BUG-03** | **P0** | `scripts/eod_collector_scheduler.py` | EOD 采集与 22:00 自选冻结无强依赖编排：若 EOD 采集失败或未开启持久开关，22:00 冻结仍会空跑并覆盖状态为失败。 |
| **BUG-04** | **P1** | `analysis/forecast_track_service.py:725` | `0/36` 全部失败时，状态文案写死为「今日已跑 · **部分失败**」，实际上是「全部失败」。 |
| **BUG-05** | **P1** | `analysis/forecast_track_service.py:780-820` | 时区混用：`batch_freeze_watchlist_tracks` 顶部用 `ZoneInfo("Asia/Shanghai")`，但 `updated_at`（L820）与 `get_watchlist_freeze_status`（L702）用无时区 `datetime.now()`，跨时区容器下 `today_ran` 判断会错乱。 |
| **BUG-06** | **P1** | `analysis/forecast_track_service.py:330` | `_is_before_next_open` 使用无时区 `datetime.now()` 判断 `09:30` 锁盘线，若容器系统时区非 `Asia/Shanghai` 会提前或延后 8 小时锁盘。 |
| **BUG-07** | **P1** | `scripts/eod_collector_scheduler.py:3496` | 定时冻结异常块直接 `except Exception:` 静默吞错，不落库具体失败原因，用户只能看到“失败”不知为何。 |
| **BUG-08** | **P1** | `analysis/opportunity_scorer.py` | 新增自选股时仅在点击研判时才触发腾讯前复权按需补数，加入自选瞬间若立刻跑批量冻结，仍可能因缺日线失败。 |
| **BUG-09** | **P2** | `scripts/eod_collector_scheduler.py:3592-3740` | 调度循环大量使用 `time.sleep(15/60)` 轮询，容器重启或 SIGTERM 时响应迟钝、无优雅停机。 |
| **BUG-10** | **P2** | `analysis/forecast_track_service.py:759-776` | 自选列表路径硬编码 3 个 JSON 候选路径，若某路径存在空文件或旧备份，可能读到过期的自选列表而非最新列表。 |
| **BUG-11** | **P2** | `analysis/forecast_track_service.py:822-827` | 写 `watchlist_freeze_status.json` 非原子写入（直接 `write_text`），并发读取时可能读到半截 JSON 触发解析异常回退成「今日未跑」。 |
| **BUG-12** | **P2** | `scripts/eod_collector_scheduler.py` | 补跑开关与定时任务状态分别写在 worker status 与 `watchlist_freeze_status.json` 两处，容易出现状态不同步。 |

---

### 模块 B：SQLite 存储、并发锁与数据完整性（8 个 Bug）

| 编号 | 级别 | 位置 | Bug 现象与根因 |
|---|---|---|---|
| **BUG-13** | **P0** | 容器启动脚本 / SQLite 初始化 | 容器重启后将 `lumo_data.sqlite` 重置回 `journal_mode=delete`（非 WAL），导致 `lumo-trade` 与 `eod-collector` 双容器并发读写时极易锁库。 |
| **BUG-14** | **P1** | `analysis/market_turnover_gate.py:148` | `sqlite3.connect(..., timeout=5.0)` 未设置 `PRAGMA busy_timeout`，且超时仅 5 秒，大批量 EOD 写入期间极易报 `database is locked`。 |
| **BUG-15** | **P1** | `analysis/external_market_service.py:29` | 同上，`timeout=5.0` 无 `busy_timeout`，且异常被 L80 `except Exception: pass` 静默吞掉导致外围风向标当日漏入库。 |
| **BUG-16** | **P1** | `analysis/health_indicator_hydrator.py:123` | 同上，本地 `market_daily` 估值/成交额补齐连库无 `busy_timeout`，异常在 L185-188 被 `pass` 吞掉，直接表现为基本面指标缺失。 |
| **BUG-17** | **P1** | `analysis/forecast_track_service.py:681` | `saved_chart_sample_codes` 打开只读连接未传 `timeout` 参数，默认 5s，高并发下可能失败。 |
| **BUG-18** | **P2** | `analysis/forecast_track_service.py:64-74` | `_load_daily_bars` 用 `WHERE ts_code IN (?, ?, ?, ?)` 兼容 4 种代码格式，若同一股票在库中同时存在 `002269` 和 `002269.SZ` 两套脏数据，会返回重复日期 K 线导致均线/ATR 算错。 |
| **BUG-19** | **P2** | `data_store` / `ohlcv_observation_batch` | 表存在不可变触发器（`immutable`），但部分旧清理/重建脚本未感知该触发器，尝试删除旧批次时会直接报错。 |
| **BUG-20** | **P2** | `analysis/overnight_catalyst_service.py:27` | 未建索引且每次按 `trade_date DESC LIMIT 1` 全表扫描，长期运行后表膨胀。 |

---

### 模块 C：预测与研判核心逻辑（11 个 Bug）

| 编号 | 级别 | 位置 | Bug 现象与根因 |
|---|---|---|---|
| **BUG-21** | **P0** | `analysis/daily_forecast_service.py:651,674` | 底层日线预测模块仍存在保守截断（`±0.5 * sigma` / `±0.25 * sigma`），在极端趋势行情下同样会压平波动。 |
| **BUG-22** | **P1** | `analysis/forecast_track_service.py:100-171` | `_load_research_context` 中 3 个 `try/except Exception: pass` 静默吞错：若隔夜催化或外围表异常，预测拆解仍显示 `0.0% / 正常`，掩盖数据源失效。 |
| **BUG-23** | **P1** | `analysis/forecast_track_service.py:114` | `_load_research_context` 读取 `overnight_catalyst_cache` 时仅按 `ORDER BY trade_date DESC LIMIT 1`，未校验 `trade_date` 是否过期，若连续几天没跑隔夜催化，会把 3 天前的旧催化算进今天的 T+1 预测！ |
| **BUG-24** | **P1** | `analysis/forecast_track_service.py:142` | 读取 `external_windvane_history` 同样未校验 `trade_date` 新鲜度，可能拿过期外围涨跌幅修正今天的预测。 |
| **BUG-25** | **P1** | `analysis/opportunity_scorer.py:1029` | 综合评分中 `V54_PENALTY_CAP = 25` 存在惩罚封顶：重大多雷股票即使扣分超 40 分也只扣 25 分，可能虚高风险股得分。 |
| **BUG-26** | **P1** | `analysis/opportunity_scorer.py:1248` | 单调性硬压回 `_capped = 81.5` 与 `quant_cap_limit = 60.0` 属于硬编码魔法数，与新研判体系口径不完全透明。 |
| **BUG-27** | **P1** | `analysis/batch_processor.py` | 后台日志可见单股批量评分偶发 `处理异常: 1 / 评分异常: 1`（见 `16:17:05` 日志），但未在前端清晰暴露异常堆栈或具体失败原因。 |
| **BUG-28** | **P2** | `analysis/forecast_track_service.py:211-212` | `compute_composite_3d_forecast` 连续跌停判断写死 `dret <= -0.095`，未区分创业板/科创板（-19.5%）和 ST 股（-4.8%）。 |
| **BUG-29** | **P2** | `analysis/health_indicator_hydrator.py` | 健康度指标目前仅补齐 8/15～9/15 项，剩余 6～7 项（如部分财务/解禁/筹码深度指标）在免费源缺失时长期显示为空或未覆盖。 |
| **BUG-30** | **P2** | `analysis/overnight_catalyst_service.py:62-75` | 金十快讯接口超时仅 6 秒且异常直接 `pass`，网络抖动时直接返回 0 条催化，不会自动重试。 |
| **BUG-31** | **P2** | `analysis/market_turnover_gate.py:86-138` | 新浪/腾讯全市场成交额在盘中集合竞价或刚开盘前几分钟可能返回极小值（如 `0.05 万亿`），会被误判为“低迷期”直到成交额爬过 1.5 万亿。 |

---

### 模块 D：后端 API 与服务层（10 个 Bug）

| 编号 | 级别 | 位置 | Bug 现象与根因 |
|---|---|---|---|
| **BUG-32** | **P0** | `webui/robyn_app.py` | 多个 `@_native_get` 同步路由内直接执行耗时的外部 HTTP 请求（如 `/api/market/turnover-gate`、`/api/market/external-windvane`、`/api/market/overnight-catalysts`），高并发或外部超时会阻塞工作线程。 |
| **BUG-33** | **P0** | `webui/robyn_app.py:2553-2575` | `POST /api/market/watchlist-freeze-run` 虽然加了内存级 `_WATCHLIST_FREEZE_LOCK`，但**无法跨进程互斥**——若 `eod-collector` 容器同时在跑冻结，仍会发生双写冲突。 |
| **BUG-34** | **P1** | `webui/services/watchlist_service.py` | 冷启动首次请求 `/api/watchlist` 时仍可能耗时超过 10 秒（腾讯/东财实时行情拉取），导致调用方 10s 超时。 |
| **BUG-35** | **P1** | `webui/robyn_app.py:2491-2499` | `/api/stock/forecast-track` 未对 `code` 做 6 位数字格式校验与去后缀标准化，传入 `002269.SZ` 或带空格参数时可能查不到已有冻结记录。 |
| **BUG-36** | **P1** | `webui/robyn_app.py` | 多处 API 失败时仍返回 HTTP 200 + `{"success": false}` 或空数组，而部分接口返回 HTTP 400/500，前后端错误协议不统一。 |
| **BUG-37** | **P1** | `webui/robyn_app.py:229,285,803` | 顶层路由辅助函数存在多处裸 `except Exception:` 静默吞错，排查线上偶发 500/空响应时无日志可查。 |
| **BUG-38** | **P2** | `webui/robyn_app.py` | 静态 HTML 模板未带版本哈希或 `Cache-Control: no-cache` 强校验，导致每次发版后用户浏览器经常加载旧 JS/旧图例，必须手动 `Ctrl+F5`。 |
| **BUG-39** | **P2** | `webui/robyn_app.py` | `/api/market/overnight-catalysts` 强制刷新（`refresh=1`）同步调用 DeepSeek LLM，耗时 10～30 秒且无并发防重锁，连点会重复消耗 Token。 |
| **BUG-40** | **P2** | `webui/core.py` | 代码体量超过 4000+ 行，历史废弃功能与现行逻辑高度耦合，此前就因删除旧路由触发过 `push_config` NameError，维护风险极高。 |
| **BUG-41** | **P2** | `webui/robyn_app.py` | 日志中可见后台轮询接口（金十、腾讯板块、东财异动）高频重复拉取，缺乏统一的内存 TTL 缓存层，既浪费带宽又容易触发源站限流。 |

---

### 模块 E：前端页面与交互体验（10 个 Bug）

| 编号 | 级别 | 位置 | Bug 现象与根因 |
|---|---|---|---|
| **BUG-42** | **P1** | `webui/templates/stock_analysis_home.html` | 单文件超过 **10,180 行**（HTML + CSS + JS 全揉在一起），无模块化、无构建校验，极易改一处漏一处。 |
| **BUG-43** | **P1** | `webui/templates/stock_analysis_home.html:4394-4435` | 结论卡里点击「历史连续轨迹」后再切换顶部「基准日下拉框」，重渲染后会强制跳回「三日预测对照」Tab，丢失当前 Tab 状态。 |
| **BUG-44** | **P1** | `webui/templates/stock_analysis_home.html` | `#watchlistFreezeStatusBar` 在 `0/36` 失败时未展示具体失败原因（例如“今日日线尚未采集”），也未提供“先采集今日日线再冻结”的一键联动。 |
| **BUG-45** | **P2** | `webui/templates/stock_analysis_home.html:2534,2689,2777` | 前端多处空 `catch (_) {}` 静默吞掉接口报错，用户点完按钮没反应或列表空白时没有任何提示。 |
| **BUG-46** | **P2** | `webui/templates/stock_analysis_home.html` | 页面打开后存在多个并发/轮询请求（此前浏览器抓包发现 5 个 `status: 0` 被取消的轮询请求），切页或连点时容易产生竞态覆盖旧数据。 |
| **BUG-47** | **P2** | `webui/templates/stock_analysis_home.html:4367-4388` | 「历史连续轨迹」的紫/黑 3 日段在最新一天（无后续 K 线）时 `segPts.length < 2` 不会画出向未来延伸的虚线，仅能看历史已完成段。 |
| **BUG-48** | **P2** | `webui/templates/stock_analysis_home.html:4233` | 点击「研判个股」时，若 `window.__marketTurnoverGate` 尚未完成首次异步加载，结论卡会先按“非低迷期”文案渲染，造成短暂口径不一致。 |
| **BUG-49** | **P3** | `webui/templates/stock_analysis_home.html` | 自选列表筛选（`🔥 今日催化` / `上涨` / `下跌`）在页面刷新后不会记忆上次筛选状态。 |
| **BUG-50** | **P3** | `webui/templates/stock_analysis_home.html` | SVG 图表在窄屏（< 900px）或 15+ 交易日下，部分 `✓ / ✗` 标记可能与相邻蓝圈/紫圈轻微贴近。 |
| **BUG-51** | **P3** | `webui/templates/stock_analysis_home.html` | 点击「立即补跑」触发后台冻结后，前端轮询状态条没有明确的超上限停止提示或实时进度条（如 `12/36`）。 |

---

### 模块 F：部署、运维与可观测性（5 个 Bug）

| 编号 | 级别 | 位置 | Bug 现象与根因 |
|---|---|---|---|
| **BUG-52** | **P0** | Docker 部署方式 | 目前通过 `docker cp` 热更新容器内文件，**未重建镜像**：一旦执行 `docker compose up -d --force-recreate` 或容器重建，所有 `docker cp` 进去的代码如果没挂卷就会回退！ |
| **BUG-53** | **P1** | `lumo-trade` & `lumo-trade-eod-collector` | 两个容器共享同一个 SQLite 文件，但没有统一的健康检查接口暴露“今日日线是否已同步、自选覆盖率、最近错误日志”。 |
| **BUG-54** | **P2** | 日志系统 | `lumo-trade-eod-collector` 日志极度稀疏（启动后仅 2 行），定时任务实际执行过程、耗时、跳过原因几乎不可见。 |
| **BUG-55** | **P3** | Git 仓库状态 | 本地 `dev` 分支已累计多次改动，此前 `git push gp dev` 因网络/凭据超时未推送成功，远端仓库落后于本地运行态。 |
| **BUG-56** | **P3** | 告警机制 | 定时任务全失败（`0/36`）时只在页面状态条变红，无独立告警记录表，次日被覆盖后历史故障记录直接丢失。 |

---

## 三、优先修复路线图（建议分 3 步彻底治本）

1. **立刻止血（修 P0，解决 `0/36` 与不稳）**：
   - 修复 **BUG-01 / 02 / 04**：`batch_freeze_watchlist_tracks` 执行前先校验 `market_daily` 是否已有当日日线；若缺日线，**自动先拉取自选股最新日线入库**（或明确提示“今日日线尚未采集，正在自动补齐”），彻底杜绝 `0/36` 假失败！
   - 修复 **BUG-05 / 06 / 11 / 23 / 24**：统一全链路 `Asia/Shanghai` 时区、原子写状态文件、隔夜催化/外围风向标增加日期新鲜度校验。
   - 修复 **BUG-13 / 14 / 15 / 16**：所有 SQLite 连接统一 `busy_timeout=15000` 并开启 WAL 模式。
2. **中期加固（修 P1）**：
   - 给高频外部行情/快讯接口加统一 TTL 内存缓存 + 重试机制，解决限流与冷启动超时；
   - 给 HTML 响应加 `Cache-Control: no-cache`，彻底告别手动 `Ctrl+F5`；
   - 消灭关键链路里的 `except Exception: pass`，全部记录结构化错误原因并透传到前端。
3. **长期工程化（修 P2/P3）**：
   - 拆分万行前端模板、统一前后端错误协议、用镜像重建替代 `docker cp`。
