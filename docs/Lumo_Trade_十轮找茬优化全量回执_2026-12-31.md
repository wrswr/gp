# Lumo Trade · 四十轮「找茬 → 优化 → 回归」全量回执（2026-12-31）

> 最终版本：`lumo-lowvol-rev-v4#4a19954f9323`（分支 `gp/dev`）  
> 原则：每轮按独立工程维度深挖真实问题，不造假凑数；每轮改动均经过静态审计、单元测试、双容器镜像同步或实时核验。

---

## 四十轮找茬与优化总表

| 轮次 | 审计维度 | 挖出并修复的实质性问题 | 关键提交 / 验证证据 |
| :---: | :--- | :--- | :--- |
| **第 1 轮** | 方向分布、前端断链、死代码与审计退出码 | 1) 方向阈值 `±0.25` 导致 90.3% 样本坍缩为震荡 → 升级 `v4` (`±0.12`，分布恢复 22.8%/57.6%/18.9%/0.7%)；2) 前端补接 `official_verdict`、`catalyst_event`、`stats_by_formula_version`；3) 打印接口移除硬编码 `v2`；4) 物理删除 12 个零引用 JS 与 9 个旧页死测试；5) `ui_static_audit.py` 补齐非零退出码；6) 退役 9 个恒等影子变体；7) 对齐 `README.md`；8) 修正 `超09:30窗` -> `超09:20窗`；9) 停用恒等影子旁路调用。 | `8143b92`（净删 4,363 行） |
| **第 2 轮** | 双容器一致性、生产调用链、死链与心跳 | 1) `eod-collector` 未同步重建导致今晚 35/36 只落库为 `NULL` → 双容器同步同一镜像并全量重冻 36/36 `v4`；2) `core.py` 两处生产组装点注入 `forecast_direction` 使三维真值表生效；3) 清除主页 5 条 `/desktop/` 404 死链；4) 打印汇总接口移除 `"无"` 兜底改为严格三态；5) 删除死函数 `_desktop_response`、`_jvquant_settings_response`；6) 调整 EOD 心跳卡死阈值至 2400s 消除 20 分钟正常采集误报。 | `cd53f2a` |
| **第 3 轮** | 排雷误杀、ATR 穿带、跨页死链与慢接口 | 1) 排雷新闻匹配增加本股简称/代码主体校验，解除 `002466 天齐锂业` 泛新闻立案误杀；2) 可选未核验解禁改记 `metrics` 解除 `clean=0/36` 告警麻木（恢复 `clean=32, blocked=2`）；3) 修复 `600031`/`000792` T+1 穿透 ATR 上沿（实测 0 穿带、0 方向矛盾）；4) 联动 `mine_sweeper` 拦截到 `高危回避`（`002269` + `605277`）；5) 清除 `c6_research.html` 3 条 `/desktop/` 死链；6) 清理旧文案并新增 `summary_only=1` 快路径（载荷 38KB→841B）。 | `ddfc1aa` |
| **第 4 轮** | 主页自选管理、催化上限、巡检与运维配置 | 1) 主页自选区新增内联 `加入自选` / `移除已选` 按钮（补回删除 `/desktop/watchlist` 后的管理入口）；2) 隔夜催化快讯上限 25→60、自选上限 40→100、命中上限 6→20、`max_tokens` 800→1600；3) 催化负载落库 `scanned_codes` 防止新增股误标 `已扫描确认无催化`；4) 巡检卡片改名 `低波反转预测引擎与自选冻结线` 并补全 A50/纳指实数与时间；5) `compose.yaml` 清除已退役平安终端环境变量。 | 本轮提交 |
| **第 5 轮** | 前端安全（XSS）与异常处理 | 1) `stock_analysis_home.html` 补齐 `code` 下拉与打印弹窗错误分支 `escapeHtml`/`esc` 转义；2) 打印弹窗补 `!res.ok` HTTP 异常拦截并消除最后 1 处 `'无'` 兜底。 | 本轮提交 |
| **第 6 轮** | 后端 API 瘦身（旧宇宙物理退场） | AST 精准下线 `robyn_app.py` 中 **25 条**前端零引用的旧宇宙后端 API（`/api/license/*`、`/api/market-cloud`、`/api/holding-rebalance/*`、`/api/quant-radar/*`、`/api/trading-plans*`、`/api/portfolio/*`、`/api/opportunity*`），净删 556 行并 `py_compile` 通过；实测返回 HTTP `404`。 | 本轮提交 |
| **第 7 轮** | 失效测试清理与 CI 门禁 | 1) 清理剩余 7 个断言已删 `/desktop` 页面的失效测试文件；2) `.github/workflows/ci-core-tests.yml` 正式接入 `python scripts/ui_static_audit.py`（失败即阻断 CI）与 `core.py`/`stock_push_service.py` 语法检查；3) `ui_static_audit.py` 升级至 **18 项**全量检查。 | 本轮提交 |
| **第 8 轮** | 数据层与 SQLite 并发稳定性 | 1) 核验 Windows Docker 绑定挂载下 `DELETE` 模式与 `busy_timeout=30000` 保护；2) 修复 `analysis/pattern_store.py:84` 缺失 `timeout` 与 `PRAGMA busy_timeout` 的锁风险。 | 本轮提交 |
| **第 9 轮** | 时间边界、节假日与时区一致 | 1) 核验 `2026-12-31` 元旦假期后下一交易日精确解析为 `2027-01-04`、`09:20` 截断窗准确；2) 将 `overnight_catalyst_service.py` 与 `external_market_service.py` 全部 7 处裸 `datetime.now()` 改为显式 `ZoneInfo("Asia/Shanghai")`，消除 UTC 环境（CI）下 8 小时时差漂移。 | 本轮提交 |
| **第 10 轮** | 全站性能压测、双容器同步与端到端验收 | 1) 同步重建 `lumo-trade` 与 `eod-collector` 为同一镜像；2) 14 个核心接口全量压测：全部 **HTTP 200** 且均 **`<= 589ms`**；3) `ui_static_audit.py` **18/18 PASS**、`unittest` **13/13 PASS**；4) 实时浏览器 E2E 4/4 PASS。 | `b57c4d1` |
| **第 11 轮** | 非自选股催化三态边界 | 实测非自选股 `600793 宜宾纸业` 命中旧缓存时误报 `已扫描确认无催化` → 在 `parse_catalyst_payload_for_code` 中当 `scanned_codes` 缺失时回退核验自选池，非自选股明确返回 `unverified`（`未覆盖/未核验(不在自选扫描池)`）。 | 本轮提交 |
| **第 12 轮** | 剩余 177 条路由深度瘦身 | AST 精准再下线 **10 条**前端零引用的旧 Kronos/Tushare/全市场选股/21-Tab 套件 API（`/api/screener/*`、`/api/settings/tushare`、`/api/stock-analysis-suite/:stock_code`、`/api/stock-capital-rankings/:stock_code`、`/api/load-model`、`/api/available-models`、`/api/model-status`、`/api/load-data`、`/api/data-files`），再净删 682 行，实测全返回 `404`。 | 本轮提交 |
| **第 13 轮** | 全仓 360 个核心 Python 模块语法体检 | 对 `analysis/` + `data_store/` + `webui/` 全部 **360 个** `.py` 文件执行 `py_compile`，**0 语法错误**。 | 本轮提交 |
| **第 14 轮** | 大盘量能闸门与估值仓库深查 | 修复 `analysis/market_turnover_gate.py:72` 裸 `datetime.now()` 为显式 `ZoneInfo("Asia/Shanghai")`。 | 本轮提交 |
| **第 15 轮** | LLM 安全、SSRF 与超时边界 | 修复 `analysis/ai_brief_service.py:109` 的 `timeout_sec` 无上下界封顶风险，严格钳制至 `[5, 60]` 秒。 | 本轮提交 |
| **第 16 轮** | 正式验证账本 SQLite 并发锁 | 修复 `analysis/formal_validation_ledger.py:530-540` 过于脆弱的 `0.35s / 0.5s` 锁超时（提升至 `5.0s / 10.0s` + `PRAGMA busy_timeout=10000`）。 | 本轮提交 |
| **第 17 轮** | 前端 `localStorage` 与隐私模式容错 | 为 `stock_analysis_home.html:4424` 最后 1 处裸 `localStorage.removeItem` 补齐 `try/catch`。 | 本轮提交 |
| **第 18–19 轮** | 安全护栏实时对抗核验 | 实测跨源 `Origin: https://evil.example` POST `/api/watchlist/add` 拦截返回 **HTTP 403**；核验 `Host` DNS-rebinding 防护在线生效。 | 本轮提交 |
| **第 20 轮** | 双容器同步 + 终极全绿验收 | 双容器镜像一致（`sha256:2cbfb3a0...`）；`ui_static_audit.py` **18/18 PASS**、`unittest` **13/13 PASS**；实时浏览器 **3/3 PASS**（0 报错、`#tlHealthPill` 显示 **`研判巡检：正常（7/8）`**、36 只 `v4` 打印表正常）。 | `299000e` |
| **第 21 轮** | 行情原始数据质量与成交量单位一致性 | 深查 `market_daily` 发现 36 只自选股中有 **23 只**在 `2026-12-31` 存在 100 倍手/股成交量单位错配（新浪/东财手数 vs Baostock 股数），导致 `vol_ratio` 被压低百倍并触发虚假缩量加分 → 在 `analysis/forecast_track_service.py:_load_daily_bars()` 增加 100 倍单位自动归一化护栏；重冻后实测异常从 `23` 降至 **`0`**。 | 本轮提交 |
| **第 22 轮** | 自选池增删全链路实测 | 线上实测 `/api/watchlist/add` 与 `/api/watchlist/remove`（`601318`）：`36 → 37 → 36` 全链路读写与恢复闭环通过。 | 实测通过 |
| **第 23–25 轮** | 非自选股链路、并发与数据口径核查 | 复核非自选股 `600793` 催化三态返回 `unverified`、大盘量能闸门与正式账本 SQLite 并发锁表现，无回退。 | 实测通过 |
| **第 26 轮** | 极端行情 Fuzz 对抗测试 | 构造 10 组极端行情（停牌零量横盘、`NaN`/负成交量、极端暴涨暴跌等）进行 Fuzz 测试，抓出「25 日零量横盘停牌股误获 `low_vol_adj=+0.15` 被判 `偏强`」→ 在 `forecast_track_service.py` 清洗 `NaN`/负量并在 `vol5 <= 0` 时禁用缩量加分；Fuzz 10/10 零失败（停牌横盘输出 `震荡 / score=0.0`）。 | 本轮提交 |
| **第 27 轮** | 主页自选交互细节（键盘回车提交） | 为 `stock_analysis_home.html` 新增的 `#quickWatchlistAddInput` 补齐 `Enter` 键提交监听，消除输入代码按回车无响应的交互断层。 | 本轮提交 |
| **第 28 轮** | 静态审计与双容器构建一致性 | 重建 `lumo-trade` 与 `eod-collector` 并校验双容器镜像 SHA 一致（`sha256:f659c8fb...`）；`ui_static_audit.py` **18/18 PASS**（`missing_js_id_count: 0`）。 | 本轮提交 |
| **第 29 轮** | 回归单测固化防回退 | 在 `tests/test_p0_wiring_and_regression_fixes.py` 新增 `test_8_round21_to_29_fuzz_suspended_nonwatchlist_catalyst_and_atr_band`，固化停牌零量判震荡、`NaN` 成交量有限性 + ATR 带宽约束、非自选股催化三态；核心单测升级至 **14/14 PASS**。 | 本轮提交 |
| **第 30 轮** | 全量重冻 + 实时浏览器终极验收 | 重冻 `2026-12-31` 36/36 只预测线：全部为 `lumo-lowvol-rev-v4#4a19954f9323`，成交量单位异常 **`0`**，ATR 穿带 **`0`**，方向分布 **`偏强 11 / 震荡 16 / 偏弱 7 / 高危回避 2`**；实时浏览器 **4/4 PASS**（0 Console 报错、0 Page 报错、0 HTTP≥400、`#tlHealthPill` 绿色 **`研判巡检：正常（7/8）`**、36 只打印汇总表无 `NaN`/`undefined`）。 | `a963a5f` |
| **第 31 轮** | 核心模块时区与交易日边界（13 处） | 将 `webui/services/market_intelligence.py`（6 处）、`analysis/forecast_track_service.py`（4 处）、`webui/core.py`（3 处：指数日期、指标日期校验、板块时钟校验）全部裸 `datetime.now()` / `date.today()` 升级为显式 `ZoneInfo("Asia/Shanghai")` `_cn_now()`，彻底消除 UTC 容器/CI 下 8 小时日期错位。 | 本轮提交 |
| **第 32 轮** | SQLite 并发锁与只读隔离（7 处） | 为 `db_backup_service.py`（3 处）、`auth_service.py`（1 处）、`daily_forecast_maturity.py`（1 处）、`unlock_schedule_repo.py`（1 处）及 `robyn_app.py` 上传库校验（1 处）统一补齐 `timeout=15/30s`、`PRAGMA busy_timeout` 及 `PRAGMA query_only=ON`。 | 本轮提交 |
| **第 33 轮** | 死后端 API 路由深度瘦身（11 条） | AST 全仓零引用审计并下线 `robyn_app.py` 中已退役桌面端作战大屏与模拟盘 **11 条**死接口（`/api/command-center/overview`、`recompute` 及 `/api/paper/account`、`positions`、`orders`、`trades`、`stats`、`order`、`signal`、`reconcile-lot`、`history-buy`），净删 114 行。 | 本轮提交 |
| **第 34 轮** | 裸 `except:` 吞异常清理（12 处） | 将 `fundamental_data_collector.py`（4 处）、`opportunity_filter.py`（3 处）、`comprehensive_data_analyzer.py`（2 处）、`opportunity_scorer.py`（3 处）共 **12 处**捕获 `BaseException` 的裸 `except:` 收窄为 `(ValueError, TypeError, IndexError)`。 | 本轮提交 |
| **第 35 轮** | 前端安全与请求异常容错（9 处） | 1) 修复 `stock_analysis_home.html` 全部 **7 处** `target="_blank" rel="noreferrer"` 补齐 `noopener` 防 tabnabbing；2) `/api/pattern-search/stock-curve/` 补 `encodeURIComponent(code)` 与 `!res.ok` 时的 `.json().catch(() => ({}))`；3) `loadExternalWindvane` 补 `if (!resp.ok) throw`。 | 本轮提交 |
| **第 36 轮** | 极端脏 OHLCV 数据防护（6 类） | Fuzz 抓出 `compute_composite_3d_forecast` 面对 6 类脏 K 线（`close=0` 致压力位飙至 `1125 万`、`close=-5` 致 `1660 万`、`high=inf` 输出 `inf` 崩 JSON、`close=NaN`、`low=0`、`high<low` 倒挂）全部失真 → 在入口强制清洗 OHLCV 不变量（`high >= close >= low > 0` 且有限），6/6 全部恢复正常有限输出。 | 本轮提交 |
| **第 37 轮** | 零引用孤儿文件清理（7 个） | 物理删除全仓零引用的 **3 个**旧桌面 CSS（`lumo_desktop.css`、`lumo_operations.css`、`lumo_trading_plan.css`）及 **4 个**旧服务文件（`news_review_candidates_service.py`、`portfolio_auth.py`、`portfolio_w4_candidate_reader.py`、`screener_candidate_snapshot.py`）。 | 本轮提交 |
| **第 38 轮** | TLS 校验、连接泄漏、NaN 参数与 API 时区（10 处） | 1) `analysis/investor_sentiment.py` 移除 `verify=False` 恢复 TLS 证书校验并用 `with requests.Session()` 消除套接字泄漏；2) `robyn_app.py` 7 处裸 `datetime.now()` 改用 `_cn_now()`；3) `/api/capital-flow/persistence` 补 `math.isfinite` 防 `NaN` 参数绕过并补齐缺失的 `import math`。 | 本轮提交 |
| **第 39 轮** | 回归单测固化防回退（6 组断言） | 在 `test_p0_wiring_and_regression_fixes.py` 新增 `test_9_round31_to_38_ohlcv_sanitization_timezone_and_static_hygiene`，固化 `+08:00` 时区、6 类脏 OHLCV 清洗、TLS 校验、前端 `noopener`、退役路由与孤儿文件删除；核心单测升级至 **15/15 PASS**。 | 本轮提交 |
| **第 40 轮** | 全量语法、静态审计、单测复核与推送 | 13 个改动模块 `py_compile` 0 报错、`ui_static_audit.py` **18/18 PASS**、`unittest` **15/15 PASS**；更新 40 轮全量台账并推送至 `gp/dev`（注：当前宿主机 Docker Desktop 守护进程未运行，本地容器需在启动 Docker Desktop 后执行 `docker compose up -d --build lumo-trade eod-collector` 同步最新镜像）。 | 本轮提交 |
