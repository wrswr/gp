# Lumo Trade 可靠性整改阶段验收报告

**验收日期：** 2026-12-27（Asia/Shanghai）  
**代码基线：** `dev` / `d32b4791e4998fc7c99bb3e6b9cc22090d069332`  
**交付状态：** 单元与集成回归阶段通过；真实数据和 Ego UI 验收待执行。本轮修改尚未提交为新 commit。

## 验收范围与判定

本报告只确认本轮实际执行的测试。隔离 SQLite 和合成 provider 响应用于验证代码合同，不证明真实行情可用，也不算页面验收。

本轮没有改动生产研判分数、权重、方向阈值、排雷规则、证据条数门槛或推荐准入公式。日历运营状态、数据来源完整性展示、鉴权、诊断留痕和页面用词属于工程修复。

## 已通过的代码测试

| 范围 | 实际执行 | 结果 | 证据边界 |
|---|---|---|---|
| 诊断账本、成交额来源合同、AKShare 名称分派 | `tests/test_diagnostic_review_ledger.py tests/test_market_turnover_gate.py tests/test_market_intelligence.py` | 59 passed | SQLite 临时库与测试响应；不代表真实 provider 已成功取数 |
| 日历和 HTTP 基础安全 | `tests/test_http_security.py tests/test_official_calendar.py tests/test_calendar_consumers_year_end.py` | 99 passed | 覆盖 2026/2027 年界、暂定/确认日历及 guard 单测 |
| 预测服务/API/预览/成熟度/repository | 5 个 `test_daily_forecast_*` 文件（不含下方阻塞文件） | 98 passed，11 subtests passed | 测试环境与既有 fixture；不是实际自选股页面运行 |
| C6、限流、Robyn 路由集成 | `tests/test_http_security.py tests/test_c6_request_auth.py tests/test_login_attempt_limiter.py tests/test_robyn_app.py` | 128 passed | 本地 TestClient/测试会话；不代表手机反代实测 |
| Python 静态解析 | 11 个改动相关 Python 文件用 `ast.parse` | 11/11 OK | 语法检查，不替代运行验证 |
| JavaScript 静态解析 | 3 个外置 JS；首页模板中 2 个无 `src` 内联脚本 | 5/5 OK | Node `--check`，不代表浏览器交互通过 |
| diff 检查 | `git diff --check` | 无空白错误 | Git 只提示部分文件 LF/CRLF 转换提示 |

上述 pytest 分组有共享测试（例如 HTTP security），结果按分组列示，不合并成一个去重总数。

## 本轮完成的工程修复

1. **日历状态可区分。** 2027 年已公告的部分休市安排保留来源和公告覆盖类型；其余普通工作日标为 provisional。预测运营路径可继续使用暂定工作日，但响应不能称其为官方确认；watchdog 增加日历覆盖健康检查。
2. **成交额数据不再只凭传输成功冒充全市场。** Sina/Tencent 需按市场组件、日期、字段、单位与时效判定；缺日期/单位证明、市场组件不全或本地 roster 无覆盖证明时保持 `unverified/partial/unknown`。正式 shadow 数据不完整时为 unknown。生产现有兼容判断保留并在 UI/健康项说明完整性不足，未改生产推荐行为。
3. **远程写请求鉴权。** 增加 C6 cookie/session、Origin 检查、登录失败限流与代理模式说明；首页脚本不再发送伪造的 Bearer marker。路由/会话覆盖已通过上述测试组，手机代理端到端仍待 Ego 验证。
4. **诊断账本。** 只记录真实任务的 run 元数据及其候选状态，不保存价格/收益/结算结果，不参与评分或推荐。账本调用显式从当前后台任务的账户作用域读取 `data_store.connection.db_path()`；默认路径也委托同一解析器，避免落到 `LUMO_DB_PATH` 或另一个账户库。严格接受 `YYYYMMDD` 和 `YYYY-MM-DD`，日期未知、候选集合覆盖不完整、代码哈希范围未知时标为 incomplete。运行和候选行有不可变触发器；代码哈希范围明确标为所列直接依赖文件，不宣称是整个传递依赖图。
5. **AKShare 接口兼容。** `.venv-webui` 实际安装版本为 AKShare 1.19.1；本机导出 `stock_info_global_ths/sina/em`，没有 `stock_news_global_ths/sina/em`。分派优先选择实际存在的 `stock_info_global_*`，再兼容较新名称。这里核实的是本地导出名，没有请求远程新闻数据。
6. **页面说明和触发计数。** 页头将“彻底数据驱动”改为“数据状态可追溯”。触发总数从目录中对应的当日手动或定时事件分类计算，确保数字和绿色分类行一致；摘要和各项详情说明来源，并明确触发不等同任务成功。刷新页面本身不写入触发记录的设计已做静态检查，但尚未通过浏览器实测。
7. **凭证文件。** `config/tushare_config.json` 在工作目录保留且被精确 `.gitignore` 规则忽略，Git index 删除已暂存。此前只检查了令牌字段是否为空，没有发现真实凭证；本报告不包含任何凭证值。

## 阻塞与未测试

### 实际数据与 Ego UI

- 本轮没有启动服务，也没有在 Ego 点页面按钮。真实远程数据、刷新后的持久化状态、错误详情和页面布局均未验收。
- 当前安装 AKShare 的本机函数名已确认；AKShare 函数是否从远程返回有效新闻记录、字段、时间戳和记录数，仍未验证。测试 venv `.venv-intraday` 没有安装 AKShare，不能从该环境推断导出名或远程可用性。
- 用户之前报告的本地 Ego profile 自选股为 0 只、预测线 0/0；此前数据检查报告 22 个计分项完成率 47.2%、3 个高影响未完成。此处是用户提供的既有观察，不代表本轮代码上线后的复测结果；不能用后台手工名单替代自选池。
- 12/25 盘后容器库指标和真实批次当前未复算；不能拿其他日期或其他账户库代替。当前未产生真实研判样本验收证据。
- 未通过 Ego 验证单股/批量/定时/手动按钮、缺数据原因、移动代理 C6 会话、刷新恢复，以及多个按钮和定时任务同时运行时的锁竞争。
- 对“远程空响应/无效响应无限重试”的防死等行为，本轮没有做真实网络故障注入或端到端测试；因此不宣称此类循环已在生产路径彻底修复。

### 额外测试阻塞

`tests/test_daily_forecast_service.py` 无法收集：仓库缺少 `lab_tmp.p3_integration_20261027.b1_oracle`。没有补造该模块或 fixture；该文件的覆盖状态为 **阻塞/未测试**。其余 forecast suites 结果见上表。

## 正式前瞻研究状态

诊断账本不等于正式 admission ledger，本轮没有启动 45 个有效信号日的计时，也没有将历史预测补入新轮。要启动正式研究，仍需冻结新预注册、模型/配置和候选池快照，并落实唯一 post-gate 统计对象。

本轮没有新增正式结算链；以下内容尚未实现为正式验收对象：

- T+1 开盘的真实可成交判断，以及停牌/封板时的 `not_filled/unknown` 处理；T+3 收盘结算、停牌/跌停延迟和未成熟状态。
- 主基准：同日完整冻结 pre-gate 自选池等权；副基准：CSI All Share 同期同成本口径。没有用 post-gate 子集替代主基准，也没有虚构缺失行情。
- 固定 30bp round-trip 成本口径、冻结配置/tag、正式候选全量登记和缺失日事件。
- 真实原始价格、证券类型和成交证据不足时，不宣称 OHLC 日线能证明实际可成交。

五支柱公式、催化层、因子筛选/多重检验、低价排雷与证据门槛变化均留在 shadow 研究范围；本轮没有将其合入生产规则。

## 下一步验收

代码状态可以交给用户启动本机源码服务后从 Ego 验收。先确认页面和自选池账户，再逐项测试单股、自选批量、手动采集/补跑、定时任务、数据检查和修复；真实数据有效性需同时检查来源、交易日、时间、单位、覆盖与持久化终态。只有完成这些页面和真实数据检查后，才能将 UI 项从“未测试/阻塞”改为通过。

## 追加复审批次：分量时间戳与闸门决策来源

本批按代码评审指出的反例补强，生产阈值和推荐行为保持不变。

- 对声明支持时间戳的来源，逐个收到的 SSE/SZSE/BSE 分量校验时间字段。缺失、时间格式错误、与交易日错位、晚于当前时刻、盘中陈旧或收盘后早于最终快照时间均返回明确状态；响应包含 `component_timestamp_checks` 和 `missing_timestamp_components`。
- 将**生产决策来源/金额/交易日**与**完整性验证来源/金额/交易日**分字段返回。若两者不同，`gate_decision_basis` 为 `legacy_compatibility_source_differs_from_verified`，不把验证金额拿来解释兼容决策。`success` 仍表示来源数据合同是否完整；下游研判上下文仍按既有 `is_depressed` 和有效数值消费。本批有回归确认仅切换 `success` 不改变下游上下文。
- 增加 UI API 的 `decision_comparison_text`，金额保留 3 位有效展示精度，避免将 1.499 舍入成 1.50 后显示错误的 `1.50 < 1.50`。闸门关闭或决策输入缺失时明确显示“未比较”；验证来源只在 `verified_source` 存在时标注。首页指标的标题和阻断说明分别展示决策值与验证值。
- 定时 EOD 与自选冻结触发仍写入 `trigger_source=scheduled`；回归已覆盖两类事件，不会落成按钮点击。
- 触发记录汇总文案同步覆盖手动与定时事件；今日无事件时显示“今日暂无手动或定时触发记录”。

本批验证结果：

| 项目 | 结果 |
|---|---:|
| `tests/test_market_turnover_gate.py`（包含各组件缺时间、错日、未来时间、陈旧组件、来源不一致、1.499 边界、闸门关闭/缺值、下游不受 `success` 单字段影响和 UI API 文本合同） | 34 passed |
| `tests/test_eod_scheduler_persistence.py -k scheduled_ui_trigger` | 2 passed，40 deselected |
| 三个外置 JS 与首页两个无 `src` 内联脚本 Node 语法检查 | 5/5 OK |

这些是代码合同和合成响应测试，不是远程行情实测或 Ego 页面验收。服务未启动，Ego 页面仍未操作。
