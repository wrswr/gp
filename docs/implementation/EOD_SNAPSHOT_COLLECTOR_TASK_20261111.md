# EOD 收盘后数据采集与快照任务（dev）

## 本轮目标

把《Lumo_Trade收盘后数据获取及六窗口讨论结论_2026-11-11.md》里可在本地落地的 P0/P1 边界放进 `dev` 主目录：

- 按点时股票池和交易日做完整性核验，不再用“每天至少 N 行”推断全市场完整；
- 将供应商请求、参数摘要、响应哈希、原始响应路径写入追加式 request ledger；
- 将每次 EOD 原始数据写入 `runtime/research/eod_snapshots/<trade_date>/<snapshot_id>/raw/`，manifest 不可覆盖；
- 将权限、必需字段、停牌/退市/未上市和缺失活动股票分开计数，缺证据时输出 `blocked_permission`/`blocked_data`/`partial`；
- 采集任务与页面请求解耦，正式研判仍只读本地输入，不在页面线程补网；
- Compose 默认启动独立 `eod-collector` worker；worker 默认待命，页面开关持久化到共享 runtime 文件，只有开关开启且前置条件齐备才采集。

## 已实现文件

- `data_store/eod_snapshot.py`：股票池完整性、请求台账、manifest、哈希和不可变写入合同。
- `data_store/eod_collector.py`：注入 fetcher 的后台收盘批次编排；快照完成后由只读
  `data_store/eod_history_reader.py` 优先提供给日线研判/历史回放，正式研判仍只接受
  manifest 为 `ready` 且满足当日准入条件的快照。
- `data_store/eod_history_reader.py`：按股票代码合并不可变 EOD manifest/raw，禁止网络补数、
  覆盖和未来日期；未 ready 的行可用于历史展示/回测，但保留 `daily_snapshot_unverified`。
- `scripts/eod_collector_scheduler.py`：页面持久开关控制的工作日任务；名单优先读取手工覆盖项，否则跟随当日研判候选快照。
- `compose.yaml`：加入常驻但默认待命的 `eod-collector` 服务，与主应用共享 `./runtime:/data/user`。
- `tests/test_eod_snapshot.py`：7 个合成用例，覆盖完整股票池、缺失活动股、未知状态、重复/意外行、请求台账幂等/冲突、manifest 不可变和采集落盘。

## 启动方式

worker 随普通 Compose 部署启动，默认只待命。页面“盘后行情自动采集”的代码框可手工覆盖名单，保存到宿主机 runtime/research/eod_roster/expected.json（容器路径 /data/user/research/eod_roster/expected.json）；手工名单留空时，任务从当日最大研判候选快照选取前 10 只。候选名单尚未生成时 worker 等待，不发行情请求。编辑和保存只写配置，不请求行情；关闭浏览器不影响后台 worker。

首次部署/更新时，在项目根目录执行：

```powershell
docker compose up -d --build
```

页面启用前检查后台 worker 心跳及至少一个来源通过 W0。没有手工名单不再是开关阻断项；后台会等待当日候选池生成。该开关写入共享 runtime 文件；关闭浏览器不会停止 worker。每个来源仍按当前研判用途检查 W0，单个来源拒绝或持续故障时跳过该来源，不会中止其他已准入来源。

页面采集开关初始为关闭。EOD 默认来源固定为免费的 Eastmoney、Sina，以及可选的平安终端官方本地导出；不调用 TuShare 或 BaoStock。每个来源仍按来源和用途通过 W0 后才请求；来源级连续错误 3 次会在本批次熔断该来源，其他来源继续。批次为 partial/not_ready/failed 时最多每天尝试 2 次，第二次默认间隔 15 分钟；候选名单未生成不计一次采集尝试。

计划任务只有一个取数入口 `data_store/eod_market_data_adapter.py`。它按名单逐股票调用已准入的免费来源适配，统一规范字段并对同股同日行情去重/核对；平安终端导出先落入本地批次目录，再由同一个日线接口读入。采集结果与已有 `market_daily` 以 `(ts_code, trade_date)` 幂等 upsert：新值补缺，来源缺失的 `NULL` 不清空库中已有值；同日已有快照不再阻止重跑，因此补缺可以再采再入库。必需字段（OHLC 与成交量）有效、且复权口径明确为原始未复权的 Sina/平安行可写入既有 `market_daily`。成交量从股换算为手、成交额从元换算为千元，以匹配该表现有字段单位；复权口径未知/调整口径的记录仍留在审计快照，不写入该规范表。批次整体为 partial 时，合格的逐股行仍可写库；coverage 状态继续保留为 partial/blocked_data，不会被提升为 ready。写库明细写入同快照目录的 `cache_write_receipt.json`。
日线 `current_review` 与显式 `historical_research` 入口默认先读 `EOD_OUTPUT_ROOT` 下的快照；找到快照后不再用在线行情覆盖同一输入。普通页面展示和既有历史回测仍可使用旧档案，便于在新快照尚未积累时回测。当前研判若不是 ready、当日快照或至少 30 根日 K，则返回明确未准入状态而不回退在线源。

Compose 中 `LUMO_PAGE_AUTO_FETCH` 默认值为 `0`：页面个股研判在容器内不主动补网，
只使用本地缓存/EOD 快照；要临时保留旧的页面补偿行为可在本地 `.env` 显式设为 `1`，
并由页面开关控制独立后台 worker。

## 历史基础实现验证记录

以下结果来自页面控制接入之前的底层 EOD snapshot 实现，不代表本轮 UI/API/常驻 worker 改造已验证。下面另列本轮日线研判输入桥接的隔离回归结果；未调用真实数据源、未重启服务。

```text
.venv-intraday/Scripts/python.exe -m pytest -q tests/test_eod_snapshot.py
7 passed in 2.06s
py_compile: passed
compose.yaml: parsed by PyYAML
```

本轮单元验证使用 mock。实际来源准入以运行环境中的 W0 负责人确认配置为准；供应商书面合同状态仍保留 `pending_written_evidence`，不把负责人确认伪装成供应商合同或数据再分发许可。正式研判仍要求快照/数据满足各自的数据质量准入。

### 本轮日线输入桥接的隔离回归

`data_store/eod_history_reader.py` 只读合并不可变 EOD 快照；`current_review` 和显式
`historical_research` 命中快照后不再在线覆盖同一输入。普通展示和既有历史回测仍保留旧档案路径。
使用合成快照与 mock provider 运行：

```text
.venv-intraday/Scripts/python.exe -m pytest -q \
  tests/test_eod_snapshot.py \
  tests/test_eod_history_capture_routing.py \
  tests/test_kline_frozen_bar_overlay.py \
  tests/test_kline_patterns_payload.py
26 passed, 2 warnings
```

本轮验证只覆盖日线 OHLCV 输入路由；公告、政策、行业资讯等 PIT 证据仍需各自的每日快照适配器，
不能由本桥接结果宣称已完成。

本轮新增/变更文件 SHA-256：

- `data_store/eod_history_reader.py`: `F6460446935F64746D19F9A888CA9EDB611E4198F8F9FBA6C20C0E647B409242`
- `webui/services/capture_kline_service.py`: `CC9CF2DC8FC42A95A1648ACC471E43A260919C6DC1E0313CDCFF450F7E174477`
- `tests/test_eod_history_capture_routing.py`: `F3D87936A422C8A8B4607BFDF7A84769C3A0CFAABEAD25ACDE64403088459ADE`
- `tests/test_eod_snapshot.py`: `92273731BBE996CF722BD8417FC25C6DD8F03BECE24B99E94BBAB615D5726353`

## 页面开关改造前的 SHA-256 基线（改造后已变化）

- `data_store/eod_snapshot.py`: `DAB222D87325E567A94F1490F728F6BACE97E0167BCAA6E7C6E872ED9E13EA60`
- `data_store/eod_collector.py`: `5E9E2A27CE7BF77DC94282DD7547D9DF94F0AB18985F270B9F2F21454802646B`
- `scripts/eod_collector_scheduler.py`: `5395F0519A9AE741FABC4AA66CF8A27A3F5961530901005DBF3BE64A4ED2CEB7`
- `tests/test_eod_snapshot.py`: `3CD404006A17F5806F51BDD9A9321D50E61CD49B2E04E733E7814239CAE26A9B`
- `webui/services/stock_suite_service.py`: `D0C01355C31713597D72EBC92BBA4F1EC718F2FB48B972C7D9CF02F3FB500E98`
- `tests/test_stock_suite_service.py`: `8FEBF0813AFF4DD46FEF1D66C230CBECE5C832D9F79590BB57AA732F083AC96D`
- `.env.example`: `6716F6E134AE9E2E792E922864ECC211D52781676D22B41F442DFD8A9F3D7CBF`
- `compose.yaml`: `D352A185AB431516B9F3F4433859FAF366F73C5064D6994A9C4F70B451C294A4`

## 统一多来源采集与研判输入（2026-11-12）

盘后采集不再在第一个来源成功后结束：每只股票会在单股总时限内依照
`configured_collection_sources()` 的顺序尝试全部已配置来源。来源适配仍只负责把各自响应
转成 `ohlcv_fetch._canonicalize_daily_frame()` 的统一 OHLCV 字段；来源之间不再各自接一套
研判逻辑。随后 `data_store/daily_data_reconciliation.py` 按证券代码/交易日去重并选择一个
规范行，连同交叉核对状态写入 EOD 快照；`eod_history_reader` 和 `capture_kline_service`
继续把同一快照只读送入历史回放与单股研判。

多来源采用“并集收集、重合核对”，不是要求每个平台都成功才保留行情。A 股 OHLC 的比较
只在复权基准有明确证据且一致时进行；原始未复权数据之间可比较，未知锚点的前复权数据
不能和原始价混比。两个可比来源严重分歧时不取平均、不静默选一个，而是将该股票/日期标为
`conflict_unresolved`、记入 request ledger 并从规范快照排除；唯一多数一致时选多数组中配置
优先级最高的来源。所有候选以摘要哈希留痕；不可比、少数异值或无法判定的冲突会在 ledger
中附规范字段值和复权口径，便于追溯，供应商完整响应体不会重复膨胀写入 ledger。

缺失成交量/成交额保持 `null`，不会改成 0；缺失日涨跌幅也不会用“收盘价相对开盘价”冒充，
因为正式日涨跌幅应相对昨收且可能涉及除权口径。研判 API 同时带回跨源核对状态及成交量、
成交额、涨跌幅字段覆盖数，供页面/诊断辨认资料缺口。

本地隔离验证命令与结果：

```text
.venv-intraday/Scripts/python.exe -m pytest -q tests/test_daily_data_reconciliation.py tests/test_eod_snapshot.py tests/test_eod_history_capture_routing.py tests/test_kline_service.py tests/test_daily_source_priority.py tests/test_daily_forecast_input_reader.py tests/test_daily_forecast_preview_service.py tests/test_operation_models.py
90 passed
```

该验证使用 mock 数据，没有请求行情站点，也没有重启当前容器。真实可采集来源仍由当前
EOD 开关、来源清单和 W0 权限/用途门禁决定；负责人确认仅覆盖登记的本地用途，供应商合同状态没有被改写。

### 容器运行态链路验证（2026-11-13）

Windows 宿主机目录绑定到 Linux 容器时，SQLite WAL 的 `-wal/-shm` 侧车文件在当前 Docker
运行环境中无法稳定打开，导致 worker/页面报 `unable to open database file`。容器的 app 与
EOD worker 现显式使用 `KRONOS_SQLITE_JOURNAL_MODE=DELETE`；桌面原生启动仍默认 WAL。连接初始化
先设置 busy timeout，并保留 WAL 初始化失败时回退至 DELETE 的兼容逻辑。

本次执行 `docker compose up -d --build lumo-trade eod-collector` 后验证：

```text
app container health: healthy
worker: started; persistent collection switch: disabled
container PRAGMA journal_mode: delete
container market_daily readable: 8,766 rows
resolve_expected_roster(20261112): ready, 10 stocks
GET /api/settings/eod-collector: HTTP 200
current date roster: no_same_day_candidate_snapshot (expected; no stock request made)
```

页面 API 返回 `can_enable=true`、`blockers=[]`，且与 worker 共用控制文件。由于 2026-11-13
当日候选快照尚未产生，当前日期名单返回等待状态；worker 保持关闭，未发起行情请求。用前一
交易日的已保存候选快照检查名单解析，确认容器可从共享数据库读出 10 只股票。该验证证明名单
与持久化运行环境可读；真实来源抓取仍需用户在页面启用开关后按计划触发。

此前 100 股试采批次的隔离回放已经通过当前 `run_once → EOD snapshot → market_daily upsert`
路径：原始结果 99 行，98 行符合原始未复权 OHLCV 规范并新增/更新到 `market_daily`；1 行
复权基准未知/调整，不进入规范行情表但留在审计快照；名单中另有 1 股没有来源数据，因此
批次状态保留为 `blocked_data`，未伪报完整。该回放复用已有数据，没有再次请求上游。

