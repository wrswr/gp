# Lumo Trade 盘后研判项目交接手册

更新于 2026-12-18，核对基线为 `dev` 分支的 `2b7f593`。本文覆盖研判、选股、归档和复盘。项目其他功能见 [README](../README.md)。文中的运行记录来自交接机，克隆源码不会带上这些数据。

## 1. 接手第一天

1. 先确认分支、运行时挂载和最后一个交易日。按第 2 节检查环境，按第 5 节读状态，先别点批量生成或调整定时器。
2. 以士兰微 `600460` 为例，从已有预测历史找到一条记录，记下账户范围、任务 ID、预测 ID、信号日、目标日和冻结时点。沿第 3 节找到对应输入、排名和页面。再用 `600576` 检查风险提示是否保留。
3. 优先处理第 6 节的身份核验和外部 AI 边界。每次只改一条链路，按第 7 节验收。先证明数据可信、结论能复现，再讨论提高命中率。

**读结果时先区分四件事。** 个股有预测、股票池有排名、正式推荐通过、到期样本可评估，各有独立凭证。一条成功不能代表其余三条成功。51 股是历史验收名单，用户批量操作默认取当前账户的自选。采集名单可以更大，不能用它代替用户自选或全市场。

## 2. 环境与启动

交接机根目录为 `E:\lumo-trade`。其他机器切换到自己的仓库根目录即可。以下为 PowerShell。需要 Git、Docker Desktop 的 Linux 引擎和 Compose v2。宿主运行测试另需 Python 3.11 和 Node.js。入口见 [Dockerfile](../Dockerfile)、[Compose](../compose.yaml)、[环境变量示例](../.env.example)。

```powershell
Set-Location E:\lumo-trade
git status -sb
git log -1 --oneline
docker version
if (!(Test-Path .env)) { Copy-Item .env.example .env }
# 仅新环境在本机配置 .env，填入独立的 LUMO_RESEARCH_TOKEN，再继续
docker compose config --quiet
docker compose ps
```

- 不复制生产凭据。研究令牌、远端写入令牌和 C6 用户会话用途不同。普通用户通过页面登录，不应索取部署令牌。保留默认回环地址，不为调试启用穿透、盘中监控或开放跨域。
- 确认当前目录的 `runtime` 指向预期数据。两服务共享 `./runtime → /data/user`，容器内主库为 `/data/user/data/lumo_data.sqlite`。空库能打开页面也不能据此验收研判。新开发机用隔离运行目录，避免两个采集器写同一个库。
- 以下命令会构建和启动服务。已有实例先确认没有运行中的任务。网页服务也可能调度账户归档，生产排查先用只读检查。

```powershell
docker compose build lumo-trade
docker compose up -d --no-deps --no-build lumo-trade
docker compose ps
(Invoke-WebRequest http://127.0.0.1:7070/ -TimeoutSec 10).StatusCode
# 仅在计划启用真实盘后采集的实例上启动第二个服务
docker compose up -d --no-deps --no-build eod-collector
docker compose logs --tail 60 eod-collector
docker inspect --format '{{.Image}}' lumo-trade lumo-trade-eod-collector
```

两个服务共用 `lumo-trade:local`。更新后核对镜像 ID 相同，首页健康与真实盘后验收分别记录。若出现 `dockerDesktopLinuxEngine` 管道不存在，先检查 Docker Desktop 引擎及当前 context。不要因此重建数据库。

| 设置 | 用途与交接注意 |
|---|---|
| `KRONOS_SQLITE_PATH` | 主库路径。宿主工具显式传库路径，避免默认路径创建空库 |
| `EOD_TIMEZONE`、`EOD_RUN_AT` | Compose 默认上海时间 16:30。以交易日历、运行控制文件和实际 worker 状态为准 |
| `EOD_ROSTER_PATH`、`EOD_INCLUDE_WATCHLIST` | 配置名单与采集时是否纳入自选。账户自动归档另有开关，须本人选择 |
| `EOD_COLLECTION_SOURCES` | 默认候选有东财、新浪、TuShare 批量、平安终端。不同数据集还受权限、配额和适配器约束 |
| `EOD_MAX_ATTEMPTS_PER_DAY`、`EOD_RETRY_DELAY_SECONDS` | 默认每天 2 次、间隔 900 秒。特定 BaoStock 锚点迟到时最后一次可延至 20:30，见调度器 `_retry_time` |
| `LUMO_KG_CANDIDATE_MODEL_SNAPSHOT_ID` | 指向明确冻结的候选版本。空值不自动挑最新模型，不能用试验模型顶替正式输出 |

## 3. 从页面追到代码

| 需求 | 先看哪里 | 要核对什么 |
|---|---|---|
| 页面、图表、状态文案 | [首页模板](../webui/templates/stock_analysis_home.html)、[C6 前端](../webui/static/lumo_c6_daily_forecast.js) | 搜 `generateWatchSamples`、`watchSampleStatus`、`togglePredictionHistory`。先比对接口响应再改渲染 |
| 请求与任务 | [Robyn 路由](../webui/robyn_app.py)、[业务编排](../webui/core.py) | 单股 `POST /api/quick-review/start`，批量分析 `POST /api/batch-analysis/start`，任务进度 `GET /api/jobs/:job_id`。成功提交仅表示接单 |
| 自选样本 | [盘后账户任务](../webui/services/eod_portfolio_review.py) | `GET /api/watchlist/samples` 读状态，POST 会触发处理。查 `dispatch_enabled_accounts`、`receipts`，逐户核对成功、已归档跳过、失败原因 |
| 单股与批量评分 | [批处理](../analysis/batch_processor.py)、[评分器](../analysis/opportunity_scorer.py)、[研判批次](../webui/services/daily_review_batch_service.py) | 检查可执行代码集合、`scheduled_local_snapshot_only`、因子证据及风险。旧分不得暗中排序截断复核名单，不恢复 70/20/10 |
| 同池 M1 排名及持仓 | [前瞻账本](../analysis/forward_ledger.py) | `record_forward_snapshot` 写入，`read_verified_m1_cohort` 读同批排名，`evaluate_holding_rebalance` 查风险。动量、低波、量比的池内分位不能当上涨概率 |
| 三日预测与复盘 | [预测适配](../research/c6_p3_forecast_adapter.py)、[路由](../webui/robyn_app.py) | 查 `/api/daily-forecast/preview`、`/run`、`/target-history`、`/evaluation`。B0 为零漂移基线，B1 漂移对照要看实际路由与快照。Kronos 只作本地研究 |
| 历史列表 | [历史接口](../webui/robyn_app.py) | 先取 `GET /api/prediction-history?summary=1&limit=50`，再按 ID 加载详情。不要首屏下载全部历史。对照原预测点和盘后真实 OHLC，不能重算覆盖原预测 |
| KG 试验 | [候选逻辑](../research/knowledge_graph/forecast.py)、[账本](../research/knowledge_graph/store.py) | 追踪冻结特征、预测快照、到期标签和候选版本。未配置 T4 要和正式预测失败分开；试验结果不自动晋升 |
| 全市场筛股 | [全市适配](../data_store/eod_market_data_adapter.py)、[独立名单](../data_store/market_scan_master.py)、[快照读取](../data_store/local_market_scan.py) | 同日核对独立名单、有效行情、停牌证明与集合差异。全市场行数、筛股完成、通过推荐数量分别报告 |

### 设计上必须守住的边界

- 只做盘后沪深主板非 ST 研判。用 [官方日历](../data_store/official_calendar.py) 确定交易日和下一交易日，不能用自然日加一。按目标日核身份，停牌、缺行情、身份未知分开记录。不得拿今天的股票简称回填过去。
- PIT 指在当时可见。保存来源、发布日期、首次接收时间、冻结截止、复权基准和摘要。后到数据只允许在合规窗口新建独立批次。跨日回看只能标为回放，不能补签前瞻记录。
- raw 原价用于交易事实、成交核对和复权锚点。研判价格序列要求已核验的前复权 QFQ，基准已知、同日锚点一致。量额统一为股、元。禁止把原价尾根直接当作已核验 QFQ，禁止把供应商间未解释的差异抹平。
- 单股缺真实同池排名时仅观察，关键依据不足应阻断正式准入，已核实的排雷预警仍显示。未知不能置零或默认中性。五日频率应按同评分身份、冻结来源与到期标签筛选，单股滚动涨跌、事后回放和前瞻样本分账。
- 正式方向、分数、风险、事件判断、排名与建议由本地逻辑生成。可选文字整理只允许选择已验证事实 ID 和模板，由本地校验渲染。外部模型、旧缓存或报告均不得提供判断。当前代码偏差见第 6 节。

## 4. 数据流和落盘位置

先读 [盘后调度器](../scripts/eod_collector_scheduler.py)。从交易日、名单和身份取证开始，采集 raw 行情和辅助数据，通过 [来源权限](../data_store/source_rights_gate.py) 与 [QFQ 兜底](../data_store/review_qfq_fallback.py) 核验，再冻结批次并分别处理排名、预测与到期回填。检查 `_collect_full_market_daily`、`_late_qfq_local_receipt`、`_run_late_qfq_refreeze`。全市场快照和自选研判各有成功条件。

以下路径相对仓库根目录。源码、运行时数据及模型分开管理，不能仅迁移 SQLite 就认定历史预测可完整恢复。

| 路径或表 | 职责 |
|---|---|
| `runtime/config/eod_collector_control.json`、`eod_collector_status.json` | 调度控制与运行状态。状态可能是上次停机时留下的，结合容器与日志判断 |
| `runtime/research/eod_roster/expected.json` | 配置名单，实际批次以冻结名单为准 |
| `runtime/research/eod_snapshots/`、`runtime/research/eod_request_log.jsonl` | EOD 批次、请求记录。先查清单、截止时间、身份与摘要，不手改历史 |
| `runtime/data/lumo_data.sqlite` | 主库。先查 `sqlite_master` 确认当前版本表结构 |
| `market_daily`、`ohlcv_observation_bar`、`ohlcv` | 市场日行情、按批次保存的观测明细、合并行情。核对实际读取来源、复权合同和时间，三者不能互相替代 |
| `market_scan_freezes` | 行情与独立名单的配对快照，首次发布时建表。没有表或无当日记录均不能认定全市场已发布 |
| `forward_prediction_ledger` | 同池前瞻记录和成熟结果。核对信号日、池身份、截止时点和成员完整性 |
| `runtime/results/daily-forecast-v1/` | 个股预测归档。按账户和预测 ID 找原始记录，与前瞻排名分开核验 |
| KG 资产目录下的 `research.sqlite3` | 独立研究账本，实际根目录由 `KnowledgeGraphStore` 的调用者传入 |
| `runtime/data/market_turnover_gate.json`、`external_windvane_history` | Docker 下的市场成交额配置与外围指标历史。页面查询可能触发在线请求或写入，纯审计不要随意调用 |

## 5. 只读排查手册

先看任务实际处理哪一天。以下命令只输出必要字段，避免把账户或令牌发到群里。旧版本可能缺字段，空字段要继续追查。

```powershell
$s = Get-Content runtime/config/eod_collector_status.json -Raw -Encoding UTF8 | ConvertFrom-Json
$s | Select-Object state,last_attempt_trade_date,next_run_at,last_error
$r = $s.last_result_detail
$r | Select-Object trade_date,eod_status
$r.manifest | Select-Object batch_cutoff_at
$r.forward_ledger | Select-Object reason,inserted
$r.market_wide_daily | Select-Object status,received_rows,market_scan_freeze
$r.qfq_coverage.reasons_by_code.psobject.Properties |
  Group-Object { $_.Value -join ',' } | Select-Object Count,Name
```

检查指定名单的前复权覆盖。宿主机示例使用已有虚拟环境，新环境将 `$py` 替换为安装依赖后的解释器。示例固定使用 12 月 16 日的历史截止时间。排查新批次时从状态文件取原始时间戳，保留时区，并核对配置名单与冻结名单是否一致。

```powershell
$py = '.\.venv-intraday\Scripts\python.exe'
$env:PYTHONUTF8 = '1'
& $py -B -c "import sqlite3; c=sqlite3.connect('file:runtime/data/lumo_data.sqlite?mode=ro',uri=True); print([r[0] for r in c.execute('SELECT name FROM sqlite_master WHERE type=? ORDER BY name', ('table',))]); c.close()"
# 以下为历史预检示例。复核其他批次时换成其真实信号日和带时区的冻结时点
& $py -B -m scripts.preflight_forward_ledger_cohort --db runtime/data/lumo_data.sqlite --roster runtime/research/eod_roster/expected.json --target-day 2026-12-16 --cutoff '2026-12-16T08:38:19.369727Z'
```

[预检脚本](../scripts/preflight_forward_ledger_cohort.py) 只检查交易日和指定名单的 QFQ 覆盖，不证明身份、排名或账户写入成功。若换成当晚更晚的时间，结果只能说明数据后来到齐。

| 现象 | 排查顺序 |
|---|---|
| 研判卡住或评分异常 | 先读 job 状态、阶段和耗时，再查 SQLite 锁、磁盘及同步 I/O。不要反复点击创建并发任务 |
| `identity_evidence_not_verified` | 从 [身份适配器](../data_store/security_identity_adapter.py) 和 [冻结身份](../data_store/frozen_review_identity.py) 查目标日、代码/交易所、名单来源与接收时间。先区分请求失败、证据缺失与消费端拒绝 |
| `eod_snapshot_not_ready` | 查看上游身份、行情、QFQ 和批次清单，再查重试与迟到数据。不要直接手工插入排名 |
| `cohort_unverified` 或无排名 | 对比该日冻结名单与实际特征集合、池摘要、输入批次、时间。旧短线分位不能替代 M1 |
| 无五日样本 | 分开统计历史总数、同身份匹配、已成熟、有效标签。未到期、停牌、日历缺口要给不同原因 |
| 全市筛股无结果 | 分开检查任务失败、快照未发布、覆盖不全和完整扫描后零通过。不要凭按钮恢复可点认定成功 |

## 6. 接手时的真实状态与优先事项

以下为 2026-12-18 查看本地文件和源码所得。交接时 Docker Linux 引擎连接失败，无法确认线上运行版本和本轮页面表现。状态文件显示下次计划 12 月 18 日 16:30，不代表进程存活。

| 优先级 | 现状与风险 | 收口标准 |
|---|---|---|
| P0 | 12 月 17 日记录为 `blocked_data`，52 个代码均报 `identity_evidence_not_verified`，排名账本 `eod_snapshot_not_ready`、新增 0。该结果中 `market_wide_daily` 为空，不能据此判定全市无行情 | 追到身份请求和消费端拒绝的具体原因。下一次真实盘后分别交付身份覆盖、同批排名、独立名单与行情差异、按账户归档回执。保留旧失败记录 |
| P0 | [AI 简报服务](../analysis/ai_brief_service.py) 的 `classify_stock_news_events` 会要求外部模型区分利好、利空。路由 `POST /api/ai-brief/news-events` 已存在。超出纯文字整理范围；仅凭入口无法断言主评分已采用返回值 | 核查页面、后台、缓存及历史报告。隔离外部判断，保留配置、通用客户端和合规整理。验证 600460、600576 和整池的外部判断请求数为 0，整理开关不改变结论 |
| P0 | `OpportunityScorer._fetch_historical_data` 可从 `market_daily` 补尾根并标 `qfq_tail_backfilled_from_market_daily`。22% 跳空检查不能证明复权一致 | 检查除权日、不同基准与缺锚点。未经对账的数据不得进入正式评分或排名。分别核查评分器和账本读取逻辑 |
| P1 | [成交额控制](../analysis/market_turnover_gate.py) 默认 1.5 万亿元，可配置。取数失败分支可返回 `allow_buy_recommendation=True`。页面提示不能证明所有服务端路径已拦截 | 分别验证关闭、未知、低于、等于、高于阈值。核实沪深京范围、金额单位、数据时点和后端准入，不能把未知写成达标 |
| P1 | [外围风向标](../analysis/external_market_service.py) 与盘口、历史时点可能不同。跨市场存在交易时区差异 | 区分显示与入模，核对首次可见时间、日历和同日覆盖写入。不得用事后海外收盘结果解释早先预测 |

**交接对照。** 12 月 16 日按配置 51 股和原截止时点预检为 0/51，当晚 23:59:59 再查为 51/51。两个时间窗口不能混算。12 月 17 日的 52 个身份阻断属于另一批次，不从股票数量推定自选变化。

## 7. 修改和验收

首次建立开发环境可从 [项目依赖](../requirements.txt) 和 [容器依赖](../requirements.docker.txt) 核对版本。优先使用已有环境。新机器示例为 `py -3.11 -m venv .venv`，随后执行 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt pytest` 并将上节 `$py` 改为该解释器。未在全新机器复装验证。

```powershell
& $py -m pytest -q --tb=short tests/test_market_scan_freezes.py tests/test_local_market_scan_boundary.py tests/test_eod_scheduler_persistence.py tests/test_eod_account_worker_integration.py
& $py -m pytest -q --tb=short tests/test_forward_ledger.py tests/test_chart_rank_evidence.py tests/test_daily_forecast_maturity.py tests/test_calendar_consumers_year_end.py tests/test_official_calendar.py
node tests/review_home_regression.cjs
node tests/conditional_scenarios_ui_regression.cjs
node tests/watchlist_auto_archive_ui.cjs
git diff --check
```

按改动选组执行并检查每条退出码。上述命令为建议回归集，本次编写文档没有重跑。测试使用隔离数据，不得指向生产写库。页面实测至少覆盖以下场景。

- 未登录显示正常登录入口，客户无需输入服务令牌。两账号的自选、任务、归档和历史互相隔离。
- 盘后用已授权账户核对批量名单和数量，重试验证同日幂等。每只股票能追到归档 ID 或明确的跳过、失败原因。
- 查看预测历史，核对日期、预测价、已有实际 K 线与未到期状态。未来价格不得补零。历史预测不因真实行情到达而改写。
- 回测和正式预测分账。按交易日滚动切分，剔除跨训练与验证边界的重叠标签。报告写明池、版本、样本量、覆盖、基线、成本与未命中样本。不能把排名、命中率、净收益混作同一指标。

交付时记录提交号、镜像 ID、交易日、时区与截止、批次、名单来源、各阶段分母及失败原因、测试退出码、页面证据、未验证项。文档放 `docs/acceptance/`，不要提交账户信息、令牌、数据库或导出包。

## 8. 延伸阅读

- [账户自选自动归档](acceptance/P0_account_watchlist_auto_archive_20261217.md) · [旧批次证据审计](acceptance/P0_frozen_job_10249_evidence_audit_20261217.md) · [跨年日历](acceptance/P0_calendar_consumers_year_end_20261217.md)
- [前复权兜底记录](acceptance/Lumo_Trade_前复权兜底与定时采集去限流优化验收报告_2026-12-17.md) · [AI 简报恢复记录](acceptance/Lumo_Trade_预测历史与DeepSeek恢复验收报告_2026-12-17.md)
- [成交额控制](acceptance/Lumo_Trade_全市场成交额1.5万亿硬闸门验收报告_2026-12-18.md) · [外围风向标](acceptance/Lumo_Trade_外围风向标与按日入库验收报告_2026-12-18.md)

历史报告只证明对应版本和场景。若与现行约束冲突，以当前源码、实际批次和复核结果分别记录，不能沿用旧的通过结论。
