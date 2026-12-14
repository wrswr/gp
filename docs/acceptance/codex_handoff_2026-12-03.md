# Codex 工作交接（2026-12-03）

## 交接状态

截至本文件写入，Codex 已停止修改、数据采集和网页检查。最后一个尚在等待的只读 HTTP 检查已发送中断信号；不代表容器或服务被停止。本文件之后不再运行命令或修改其他文件，由 Antigravity 接手。

## 1. 目标背景与精确进度

当前主目标是优先处理盘后研判结果表的四项异常：**研判分、5 日历史样本频率、覆盖与支持依据、风险/周期**。范围限沪深主板非 ST，行情分析统一前复权（QFQ），采集优先走代码适配器。数据必须可追溯、真实、口径明确；来源冲突不能拼接覆盖，缺失/未成熟要明确保留，不能用默认值、模拟值或放宽样本身份门槛来填页面。用户曾要求先修项目问题，再继续补数据；本次未启动新采集任务。

已完成的工作：

- 排查并修复一个 Windows 适配器启动阻断：无效的 `SSLKEYLOGFILE` 会在 `aiohttp` 导入时创建 SSL context 并报 `FileNotFoundError`，早于行情请求。此前只在请求阶段清理不够早；本轮新增共享工具并在 `aiohttp` 导入前检查，行情适配器发请求前也再次检查。
- 修复研判结果和每日候选槽的股票名称回退：使用本批已核实的名称，避免结果行只有代码时页面出现“名称待获取”。该改动在源码中，尚未部署到在线服务。
- 之前已通过适配器为 002617、600418 获取两年区间的真实腾讯前复权日线观察批次；没有覆盖 canonical 日线表。详细数据见下节。
- 已用本地代码分别做过三只股票的部分研判计算；完整综合分缺少真实资讯/情绪、周期等输入时仍为空，保留真实缺项。

目前没有达到“页面完整、四项全部验收通过”。可确认的 600460 存档和新一轮局部计算不是同一轮、同一时点，不可拼成一份完整页面结论。正式预测曾因 `candidate_model_not_supplied` 未产出，不能称为预测已跑通。

## 2. 工作区、代码、数据库与 Docker 状态

### 代码

本轮直接新增/修改：

- `utils/ssl_environment.py`：检查可选 TLS key-log 路径；仅在目标不可用时移除进程中的 `SSLKEYLOGFILE`。
- `analysis/async_data_collector.py`：在导入 `aiohttp` 前建立项目根路径并清理不可用的 TLS key-log 配置。
- `data_store/ohlcv_fetch.py`：改为共用上述工具，并在 provider HTTPS 请求前调用。

此前已经存在、且仍在工作区的相关改动：

- `webui/core.py`：结果名称回退及每日候选槽复用已核验股票名；它还有大量其他未提交改动，不能整体还原。
- `data_store/daily_market_data_service.py`、`data_store/ohlcv_fetch.py`、`data_store/ohlcv_repo.py` 等：包含来源合同、冲突排除、前复权选取等更早的工作区改动。
- 仓库 `git status --short` 有大量已修改、删除和未跟踪文件，涉及分析、数据服务、页面、测试、文档、Docker 配置等。它们不是本轮全部产生的；请先逐项检查，禁止 `git reset`、宽泛清理、全量暂存或覆盖用户改动。

本轮 `py_compile` 覆盖 `analysis/async_data_collector.py`、`data_store/ohlcv_fetch.py`、`utils/ssl_environment.py`、`webui/core.py`、`data_store/daily_market_data_service.py`、`webui/services/quick_review_score_fallback.py`，成功；相关文件 `git diff --check` 成功。Git 仅提示 LF/CRLF 转换警告。

### 数据库

- 主运行库：`E:\lumo-trade\runtime\data\lumo_data.sqlite`，本轮以 SQLite `mode=ro` 打开，只读检查。文件当时为 5,766,307,840 字节。没有本轮写入或删除。
- 002617 和 600418 各有一批真实腾讯日线观察：批次分别为 `63a4d931-52f8-4c01-882f-a2b51da23be7`、`1575685d-9d37-44d4-ba75-26e93c01b310`，各 486 根，区间 2024-12-02 至 2026-12-02，`source=tencent`、`persist_status=raw_only`。合同为 `tencent_ifzq_qfqday_range`，已知前复权合同锚点为 2026-12-02，含来源/合同信息；观察批次未覆盖规范行情表。之前本地读取器已选中这些完整的已知合同序列，缺口 0。请继续保留独立来源观测，不能据此宣称等同平安证券口径。
- 另有一处路径误设：先前两批真实 Tencent 观察数据写入独立开发库 `E:\lumo-trade\data\lumo_data.sqlite`，并新增了 5 条官方日历/审计记录。其后删除尝试被 immutable trigger 拒绝并回滚，未绕过触发器。记录显示两批数据有来源和合同，可追溯；该开发库与主运行库分离。后续如需清理，必须先直接核对该库、行数、引用及批次，不要尝试绕过 immutable trigger。此前记录的批次 ID 前缀为 `875a7078-…`、`68591818-…`。

### 页面与 Docker

- 本轮未运行 `docker compose`，没有构建或重启容器；先前记录也表明工作区代码尚未部署，在线容器仍是旧版本。
- 本轮只读 HTTP 结果：`/api/scoring-health` 返回 200（161 字节）；主页 `/` 连续等待 25 秒仍 0 字节；`/api/prediction-history` 等待 12 秒仍 0 字节。随后有一个 `/api/stock-dashboard` 请求仍在等待时被中断。页面在线端到端状态因此未验收，主页/历史 API 的阻塞需接手定位。HTTP 端口仍有响应，不足以证明 Docker 容器健康。
- 最近一次盘符检查：C 盘约 **0.06 GB** 空闲，E 盘约 **30.70 GB** 空闲。C 盘空间不足，当前不要贸然构建或重启；Docker Desktop 后端先前显示在运行，但 `docker ps` 曾卡住，当前容器和调度器状态未经本轮重新确认。

## 3. 已验证结果、缺口与风险

### 验证通过

- 故意设置到不存在位置的 `SSLKEYLOGFILE` 后，在全新进程中导入 `analysis.async_data_collector` 成功；环境变量在导入前被清理，`aiohttp_import_ok=True`。
- 隔离回归：`tests/test_decision_score_completion_contract.py`、`tests/test_review_evidence.py`、`tests/test_daily_candidate_slot_service.py`、`tests/test_legacy_partial_score_display.py`、`tests/test_review_no_invented_evidence.py` 共 **30 passed、5 subtests passed**。首次运行在代码修复前因 `aiohttp` 导入阶段的坏 key-log 路径收集失败；修复后用同一无效路径复跑通过。
- 页面脚本回归：`node tests/review_home_regression.cjs` 和 `node tests/quick_review_processing_error.cjs` 均通过。
- 主运行库只读核验看到上述两个 486 行 Tencent QFQ 观察批次。未在本轮验证平安客户端导出，也未新触发适配器在线拉取。

### 研判四项当前事实（不要混淆不同轮次）

- **研判分**：600460 最新保存快照（2026-12-01 10:47）完整分为空、部分参考分 56.1；信息/技术/周期覆盖 0%/100%/0%，加权覆盖 20%。另一轮本地行情 fallback 计算得到部分参考分 31.5；002617 为 19.9、600418 为 27.0。它们不是同一轮页面数据，资讯缺失时不构成完整评分。
- **5 日样本频率**：600460 有 4 个成熟候选，但当前评分身份匹配 0 条。唯一 manifest 差别包含新增的 `announcement_direction_policy=exclude_until_original_direction_verified_v1`，旧样本不能因此强行算作同身份；4 条也低于已定义的该股至少 20 条/评分档至少 30 条展示门槛。应如实显示不可用/样本不足。
- **覆盖与支持依据**：保存快照支持依据为 0/5。曾检查的 50 条 Eastmoney 公告均未通过事实、时效、官方来源或方向验证，因此不能计入依据。资讯为空不是 5 条的程序性展示缺陷；需要可信、与该股相关且时间合格的证据源。
- **风险/周期**：保存快照风险为 60（中），局部 fallback 为 42（中）；周期输入在 fallback 里是空，所以周期未知。两组来自不同轮次，需用单个同一研判批次一起复验。不得把空 market pulse 填成“0 风险”或确定周期。
- 历史页面曾显示 600460 名称为代码、日线槽名称待获取；源码已回退到已验证 `stock_names`，但在线页未重建，尚未验证修复效果。

## 4. 阻塞、隐患与建议接手顺序

1. **先核实运行状态，不要立刻重启。** 查看 `docker compose ps`、服务日志和 `GET /api/jobs`；核对盘后采集开关文件 `runtime/config/eod_collector_control.json` 与 `eod-collector` 状态。用户此前要求重启页面服务前先暂停定时器，务必保持该顺序。Docker 命令若卡住，先取证，不要并发重复启动。
2. **先查主页阻塞原因。** `/` 路由源码只是渲染 `stock_analysis_home.html`，而 HTTP 实测 25 秒无响应；预测历史 API 也无响应。检查 Robyn worker、线程/连接、日志及模板渲染，并用只读健康/静态资源路由区分服务拥塞和首页渲染问题。不要把 `/api/scoring-health` 单点 200 当成主页恢复。
3. **确认本轮三项代码改动，再定向回归。** 用当前 `.venv-intraday` 和 E 盘临时目录运行 `py_compile`、5 个 pytest 文件以及两条 Node 回归；特别保留无效 `SSLKEYLOGFILE` 导入测试。测试库必须指向临时库，不可省略环境变量误写默认 dev/运行库。
4. **页面端到端按单股验证。** 先 600460，再 002617、600418；每股限定沪深主板非 ST，固定同一交易日/同一任务批次，逐项记录来源、复权锚点、分数及分项、样本成熟/身份、覆盖和依据来源、风险及周期。真实缺口显示具体原因；不为了演示而合并来源或放宽身份门槛。
5. **空间允许后再部署。** C 盘恢复到有足够余量、Docker 后端/调度器状态已核对且工作区改动审阅完成后，才重建服务；部署后检查容器健康、主页、预测历史和单股结果。不要全量暂存或提交整棵脏工作区。
6. **再决定补数。** 先列清单区分代码错误、来源缺失、成熟样本不足和行情缺口。使用有合同的适配器增量获取；前复权锚点、权限、来源和逐日冲突都通过核验后才可入库。无法核验的数据留在原始观察层并明确标记，不覆盖 canonical。

## 5. 复验命令

从 PowerShell 在项目根目录执行；所有测试数据库和临时文件放在 E 盘临时目录：

```powershell
Set-Location -LiteralPath 'E:\lumo-trade'
$env:KRONOS_SQLITE_PATH = 'E:\lumo-trade\runtime\tmp\pytest-review-isolated.sqlite'
$env:KRONOS_USER_DIR = 'E:\lumo-trade\runtime\tmp'
$env:TEMP = 'E:\lumo-trade\runtime\tmp'
$env:TMP = 'E:\lumo-trade\runtime\tmp'
$env:SQLITE_TMPDIR = 'E:\lumo-trade\runtime\tmp'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:SSLKEYLOGFILE = 'C:\Users\Admin123\AppData\Local\WiresharkTLS\sslkeylogfile.log'
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
& '.\.venv-intraday\Scripts\python.exe' -m pytest -q -p no:cacheprovider `
  tests/test_decision_score_completion_contract.py `
  tests/test_review_evidence.py `
  tests/test_daily_candidate_slot_service.py `
  tests/test_legacy_partial_score_display.py `
  tests/test_review_no_invented_evidence.py
node tests/review_home_regression.cjs
node tests/quick_review_processing_error.cjs
```

部署前可按交接记录的建议先核对 `docker compose ps` 和 `docker compose logs --tail 100 lumo-trade`；不要在采集任务运行时重启。用户要求的自动采集、页面线上验收和新数据补齐都尚未完成。
