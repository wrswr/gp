# P4a 最终版 core / Robyn 接线审查（Worker 3）

日期：2026-10-27（Asia/Shanghai）  
范围：只读审查本次实际 P4a service/core/Robyn 源码、默认仓储路径、P3 快照读取与身份幂等；未改源码/测试，未运行测试或服务，未访问网络/生产数据。

## 实际观察版本

本次先记录当前源码哈希，再审当前文件；没有按实现报告中的旧哈希审旧稿。

| 文件 | 当前 SHA-256 | 结果 |
|---|---|---|
| `webui/services/review_orchestration_service.py` | `787C938F424BD9F014149545BE200299AF8A363561DC8FC99827AE8D0D5A70D6` | 当前实际审查版本；含因子失败封闭处理 |
| `webui/core.py` | `B395CDDAA8CEEB11B30674A4A9E69F2D4BB7A678C0E6A1ED20B3BA017769B97C` | 与目标一致 |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` | 与目标一致 |
| `webui/templates/stock_analysis_home.html` | `5D9FCBFCA14A6D0CFAC67791D87DC1A5AB36D8D1CC239AF917D233AF254827FC` | 仍为 baseline |

本次对照测试文件哈希：`tests/test_daily_forecast_api_contract.py`=`914B65068AEBA2731E1F9F8F7CE36177A7AA7DC0D3D80C04C85EE2FAA8E7547F`；`tests/test_review_orchestration_service.py`=`3419135911ACAE944B24536DBCA34A44359AF427252DDC0E22A9EEA50C6D0A23`；`tests/test_daily_forecast_repo.py`=`0F3A7CB4A14AA7DBB0500471F07AD750C616794A4A208F38790A46A22CE20177`；`data_store/daily_forecast_repo.py`=`B69EBFFCBC0DBF14D008AA4BF3E3CC2397CA05DF080382BB76AD72470E077956`。测试哈希与组长当前验收记录冻结值一致；该记录明确 pytest 未启动。本次只核对静态用例，不运行测试。

Worker 1 报告当前哈希：`P4A_IMPLEMENTATION_WORKER1_20261027.md`=`03090216968FD6F1E0FDAB54018524D04BD237431157D0623DD4EC90B78A2D26`；`P4_IMPLEMENTATION_WORKER1_20261027.md`=`398F5AC4ADC0CB5EA25E238F7B3A7B4F5522008B470D9A77F49359EED5401B88`。P4a 最终实现报告记录的 service SHA `2AC439D1…8797F478` 与本次实际观察相符；先前“缺失 exchange 时 P3 接受 `unknown`”的行为已由编排层 fail-closed 分支修正。

## 接线核对

1. **core 默认 fetcher 是 callable。** `build_review_orchestration_service()` 在请求调用时传入 `STOCK_KLINE_SERVICE.get_payload`，不是 service 对象；注入 fetcher 也直接作为 callable 传到编排构造器。POST 的 `run_daily_forecast()` 每次调用该工厂，没有跨请求编排 service 单例。
2. **P3 仓储 root 没有重复追加 namespace。** core 将 `RESULTS_DIR` 传给 `DailyForecastRepository`。`RESULTS_DIR` 是动态 `_AccountPath("results")`；P3 repo 在自己的 `_namespace_path()` 中追加一次 `daily-forecast-v1`。不存在 core 预先追加后又由 repo 重复追加的路径。
3. **Robyn 真实原生路由与 core 方法匹配。** `_native_post("/api/daily-forecast")` 调 `webui_core.run_daily_forecast(_request_json(request))`；`_native_get("/api/daily-forecast/:forecast_id")` 通过 `_path_param` 取得 ID 并调 `webui_core.get_daily_forecast(...)`。两者使用 `_native_route` 注册进 Robyn 并写入 `NATIVE_ROUTE_KEYS`。
4. **响应边界一致。** POST 参数错误 400；成功且成功持久化 200；结构化取数/资格/模型/存储失败 503，并在 `data` 留存本次状态、在 `error` 给 gate/reason。GET 非法 ID 400、未找到 404、成功 200。没有将 P1/模型不可用映射为 401。
5. **GET 是 P3 仅读路径。** core 用 dummy fetcher 构造 storage-only service，不解析 `STOCK_KLINE_SERVICE`；`get_forecast()` 只调用 repository 的 `get_forecast()`、`list_events()`、`list_labels()`，不调用 Kline fetch、factor calculator 或 P3 `predict()`。P3 repo 读取 COMMIT 与原快照并校验 hash/ID；返回的是已保存 forecast 与追加事件/标签。
6. **旧 stock-kline 路由未变化。** 当前 `/api/stock-kline/:stock_code` handler 与 P4 `before/webui/robyn_app.py` 的 612–621 行逐行一致。

## 默认装配、路由与 GET 零副作用的测试对照

- `webui/core.py:4321–4360` 默认工厂将 `STOCK_KLINE_SERVICE.get_payload` 作为 callable 注入，默认 P3 service/repository 分别构造为 `DailyForecastService()` 与 `DailyForecastRepository(RESULTS_DIR)`；`run_daily_forecast()` 每次构造编排 service 后调用 `run_review()`。`webui/core.py:4365–4384` 的 GET 路径显式使用 dummy fetcher，不解析 Kline service；传给 service 的 clock 仍为 `None`，但 `ReviewOrchestrationService.get_forecast()` 只校验 ID 后读取 snapshot/events/labels，不调用 `_now()`、fetcher、factor calculator 或 P3 `predict()`（service:494–510）。
- Robyn 的 `_native_route()`（`webui/robyn_app.py:70–85`）调用 `app.add_route()` 并登记 `NATIVE_ROUTE_KEYS`。真实 handler 在 `robyn_app.py:2149–2185`：POST 委托 core `run_daily_forecast()`，GET 提取 path 参数后委托 `get_daily_forecast()`，错误映射分别保留 400/404。
- `tests/test_daily_forecast_api_contract.py:93–188` 的 in-process API 用例检查两个 route key，执行 POST→GET；GET 时将 fetch、P3 `predict`、clock 和 factor calculator 注入 fail-if-called 替身，并断言 `side_effects == []`、仓储 `snapshot.jsonl` 字节未变化、fetch 列表不增加。该证据覆盖真实 handler→core→repository 调用链，但不是 Robyn socket/dispatcher 的网络级验证。
- 同文件 `:366–403` 静态用例还检查非法 ID 400、不存在 ID 404，以及旧 stock-kline handler/route 仍可用。`tests/test_review_orchestration_service.py:330–374` 覆盖未传交易所时 fail-closed：保留因子计算结果、预测为 `None`、状态为 `model_not_applicable`、快照文件列表与内容不新增。上述仅为测试内容审阅；没有执行这些用例，因此不表示通过。

## O09 Robyn 错误状态与 envelope 覆盖审查

- **源码控制流（静态）：** `webui/robyn_app.py:153–164` 中 `_request_json()` 将空 body、JSON 解码失败、JSON 非 object 都折叠为 `{}`；因此 malformed JSON 和 array/null body 会继续经过 POST handler 的 core 请求校验并由 `ReviewRequestError` 映射到 400，但目前不会得到专门的 JSON/body 错误码。POST handler `:2150–2168` 对 `ReviewRequestError` 返回 `{success:false,data:null,error:{code,message}}` / 400；业务 gate 失败则返回另一种 `{success:false,data:result,error:{code,reason_codes}}` / 503。GET handler `:2172–2187` 将非法 ID 映射为同样的 400 envelope，将 `FileNotFoundError` 映射为 `{success:false,data:null,error:{code:"forecast_not_found"}}` / 404。
- **测试源码覆盖（静态，不等于运行通过）：** 当前 `tests/test_daily_forecast_api_contract.py:614–659` 已覆盖空 object、非法 mode/model、空原始 body、malformed JSON、JSON array 的 400；逐项断言 `success=false`、`data=null`、精确 `error.code` 与字符串 message。GET 用例 `:660–683` 覆盖非法与不存在 forecast ID 的 400/404、结构化 envelope 和相应 `error.code`（`invalid_forecast_id` / `forecast_not_found`）。`tests/test_review_orchestration_service.py:421–429` 另有 service 层错误码断言。API 测试哈希与组长冻结值一致，但 runner 未启动，没有动态通过证据。
- **动态结果边界：** 组长 [P4a 验收记录](P4A_ACCEPTANCE_LEADER_20261027.md) 已记录与当前哈希一致的冻结版本，但单 runner 启动被拒、pytest 未启动。P4a 未验收。
- **最小建议：** 由主管在获准执行通道运行已冻结单 runner 并记录结果；静态覆盖完整不等于测试已通过。本 Worker 不改测试、不运行。

## O08 P3 快照及追加流 GET 对照

- **调用链静态核对：** P3 repo 合同在 `docs/implementation/INTEGRATION_P3_TASK_CARD_20261027.md:40–42` 定义 `get_forecast`、`list_events/labels`；实现 `data_store/daily_forecast_repo.py:511–525,832–846` 读取并校验已提交原快照及事件/标签流，标签读取还校验有效修订链。编排 service `webui/services/review_orchestration_service.py:511–527` 返回 `daily_forecast` 原快照、`events` 和 `labels`。core `webui/core.py:4365–4383` 直接返回该结果；Robyn `webui/robyn_app.py:2172–2188` 成功时包进 `{success:true,data:result}`，未知 ID 的 `FileNotFoundError` 返回 404 与 `error.code=forecast_not_found`，格式非法 ID 返回 400 与 `error.code=invalid_forecast_id`。最新 service 哈希 `787C938F…D5A70D6` 新增的 factor calculation failure gate 只在 POST 编排分支执行；GET 仍只走 `get_forecast()`，不调用 factor calculator、P3 predict、clock 或 fetcher。
- **覆盖情况（静态源码）：** API handler 用例 `tests/test_daily_forecast_api_contract.py:110–261` 使用合成 confirmed calendar 创建已有预测，追加 status event 和成熟 label 后，经真实 Robyn GET handler 断言原始 forecast 与提交前相同、events/labels 各包含 repo 读回的新增条目、实际收益一致。GET 仍有 fetch/P3/clock/factor 禁用替身，断言无副作用且 `snapshot.jsonl` 字节不变。该用例验证 API handler→core→repo 的读取合同；P3 repo append/validation 不在本次验收范围内。API 非法 ID 与 not-found envelope 见 `:660–683`。
- **成熟时点严格标准：** Worker4 在 `P4_CASE_REVIEW_WORKER4_20261027.md:289–291` 指明冻结门槛是严格晚于目标日 16:05（Asia/Shanghai）。当前 API fixture `tests/test_daily_forecast_api_contract.py:188–208` 令 `source.observed_at` 与顶层 `recorded_at` 都等于 `${target_date}T16:05:00+08:00`，等于 cutoff，不满足严格大于。正确验收应要求 horizon 的 `target_date` 与 label `target_date` 相同，且将两个 aware 时间戳解析为时刻后分别满足 `observed_at > target_date 16:05:00+08:00`、`recorded_at > target_date 16:05:00+08:00`；建议同时保证 `recorded_at >= observed_at`，避免标签记录早于来源观测。fixture 可采用 observed 16:06、recorded 16:10。当前 repo `_validate_mature_label()`（`data_store/daily_forecast_repo.py:609–654`）只要求 `observed_at` 有时区且 `source_complete_through_date >= target_date`，未比较 16:05 cutoff；顶层 `recorded_at` 在该路径也未做成熟时间校验，因此必须由冻结测试显式断言严格时序。相同 helper `tests/test_daily_forecast_repo.py:131–153` 的成熟标签 source observed_at 也等于 16:05、recorded_at 为 16:10；若该 helper 被作为“收盘后成熟”的证据，同样需满足上面的严格 observed_at 标准。此结论是 fixture/时间合同审查，不重开 P3 仓储验收。
- **仓储层与失败边界：** `tests/test_daily_forecast_repo.py:162–179` 覆盖创建后原快照精确读回和初始流；`:376–392` 覆盖 append status event 后 `list_events`；`:469–506` 覆盖 append、去重及修订标签只追加保留。损坏的 commit/snapshot/event/label 流仍会令 repo 抛出 `ValueError`（如 `daily_forecast_repo.py:477–509,832–845`）；Robyn GET 仅捕获 `ReviewRequestError` 和 `FileNotFoundError`，没有定义损坏/IO 仓储错误的结构化 HTTP 映射，框架如何呈现未被验证，API GET 也未覆盖该失败路径。
- **最小建议：** 健康快照及非空追加流的 GET 回读缺口已在最新静态 API 测试中补上。若 O08 还要求损坏存储的 HTTP 错误合同，需单独约定并测试状态码/envelope；这不重开 P3 repo append 验收。本 Worker 不修改测试或源码。
- **运行状态：** `docs/implementation/P4A_ACCEPTANCE_LEADER_20261027.md` 记录冻结 runner 被执行策略拒绝，pytest 未启动；上述全是源码/测试内容静态证据，不是动态通过。

## P3 身份与幂等边界

P3 `DailyForecastService` 的 identity 包含 `request_id`、code、exchange、origin mode、anchor、P1 `input_ref`、model 与 target contract；`generated_at` 不在 identity 中。repo 对已存在 forecast ID 会再次加载/校验快照，并比较去掉 `generated_at` / `content_hash` 的业务 payload；同身份相同内容重试返回旧快照，因此保留首次 `generated_at`。相同 `request_id` 但输入/模型/锚点/交易所身份不同会有不同 `identity_hash` 与 forecast ID；request_id 本身不提供全局单记录去重。

### 交易所未知与可调用边界

当前 service 在 request parser 中将 `exchange` 作为可选输入；未提供时响应标记 `exchange_identity_status="unknown"` / `identity_validation="unknown"`。静态控制流确认：P1 数据有效且当前 gate 已通过时仍会计算并返回本次 P2 因子，但添加 `identity_unconfirmed`，构造 `daily_forecast.data_status="unavailable"` 的响应对象，然后跳过 P3 `predict()` 和 repository `create_forecast()`；`persistence.status` 保持 `not_attempted`，并由已有状态映射得到 `gate_state="model_not_applicable"`。因此当前编排层不会把 `unknown` 传入 P3，也不会落存无交易所身份的预测。这个 fail-closed 分支是编排响应对象，不是带 P3 `forecast_id` 的持久快照。

显式提供通过枚举检查的交易所时，POST 标记 `exchange_identity_status="caller_asserted_unverified"`、`identity_validation="unverified"`；此值仍用于 P3 identity，并可能用于日历查询，但没有代码与交易所主数据的交叉核验。GET 从存储快照的 exchange 字段派生并回传 `caller_asserted_unverified` 或 `unknown`，`identity_validation` 相应为 `unverified` 或 `unknown`，明确不声称已验证交易所。P3 快照本身不保存独立的 caller provenance 字段；GET 能保守表达“存在交易所声明但未核验”，不能证明字段当初由谁提供或有无外部核验过程。此限制与缺失交易所 fail-closed 已分开处理。

显式交易所的剩余边界：`SSE/SZSE/BSE` 只做枚举校验，没有和代码或可信证券主数据交叉校验；所选值进入 P3 identity，也可能用于日历查询。调用方若给错交易所，可能形成自洽但目标日历错误的预测身份。当前 POST 和 GET 均将它明确标为未核验；这不等同于服务端验证了代码/交易所对应关系。

### 动态账号路径的运行前提

默认 core 工厂在执行时解析账号代理及 `_AccountPath`，因此 `user_scope` 已建立时 fetcher/repository 都会落到当前账号路径。但对 `webui` 的只读搜索只找到 `user_scope()` 定义与后台任务调用，在 Robyn middleware/handler 没有发现设置该上下文的调用。若 Robyn API 预期多租户隔离，实际请求目前会使用共享默认根而非已认证租户根；需由现有认证/上下文 owner 确认。单用户/legacy 运行则走现有共享 results 根。P4a 未新增认证中间件。

## 阻塞与下一交付

- 当前源哈希与 Worker 1 P4a 最终实现报告中记录的 service SHA 一致。报告记录本次确认为静态源码观察，尚未经过运行时/测试验收。
- 显式 exchange 的来源字段没有随 P3 快照保存；GET 根据存储字段保守标记为未核验，不声称身份已验证。若产品要求审计原始 caller provenance，当前快照合同仍未提供该证据。
- P4a 两份 O01–O11 测试仍须由组长冻结并以单 runner 运行；本审查是静态接线证据，不代表 API/运行时验收通过。
- 需由接口/部署 owner 确认是否接受调用方显式交易所仅作未核验声明，以及 Robyn 用户上下文是否由项目外层 middleware 注入。若无多租户上下文，这是共享默认根的明确产品边界。
- P4b 页面仍不开启，直到组长对 P4a 验收作出结论。

审查限制：未启动 Robyn、未执行测试或发出网络请求；`/api/daily-forecast` 路由注册及处理器只按源码静态核对。测试代码把 handler in-process 串到 core/repository 并声明了若干状态、快照及零副作用断言，但组长记录 runner 未启动，故无动态通过结论；也未覆盖 Robyn socket/dispatcher 的网络级行为。
