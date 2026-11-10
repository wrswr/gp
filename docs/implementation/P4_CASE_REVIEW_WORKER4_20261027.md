# P4a 编排/API 用例审查（Worker 4）

日期：2026-10-27（Asia/Shanghai）  
范围：只读检查 P4 任务卡 O01–O11 对应的实际 API/编排代码与 mock 测试是否覆盖真实接线。U01–U07 属 P4b，本报告不执行、不审查。未改源码/测试，未运行测试/服务。

## 结论

**P4a 目前尚无实现或验收用例，O01–O11 均不能判为已覆盖。** 下列目标缺失：

- `webui/services/review_orchestration_service.py`
- `tests/test_review_orchestration_service.py`
- `tests/test_daily_forecast_api_contract.py`
- `docs/implementation/P4_ACCEPTANCE_LEADER_20261027.md`
- `lab_tmp/p4_integration_20261027/`

`webui/core.py` 与 `webui/robyn_app.py` 已存在，但静态搜索未发现 daily forecast orchestration、`/api/daily-forecast` 路由或其服务调用。当前 Robyn 仍只有既有 `/api/stock-kline/:stock_code`（`robyn_app.py:612-621`）、盘中预测快照和 journal 路由（`:688-744`）。因此还没有“调用真实 core/注册路由”的处理版可以审查，孤立 helper 的测试即使之后出现，也不能替代 O10。

静态保护文件哈希：`webui/core.py`=`EF3AEEBAECA4E0EBC6D736D776416A9CF40DBC4A9561E3A8FD1B292AA6A82805`；`webui/robyn_app.py`=`BD8933E278557BFC05E32507507E0AF6D54696271D3C543061870493757D864E`；P3 service=`89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`；P3 repo=`B69EBFFCBC0DBF14D008AA4BF3E3CC2397CA05DF080382BB76AD72470E077956`。此处哈希仅是只读观察，不替代组长 P4 baseline manifest。

## O01–O11 可执行覆盖要求

由于 P4a 测试文件不存在，以下是审查这些断言时的最低边界，**不是声称已实现或已测试**：

| ID | 必须从真实入口验证的行为 | 当前状态 |
|---|---|---|
| O01 | 通过实际 `POST /api/daily-forecast` 或其真实 core 调用入口，重复当前请求时每次都观察到 fetcher `force_refresh=True, purpose=current_review`；缓存/同 request_id 不得跳过本次获取。mock 需记录真实调用参数和次数。 | 路由、服务与测试均缺失。 |
| O02 | mock K 线源失败；断言 P2 factor 与 P3 forecast 均未调用，响应为 `data_status=unavailable`、保留具体原因、结果为空，且 repo/旧预测没有被用作本次结论。 | 无真实编排链可核。 |
| O03 | 用 P1 返回的具体拒绝原因（如不完整/权限未知/当前分析不允许）驱动 API；断言原 reason/status 传递，不转换成 HTTP 401 或猜成授权失败。需区分 HTTP status 与 JSON 内业务 `data_status`。 | 无测试。 |
| O04 | 令 factor 与 P3 spy 捕获收到的同一不可变输入快照；断言 input hash、records、as-of、source、adjustment 完全一致。仅分别调用 helper 无法证明编排没有重取/重构不同输入。 | 无编排。 |
| O05 | historical 模式下提供 anchor 之后的未来记录；真实 orchestrator 调 P1 builder 后，断言交给 P3 的记录 `<= anchor_date`，重建 hash/record_count/last_bar 与切片一致；未来行只能去 actuals，不进入预测身份。 | 无编排/测试。 |
| O06 | current 与 historical 分支分别驱动；缺 provisional、unknown adjustment、analysis_allowed=false 等事实不得由 orchestrator 补成合格值；historical reconstruction 保留原 P1 状态，不晋升 current。 | 无编排/测试。 |
| O07 | 成功路径实际调用 repo 并返回 repo 首次冻结的完整快照；相同身份重试不改首次 generated_at。单独注入 repo 写失败，断言响应明确 `persistence_failed`，不说“已保存”，同时不掩盖数据/计算状态。 | 无编排/测试。 |
| O08 | 调用真实 GET handler `GET /api/daily-forecast/:forecast_id`；spy 证明不会触发 fetcher、factor、P3 predict、clock 或重建；只返回仓储原快照及标签/事件，未找到为 404。 | GET 路由缺失。 |
| O09 | 通过注册后的 HTTP handler 覆盖非法 body/code/request_id/mode/model/anchor/id 的 400 与 unknown forecast 404；有效但结构化 unavailable 不应变成假成功或笼统异常。对照既有 `_json_response`（`robyn_app.py:166`）冻结 status/body 边界。 | 无 API contract tests。 |
| O10 | 至少一个测试通过实际 Robyn 注册路由调用 core 默认装配；依赖通过构造器/工厂替换为 mock Kline fetcher、forecast service、repo、clock/calendar，并断言完整调用链和返回值。仅直接 new orchestration helper 不算。 | 当前没有新路由或默认服务组装，未能覆盖。 |
| O11 | 用冻结旧评分/推荐输出 fixture 对比处理前后；请求 P4 后原 legacy assessment、风险分、正式资格字段不变；另从现有 `/api/stock-kline` 实际 handler 确认响应 schema/调用行为未变。 | 无 P4 处理版或测试。 |

### Mock 真实性门槛

1. 路由测试要调用实际 Robyn handler/注册应用所用函数，不能只 `service.predict()` 或单测内部拼装的 helper。
2. mock 必须注入 fetcher、P3 service、repo、clock、calendar；用 `assert_not_called` 证明失败时后续层没有执行，用调用参数/快照相等断言证明成功链路数据一致。
3. 临时 repo 必须落在组长 P4lab；测试不能复用生产默认 root，也不能启真实服务器常驻进程、真实行情提供商或模型。
4. 当前请求“强制获取”与预测复用必须分别断言：forecast cache/idempotency 允许复用预测记录，但不允许省略当次 online refresh 请求。
5. O10/O11 至少各有一条端到端边界：实际 core 默认组装+Robyn 路由，以及旧评分/推荐和 K 线 API 的冻结回归。

## P4b 边界

U01–U07 全部留给 P4a 验收后的 P4b；此轮未读取或审查页面交互、三日图渲染、旧前端漂移计算、迟到请求 token 或加载状态，也未运行浏览器。

## 阻塞项

当前无 P4a 处理版与测试供独立复核。应先按任务卡完成 before/hash 与 `baseline_ready`，再由工人1实现服务/core/route、组长固定 O01–O11 mock 用例。处理版冻结后，本报告可按这些具体实现和测试重新做定点复审；在此之前不能报告 P4a 通过，也不能开始 P4b/P5+。

审查边界：仅静态搜索与读取任务卡/现有入口文件；未改源码/测试、未运行测试或服务、未访问真实供应商/模型/采集、未部署。P4b 页面项未执行。

---

## P4a 续办状态核对（2026-10-27）

依最新续办指令读取原任务卡和现有 baseline_ready；未重做基线。确认 `lab_tmp/p4_integration_20261027/P4_BASELINE_MANIFEST_20261027.json` 状态 `baseline_ready`，manifest SHA-256=`381CCC8AB7D341D7C055BFCB1E34407AD81FB9ED1446410BC092656E02288A10`；`P4A_BASELINE_READY_20261027.md` 记录 P1–P3 保护文件 23 项全匹配、mismatch=0、P3 repo 纳入保护。before hash 与先前静态快照一致。

本次盘点仍缺 P4a 实际交付：`webui/services/review_orchestration_service.py`、`tests/test_review_orchestration_service.py`、`tests/test_daily_forecast_api_contract.py`、`docs/implementation/P4_IMPLEMENTATION_WORKER1_20261027.md`、`P4_REVIEW_WORKER3_20261027.md`、`P4_ACCEPTANCE_LEADER_20261027.md` 均未见；组长的 `P4_REVIEW_WORKER2_20261027.md` 已存在，审查的是依赖与前置差距，不是 P4a 实现。`webui/core.py`、`webui/robyn_app.py` 的当前哈希仍为 baseline，尚无三日编排接线/新路由证据。此前本报告对 O01–O11 的“无处理版/测试”结论仍有效。

### 已有接口裁定与仍须一次冻结的点

baseline manifest 已登记真实依赖接口：

- current Kline seam：`webui.core.STOCK_KLINE_SERVICE.get_payload(code, period="daily", limit=..., force_refresh=True, purpose="current_review") -> (payload, error)`，payload 带 P1 `input_contract`。
- factors：`analysis.factors.daily.compute_daily_factors(records, input_contract=...)`。
- P3 service：`DailyForecastService.predict(input_snapshot, model_ref, generated_at=..., request_id=..., calendar_ref=...)`；P3 repository：显式 root 的 `DailyForecastRepository`。
- Robyn：使用 `_request_json`、`_json_response(payload, status_code=...)`、`_native_get/_native_post`、`NATIVE_ROUTE_KEYS`。
- 默认 Kline service 目前因无 trusted timeline/range capability，在 cache/provider 前对 `current_review` fail-closed。必须如实返回具体 blocked/unavailable，不得声称供应商在线查询已完成或改写 P1 门。

在组长冻结测试前，仍需工人1/组长一次登记最终可调用构造器/方法名、core 薄接线函数、GET/POST handler 名与 path param 获取方式，以及 response envelope/status 映射。P4 卡已明确 envelope 要与 `_json_response` 对齐；helper 名称可由工人1定，但测试必须经真实 route 调用。失败状态至少需区分非法请求 400、未找到 404、请求已执行但资格/模型不可用的结构化 `data_status=unavailable`、仓储失败 `persistence_failed`，并保留具体 reason；不能让合法 unavailable 伪装成功保存或 HTTP 401。

### 角色内下一交付

工人1提交 service+core 薄接线+Robyn route 冻结实现与报告后，工人2/3/4才能分别对真实截止/资格、接线路径、O01–O11 mock 断言复审；组长随后冻结测试并唯一串行运行 before/processed。当前未重做基线、未写源码/测试、未运行测试/服务、未进入 P4b/P5+。生产只读边界仍在。

---

## P4a 最终稿与组长测试准备稿复审（2026-10-27）

前述“编排服务/route/tests 不存在”是早先时间点的观察，**已过时**。本次读取 `P4A_IMPLEMENTATION_WORKER1_20261027.md`、`P4_IMPLEMENTATION_WORKER1_20261027.md`、`lab_tmp/p4_integration_20261027/P4A_TEST_PREP_LEADER_20261027.md`，并只读检查现行 service/core/Robyn 接线与测试文件状态。未运行代码。

### 当前冻结哈希核验

| 文件 | 当前磁盘 SHA-256 | 核验 |
|---|---|---|
| `webui/services/review_orchestration_service.py` | `37797F644D47ED1A4EB47E0BC4B1AE09E9DA6BDD56B3427C7410F8844C9DD05C` | 与通知目标 `805B3E46…` 不同；与 P4A 实施报告所记 `72F63755…`、P4 实施报告所记 `DD4F7BA4…` 也不同。须由唯一写者澄清并重新冻结报告/hash，不能据旧报告视为同一文件版本。 |
| `webui/core.py` | `B395CDDAA8CEEB11B30674A4A9E69F2D4BB7A678C0E6A1ED20B3BA017769B97C` | 与通知一致。 |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` | 与通知一致。 |
| `tests/test_review_orchestration_service.py` | 不存在 | 组长测试尚未落盘。 |
| `tests/test_daily_forecast_api_contract.py` | 不存在 | 组长测试尚未落盘。 |

core 中 `build_review_orchestration_service/run_daily_forecast/get_daily_forecast` 各只有一组当前定义；POST/GET route 已注册于 `webui/robyn_app.py`，处理函数分别为 `daily_forecast_create` 和 `daily_forecast_get`。本次静态观察未发现 worker2 旧接线观察里“重复定义/对象非 callable/调用旧方法名”的问题；该旧观察不应当作当前阻塞。

### 对组长测试准备稿的 O01–O11 审查

测试准备稿给出了正确的核心分组，但它还是测试计划，不是冻结测试：当前没有任何 P4a test module 可核对断言、fixture 与实际 handler 结果。以下列出冻结用例必须保留的具体断言，以避免仅测 helper 或误判覆盖。

| ID | 准备稿覆盖度 | 必须进入固定测试的实断言/fixture | 真实接线盲点 |
|---|---|---|---|
| O01 | 部分，描述 current 每次参数 | 注入记录型 fetcher；同一 `request_id` 至少调用两次真实 POST/core 入口，断言每次各收到 `period=daily, limit=500, force_refresh=True, purpose=current_review`，并验证预测重试保留首次 snapshot/generated_at。 | 只直接调用 service 可证参数；需至少一例从实际 Robyn POST handler 进入。mock `latest_refreshed` 不等于真实 provider 请求，不可据此写网络成功。 |
| O02 | 有失败条件，缺具体旧记录夹具 | repository 先放一条可读的旧快照；fetcher 返回 `(None,error)`，实际 POST 得 `503/success=false/data_status=unavailable/daily_forecast=null`，factor/P3/repo 写入 spy 均未被调用，旧快照不被当本次结果返回。另覆盖 payload unavailable/records missing 至少一类。 | 单测“服务没有 cache”不足以证明 API envelope 没把旧结果返回。 |
| O03 | 有 gate/status 核验 | P1 fixtures 分开构造 `analysis_allowed=false`、`gap_status=blocked_*` 与普通 provider 错误；断言 P1 `reason_codes/gap_status` 原样保留，provider `not_attempted` 不升格 `attempted`，API 503 而非 401。 | 不要只 mock Kline error 字符串；应用现有 P1 contract 真实 builder 的结构 fixture，或冻结等价 contract fixture。 |
| O04 | 有同输入要求 | 因子 spy 保存收到的 records 和 `input_contract`；P3 spy 取 `input_snapshot.records/input_contract`；断言对象内容完全相同、调用各一次、P3 收到原 P1 合同。current 合格与 historical 重建分别一例。 | 只断言两边 input_hash 相等过弱，可能遗漏 records/截止/合同字段不同。 |
| O05 | 有切片要求 | 历史 records 含 anchor 前、anchor 当日、anchor 后 actuals；spy P3 收到最后行正好 anchor，未来日期不在 records/hash/count，`actuals` 如果有也与预测输入分离。加入 anchor 缺失、非法日期/别名冲突 fixture 应结构化失败且不调用 P3。 | 不能只测私有 `_record_date`/slice helper；应由真实 `run_review` 和 POST 调用完成。 |
| O06 | 有 current/historical 状态分离要求 | 用同一交易记录的两种模式 fixture，断言 current purpose/current-review 和 prospective；historical display-history/reconstruction，历史失败原因/`provisional=null`/unknown adjustment 不被伪造为可预测。验证 `analysis_allowed` 不被改成 true。 | 不能只看最终 mode 字符串；捕获 P3 完整 input_contract 和 origin_mode。 |
| O07 | 有保存/重试/写失败 | success fixture 确认 `create_forecast` 入参是 P3 返回快照且 response 使用 repo 首次返回值；重试 changed generated_at 返回首次记录。失败 fixture 让 repo 抛错，断言 HTTP 503、`persistence.status=persistence_failed`、`success=false`，但 `data_status`/计算结果按实际保留且不宣称 saved。 | 需要让 POST route 实际跑 core 注入 seam，不能只调用 repo 或编排 service。 |
| O08 | 有 GET no-call 要求 | 建 committed snapshot + labels/events；实际 GET handler 回 200 且 body 含原快照/事件/标签。fetcher、factor、P3 predict、clock 全部设 fail-if-called/计数为0；同时核查列表与 snapshot 未被写。 | 仅测 `service.get_forecast` 不能验证 path param、route mapping、HTTP 404/400。 |
| O09 | 有状态码边界 | POST body 缺 code/request_id/非法 mode/unsupported model → 实际 handler 400；GET malformed ID 400、valid absent ID 404；P1/model/persist failure 503；保存成功才 200。对 body parse error 和 empty body 至少固定一例。 | 需从 `NATIVE_ROUTE_KEYS` 确认两路由存在，并调用注册的实际 `daily_forecast_create/daily_forecast_get` handler，核 Response.status_code 和 JSON body。 |
| O10 | 准备稿明确不得只用 helper，方向正确 | 一条实际集成路径：导入真实 `webui.core` 默认装配与 `webui.robyn_app` route registry；monkeypatch core 的 `STOCK_KLINE_SERVICE`/`RESULTS_DIR` 或经注入 seam提供 fetcher/service/repo/clock；构造最小 Robyn Request，调用真实 handler，解析 Response。至少覆盖 POST 成功/结构失败和 GET；断言 `NATIVE_ROUTE_KEYS` method+path 精确存在。 | 服务 helper 直调、手工调用 core 函数但绕过 route decorator，都不能证明 POST/GET 实际接线。若 Robyn Response 不可构造，先找到现有测试中的 Request/Response fixture复用，不要另写影子 handler。 |
| O11 | 有旧 Kline API 回归，尚无冻结 oracle | 用 before fixture 响应固定 `/api/stock-kline/:stock_code` handler 的 status、success/data schema、关键 records/source 字段；旧评分/推荐使用相同冻结输入经相同 `build_decision_assessment` 路径比较全部旧字段。再对比 P4 改后值不变。 | 只核 P1–P3 文件 hash 不能替代 core/Robyn 的旧响应与 legacy 结果回归；只核 route key 也不能证明 handler payload 未变。 |

### 一次性具体阻塞/待组长固定项

1. **服务 hash 未对齐。** 当前 `37797F64…` 与三处报告/通知候选 hash 均不一致。请 worker1 确认源码已冻结并同步唯一 hash；组长须把该 hash 放入测试 manifest 后才可称测试针对“最终稿”。
2. **测试源尚未落盘。** 两份规定的测试模块均 missing，不能对测试断言给通过结论。组长测试准备稿本身不能替代 O01–O11 的可执行断言、分母与真实 handler fixture。
3. **Robyn 实际 handler 构造方式未在准备稿冻结。** 需明确复用的 Request/Response test fixture，并让断言读取真实 handler 的 `status_code/body`；最低 route keys 为 `("POST", "/api/daily-forecast")` 与 `("GET", "/api/daily-forecast/:forecast_id")`。
4. **O01 provider 语义需维持三级。** fetcher调用、provider请求尝试、成功取数是不同事件；默认 `current_review` 会早期 fail-closed。测试需让响应分别保留 `fetcher_invoked`、`provider_request_state=not_attempted|unknown|attempted`，不能把 mock 的调用当成供应商证据。
5. **O11 要冻结两个既有行为 oracle。** 当前 P4a core 和 Robyn 是改动文件，故保护旧 P1–P3 hash 不能证明旧 Kline route/legacy assessment 不变；组长应从 baseline before 文件保存响应/旧评估 fixture 并在同一测试命令中比较。

本次只读范围：当前最终源码/实现报告哈希、P4A 测试准备稿、O01–O11 接线点。未改源码/测试，未运行测试/服务/联网。P4a 尚未验收；本独占报告的早先“尚无实现”状态已由本节更新；P4b 页面与 P5+仍未开始。

---

## P4a 固定测试源 O01–O11 定点复审（2026-10-27）

按最新委派重新核对冻结源码、两份测试文件、单 runner 计划及 guard。**此节以本轮磁盘内容为准**，没有运行测试。

### 当前哈希

| 文件 | SHA-256 |
|---|---|
| `tests/test_review_orchestration_service.py` | `29FDB84C7764A0903D275172F7B05EDCDBF302D9C6012A32AB4CC2885D812EE9` |
| `tests/test_daily_forecast_api_contract.py` | `42563EFA3811DC7CF841A97CFFFBC60F9A9DB36F30AA6EDA4414BE936CA17781` |
| `webui/services/review_orchestration_service.py` | `B1293C1195F41FB89F1985D90EB6DE00948E5B7576B2D9C4DB512DCA4F55EEFB` |
| `webui/core.py` | `B395CDDAA8CEEB11B30674A4A9E69F2D4BB7A678C0E6A1ED20B3BA017769B97C` |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` |
| `lab_tmp/p4_integration_20261027/p4_acceptance_guard.py` | `20D4DD261BBFD475D6C51D3D89D92B8982AB045F18FC5E3E9040566947C30007` |
| `lab_tmp/p4_integration_20261027/P4A_RUNNER_PLAN_LEADER_20261027.md` | `5998459254C64CF030F0A6E0A8FB1AAF75B3ABFC7EA113801EC9B5A8CBDDEFBB` |

实现哈希现与最终 worker1 实现报告/runner plan 相符。route key 注册后直接调用 `robyn_module.daily_forecast_create/daily_forecast_get`，并让 handler 经真实 `webui_core.run_daily_forecast/get_daily_forecast` 默认组装；按任务卡禁止启动常驻 server 的约束，这种真实 handler 调用可作为 O10 的 in-process 接线测试。它不等于真实 Robyn socket/dispatcher 测试，报告须保留该限制。

### 阻塞测试缺陷（应先修后再运行）

1. **API GET 成功断言 envelope 层级错误，确定失败。** `tests/test_daily_forecast_api_contract.py:154-157` 读取 `get_body["daily_forecast"]`；实际 `robyn_app.py:2188` 返回 `{success: true, data: result}`，而 `result` 的 `daily_forecast` 位于 `data` 下。修为 `get_body["data"]["daily_forecast"]["forecast_id"]`；也可补断言 `data.events/data.labels`，确认 append-only 历史被返回。
2. **非法 POST 测试替换 core 后跳过了待测验证，并将异常伪装成测试。** `tests/test_daily_forecast_api_contract.py:202-214` 将 `webui_core.run_daily_forecast` 替换为只执行 `calls.append("called")`、返回 `None` 的 lambda。实际 `daily_forecast_create` 在 `robyn_app.py:2155` 直接调用该函数，随后 `result.get` 会因 None 抛 `AttributeError`；这个 mock 不会由 route 产生 `ReviewRequestError`，所以无法得到预期 400。修订为保留真实 core/service 验证链，只注入计数型 fetcher（或者 wrap 原 run function），断言 HTTP 400 且 fetcher 调用 0；若只想单测 route 对 `ReviewRequestError` 的映射，再单列一个 mock 抛 `ReviewRequestError` 的测试，不把它算作真实参数校验接线。

### O01–O11 覆盖判断与具体补充

| ID | 当前断言判断 | 必要修订/边界 |
|---|---|---|
| O01 | 部分到位。service 测试 `:147-174` 验 force refresh 的 period/limit/purpose；`:177-200` 重复 request 两次仍 fetch 且 repo 首次时间不变。API 测试 `test_real_registered_post...:108-146` 从真实 POST handler 和 core 默认组装走通。 | 当前 service fixture 将 `range_coverage.latest_refreshed=True`，所以断言 provider_request_state=`attempted`（service test `:164`）只证明合成 P1 元数据到状态字段的映射，不证明真实供应商触达；测试报告需声明 no live provider evidence。核心 `force_refresh` 参数本身可证。 |
| O02 | service source failure 有用例 (`test_source_failure...:246-263`)，证明 factor/P3/repo 不调用、forecast null；但 repo fixture 没有预置旧快照。API 层没有源失败用例。 | 在 `_Repo` 预置旧快照并断言失败结果不返回它且不改 repo；API 加一条真实 POST handler 的 fetch failure/ unavailable payload 503，确保 envelope `data.daily_forecast=null` 与具体 reason。 |
| O03 | service P1 gate 测试 `:223-243` 有 gap/reason；API 503 用例 `:164-195` 有 gate_blocked/not_attempted，但没有断言 gap/reason 透传。 | API 用例补 `body["data"]["gap_status"]`、`data.reason_codes` 和 `error.reason_codes` 的稳定断言，确认不误报 401。 |
| O04 | `:147-174` 捕获 factor 输入和 P3 input，比较 records/contract 内容完全相同，断言两方一次；足以覆盖当前快照接线。 | 当前已覆盖；可加 `is` identity 断言作为实现细节增强，但不必作为合同硬条件。历史输入使用 O05 的切片断言单独负责。 |
| O05 | `:265-284` 真实 `run_review` 路径含未来行，检查严格切片、重建 count/hash/as_of；`:286-306` 坏日期与 anchor 缺失阻断 P3。 | 覆盖充分；保持 P3 spy 只收服务输入，不把 actuals 并入 identity。 |
| O06 | current/historical 与 exchange unknown 已测；但 `_payload` 默认总是 `provisional=False`、`price_adjustment=qfq`（service fixture `:44-62`；API fixture `:35-64`），没有 provisional unknown/true 或 unknown adjustment fixture。 | 补参数化 unknown/provisional/adjustment 输入，断言 P1/P3 明确不可用且原字段/理由保留；不能填 `false/qfq` 或提升资格。当前“exchange unknown”不能代替这些输入状态门。 |
| O07 | service fake repo 对重复的 `setdefault` 和生成时间有断言 (`:177-220`)；service 层写失败也断言 `persistence_failed` 和未成功 (`:204-220`)。API success 是一次保存。 | API route 未测保存失败如何映射 503，也未验证重复 POST 的首次 repo 快照响应。增加实际 handler POST 两次和 repo create 抛错两例；检查 `success=false`、HTTP 503、`gate_state/persistence.status=persistence_failed`，保留计算的 `data_status`，不能称 saved。 |
| O08 | service `get_is_read_only...:337-353` 验 fetch/factor 未调用，但没断言 `_Forecast.calls==[]` 或 clock 未调用。API happy path POST 后 GET 检查 fetch 列表不增加 (`api test :148-161`)，覆盖了路由只读行情侧；预测/因子计数未从实际 handler 跟踪。 | service 用计数/raising clock 并断言 forecast/factor/fetch 均 0；API 如能注入 getter repo spy，至少在 GET 测试确认没有 run_daily_forecast/stock fetch/model/factor 侧效应，只调用存储 get/list。 |
| O09 | 真实 POST 400/GET 400/404 路由覆盖存在；但上述非法 POST mock 会破坏验证路径且确定失败。未测 model result unavailable 503、fetch失败 503、persistence失败 503；P1 gate 有一条 503。 | 先按阻塞项2修正。再补至少一条合法请求但 P3 unavailable 的 503，以及 O07 persistence 503；当前 API contract 不足以证明全部 structured failure 分类。 |
| O10 | API 测试 `:108-161,217-245` 导入真正 `robyn_app`、检查 `NATIVE_ROUTE_KEYS`、调用实际 handler，并走 core 默认装配；符合无需 server 的本地接线测试，不是孤立 helper。 | 通过限度是 handler+core seam；报告不要称真实 HTTP dispatcher/socket。需修正 GET JSON 层级并确保 fixture import/core default path 在 runner 下有效。 |
| O11 | 仅验证旧 stock-kline handler 的 status/body/route key (`api test :217-245`)；旧评分/风险/推荐字段无处理前后冻结比较。 | 当前只覆盖 O11 一半。依据 frozen before 与同一 P1/P2 evidence fixture，补旧 `build_decision_assessment`/legacy assessment/score-risk-recommendation 字段比较；若 P4 根本未改其实现，仍需实际调用既有 core path 验证不变，不能只靠文件 hash 或 route schema 代替。 |

### 组长 runner/guard 静态备注

- runner plan 有单一命令、PYTHONPATH 包含 P4lab、临时 `KRONOS_*` 目录、清理 `SSLKEYLOGFILE`、测试/guard hash 复核和 P1–P3 hash 检查，未发现需要并行或外部服务的命令。
- guard 脚本路径是 `p4_acceptance_guard.py`，plan 以 `PYTHONPATH` 将 lab 加入并 `-p p4_acceptance_guard` 加载；静态上命名可解析。
- guard 文件头 1–5 行仍写着 `p3_acceptance_guard`、P3 lab、P3b repo 禁止 import，与文件实际 P4 root 检查和 P4 tests 写临时 P3 repository 的用途不一致。建议只修说明，或在验收报告明确它是历史注释；当前代码未见按 module import 禁止 P3 repo 的实际拦截逻辑。此项为文档清理，不替代上述测试阻塞。

### 复审结论

真实 handler/core 接线用例方向成立，但两处会确定失败的断言/fixture 阻塞当前固定测试：GET envelope 层级错；invalid POST mock 把核心验证替换掉。另 O02/O03/O06/O07/O08/O09/O11 有上述明确缺口。测试修订并重新冻结 hash 后，应再做一次只读复核；本轮未改源码/测试、未运行测试/服务。P4a 尚未验收，不进入 P4b/P5+。

## P4a 最新哈希复核与缺口更新（2026-10-27）

按用户指定的当前 P4 隔离工作区重新读取 service 与两份测试，并重算完整 SHA-256。以下是本次实际复核对象；上方 2026-10-27 定点复审记录的旧 service/test hashes 及其 GET/非法 POST 缺陷判断已过时，以本节为准。本轮只读源码/测试并更新本报告，没有改源码或测试，也没有运行测试。

| 文件 | 当前 SHA-256 |
|---|---|
| `webui/services/review_orchestration_service.py` | `2AC439D17D37CF5AB1B1CA6D875926E1DC379F2041AA487CF08A5B8D8797F478` |
| `tests/test_review_orchestration_service.py` | `672E5157D7CBAE8C31E7A2D81CC847C87937161A4DA684EF0BBDC28EE9B3E8B1` |
| `tests/test_daily_forecast_api_contract.py` | `76796C8C3D335AE594AB2751F1E3981024378DA92D0A1CC5232E17AA785FBE83` |

### O01–O11 当前静态结论

| ID | 最新检查 | 最小必要补充 |
|---|---|---|
| O01 | service 对 current 强制 `force_refresh=True`、同 request 重复 fetch/首份快照时间有断言；API 成功请求走真实 handler。`provider_request_state=attempted` 仍来自 synthetic payload 的 `latest_refreshed=True`，不是供应商真实触达证据。 | 不需增加离线功能断言；验收文字必须注明没有 live provider 证据。 |
| O02 | source failure 用例确认不跑 factors/P3、不写 repo且返回 null，但未先在 repo 放入旧 snapshot，故没有直接证明“失败不返回旧结论”；API 缺真实 route 的 source failure 503 用例。 | 给 service 用例的 repo 预置旧快照，断言失败 response 不含旧结论且 repo 不变；再加真实 POST fetch failure/unavailable 503，断言 `data.daily_forecast=null`、具体 reason 保留。 |
| O03 | P1 service gate 有 `gap_status/reason_codes` 断言；真实 API 503 用例只断 `gate_blocked/not_attempted`，未验证 reason 与 gap 透传。 | 在 API 用例断言 `data.gap_status`、`data.reason_codes` 与 `error.reason_codes`。 |
| O04 | factor calculator 与 P3 使用同一 records 和 input contract 的内容断言仍在。 | 无新增必需项。 |
| O05 | historical 用例仍检查严格 anchor 切片、重算 hash/count/as-of，并验证坏日期/缺 anchor 在预测前拒绝。 | 无新增必需项。 |
| O06 | `_payload` fixture 仍固定 `provisional=False` 与 `price_adjustment=qfq`；没有 unknown/provisional 及 unknown adjustment 的输入状态用例。exchange unknown 不能替代这些状态。 | 参数化 `provisional=True/unknown` 与 adjustment unknown，断言状态/理由原样保留且不生成 P3 forecast；禁止默认填成 false/qfq 后通过门。 |
| O07 | service 已覆盖 repository 写失败和相同 request 重试；但 API 只覆盖一次成功保存，没有 route 层 persistence failure 映射，也没有实际 POST 重试后首次快照保持的断言。 | 加真实 handler 的 repo 写失败 503（`success=false`、`persistence_failed`、不可声称 saved）；加同 request API 重 POST，验证响应/仓储仍以首次 snapshot 为准。 |
| O08 | service GET 断言 fetch/factors calls 为空，但没有断言 `_Forecast.calls` 为空或 clock 未调用。API GET 在 POST 后只验证 fetch 列表没增长，未跟踪 factor/P3/clock。 | 对 service GET 的 forecast 与 clock 注入 fail-if-called/count spy；API GET 用可观测的 getter repo seam/spy，断言只读存储读取且没有 fetch/factor/P3/clock 副作用。 |
| O09 | API GET envelope 已修为 `get_body["data"]["daily_forecast"]`；非法 POST 已保留真实 core/service 验证链，只替换 fetcher，并断言 400、fetcher 0 次。这两项旧阻塞已修复。仍缺 source failure、P3/model unavailable 和 persistence failure 的结构化 API 503 覆盖。 | 保留现有修复；补上述三类真实合法请求失败边界，确认 reason/status/envelope 分类。 |
| O10 | API contract 导入真实 `robyn_app`、核对 `NATIVE_ROUTE_KEYS` 并调用真实 POST/GET handler 和 core 默认装配；作为 in-process handler 接线覆盖成立。 | 结论限于 handler/core，不宣称 Robyn socket/dispatcher 实测。 |
| O11 | 旧 `/api/stock-kline` route 的 status/body/key 有回归断言；legacy assessment/score/risk/recommendation 没有冻结前后 oracle 比较。 | 用固定 P1/P2 evidence fixture 调用现有 legacy assessment/core path，对旧评分、风险、推荐字段做 before/after 精确比较；不能只以源码 hash 或 stock-kline schema 代替行为 oracle。 |

另有一处确定的断言质量问题：`tests/test_review_orchestration_service.py:348` 搜索 `snapshot.json`，而真实 `DailyForecastRepository` 写的是 `snapshot.jsonl`（`data_store/daily_forecast_repo.py:400`）。该检查会空集合通过，不能证明没有 snapshot 落盘。将 glob 改为 `snapshot.jsonl`，或直接断言 repository 的 forecast directory 不存在对应记录。

**复核结论：** 旧报告指出的 GET envelope 与 invalid POST 两个确定缺陷在当前测试中已修复；O01/O04/O05/O10 的核心合同已有静态覆盖。剩余必须补齐的是 O02/O03/O06/O07/O08/O09/O11 表中的最小项，以及 `snapshot.jsonl` vacuous assertion。以上只说明测试源的静态覆盖情况，不是测试通过结论；P4a 尚未验收，不进入 P4b/P5+。

## P4a 组长最新冻结测试增量复核（2026-10-27）

按最新指定 hash 对两份测试逐段只读复核，仅检查上一节列出的 O02/O03/O06/O07/O08/O09/O11 缺口与 `snapshot.jsonl` 正负控制。当前实际 hash 与委派值完全相符；没有改源码/测试，也没有运行测试。

| 文件 | 复核时 SHA-256 |
|---|---|
| `tests/test_review_orchestration_service.py` | `62A5784164D6F345E235A6BBA6951993C75B895377D8BC0C147B0E76318C1A26` |
| `tests/test_daily_forecast_api_contract.py` | `3207880119760B7E97AC60E8A9AC61E6490CCF26B10A9AEFECBAE7641EB310D0` |

### 指定缺口的闭环状态

| 项 | 结果 | 证据与剩余限制 |
|---|---|---|
| O02 旧结论/source failure | 已补齐静态断言 | Service `test_source_failure...` 的 `tests/test_review_orchestration_service.py:246-268` 先在 fake repo 放入旧 snapshot，失败结果为 null、不返回旧 id，repo 原记录保持不变且未写新结果。API `test_real_post_fetch_failure...` 的 `tests/test_daily_forecast_api_contract.py:225-258` 先走真实 handler 成功保存，读取真实 `snapshot.jsonl` 并核验旧 forecast id，再切换 fetch failure；503 的 data/error 都保留具体 source reason、forecast 为 null，文件集合不变。正控制在负控制之前，检查路径和文件名正确。 |
| O03 P1 原因/缺口透传 | 已补齐静态断言 | `tests/test_daily_forecast_api_contract.py:189-222` 的实际 POST handler P1 gate 503 断言 `data.gap_status`、`data.reason_codes`、`error.reason_codes` 均保留 `unknown_expected_timeline`，并断言 provider 未请求。 |
| O06 provisional/复权未知 | 部分补齐 | API 参数化用例 `tests/test_daily_forecast_api_contract.py:261-285` 覆盖 `provisional=True` 与 `price_adjustment="unknown"`，断言 503、不可用预测、原输入值和 reason 保留。仍缺 `provisional=None`/unknown 缺值场景；若验收要求“未知/缺失 provisional 绝不能默认 false”，需增加该参数化样例及对应 fail-closed 断言。 |
| O07 persistence failure/retry | 部分补齐 | service 级写失败与重复请求首份快照断言仍在；API `tests/test_daily_forecast_api_contract.py:288-352` 覆盖重复 POST 重用 id、真实仓储 `create_forecast` 失败映射 503/persistence_failed、不声称 saved，并恢复写入后重试成功且同 id、仅一份 jsonl。失败分支的 `snapshot.jsonl` 阴性扫描发生在该用例的成功重试之前；该用例里没有“先成功写入正控制，再触发 persistence 失败”的顺序。source failure 的 O02 用例已具备先正后负。若要求所有落盘负控制都先建立正控制，需将可写正控制置于 persistence monkeypatch 之前，并在失败后仍检查文件集合未变。 |
| O08 GET 只读/无副作用 | 已补齐静态断言 | service `tests/test_review_orchestration_service.py:383-404` 现在同时检查 fetch/factor、P3 forecast calls、clock calls 均为空。API 成功 POST→GET 用例 `tests/test_daily_forecast_api_contract.py:147-186` 让真实 GET handler 经 core 调用时注入 fail-if-called 的 fetch/P3/clock/factor，并检查 `side_effects==[]`、`snapshot.jsonl` bytes 不变和 fetch 列表不变；覆盖达到 handler/core in-process 范围，不是 Robyn socket/dispatcher。 |
| O09 结构化失败与输入状态 | 部分补齐 | 当前具备实际 handler 的 P1 gate 503、source failure 503、provisional/adjustment not-applicable 503、persistence 503，以及 invalid POST 400/GET 400/404。仍未找到模拟 P3 返回 `data_status=unavailable`/`model_input_not_applicable` 后由真实 API handler 映射 503 的用例；现有 `provisional=True` 与 unknown adjustment 在进入 P3 前就被 gate 阻断，不能替代该 API 边界。 |
| O11 legacy oracle | 已补齐静态行为 oracle | `tests/test_daily_forecast_api_contract.py:406-457` 先核 `analysis/decision_framework.py` 匹配冻结 P1–P3 manifest hash，再以固定输入直接调用旧 `build_decision_assessment`，对 framework/version、validation/type、score、risk/band/factors、status/disclaimer 做精确期望值比较。它是函数级 legacy 行为 oracle；不额外证明整个旧 UI/API 端到端输出不变。 |
| `snapshot.jsonl` 阴性控制阳性控制 | O02 通过；O06 identity test 通过；O07 persistence failure 前置正控制缺失 | Service 真实仓储测试 `tests/test_review_orchestration_service.py:330-364` 明确先成功并确认恰有一个 `snapshot.jsonl`，再触发缺 exchange gate，核对文件清单不变且文件不含失败 request id。API source failure 用例同样先真实保存并核对 jsonl 内容，再测失败且文件清单不变。O07 写入失败测试使用正确文件名并做失败后恢复写入正控制，但顺序是负后正。 |

**增量结论：** 上次指出的 O02、O03、O08、O11 及 `snapshot.jsonl` 核查问题已按相应层级补上；O06 还缺 `provisional=None`/unknown；O07 可选的“写失败前成功落盘正控制”顺序尚未满足（若接受 O02 同文件/夹具阳性控制并适用于失败路径，则此项可视为闭环）；O09 仍缺 P3 返回 unavailable 的实际 route 503 用例。当前不能把静态覆盖等同于测试通过：执行策略拒绝 runner，pytest 未启动，P4a 未验收。建议最小剩余项仅为 O06 unknown provisional、O09 P3 unavailable API 映射；若采用每个负控制各自先正后负的严格要求，再将 O07 persistence test 调整为先正后负。P4b/P5+ 不开放。

## P4a 三项新增冻结测试最终定点复核（2026-10-27）

按组长给出的新 SHA-256 复核 O06 (`provisional=None/unknown`)、O09 (真实 POST handler 的 P3 unavailable→503)、O07 (持久化失败前成功落盘正控制)，并检查缺 exchange 的 unavailable 响应结构。hash 与组长输入完全一致。本轮仅静态检查测试源码并更新本报告；未改源码/测试、未运行 pytest。

| 文件 | 当前 SHA-256 |
|---|---|
| `tests/test_review_orchestration_service.py` | `F2B9C340B1DD9888D3CF37B72695059AED7A58E9E9D624B4D380939C2B876139` |
| `tests/test_daily_forecast_api_contract.py` | `F01617C2F2521C1AD165EEDC31191D6E557A03E1C40F760F8832F5B1C809F18C` |

### 定点结果

| 项 | 结果 | 静态证据/边界 |
|---|---|---|
| O06 `provisional=None` | 已补 service/orchestration 用例 | `tests/test_review_orchestration_service.py:393-411` 用 `_payload(provisional=None)`，断言 input_ref 保留 None、P1 reason 含 `bar_completion_unknown`，行情事实仍可复核但结果 `data_status=unavailable`/`gate_state=model_not_applicable`。该用例用 `_Forecast(unavailable=True)` 模拟 P3 unavailable，并断言 P3 被调用；它覆盖编排层在未知状态下不返回可用预测，但不单独验证真实 `DailyForecastService` 拒绝该快照，也没有 HTTP route 的 `provisional=None` 断言。API 用例仍对 `provisional=True` 做真实 handler gate，`tests/test_daily_forecast_api_contract.py:261-285`。若验收条款要求 P3 本体合同与 route 的 None 状态一并验证，仍需一条 real-P3/route 用例；若 O06 只要求 service orchestration 保留未知状态并产出 unavailable，则本项可视为覆盖。 |
| O09 P3 unavailable → 503 | 已补实际 handler 覆盖 | `tests/test_daily_forecast_api_contract.py:288-338` 直接调用真实 `daily_forecast_create`，在有效 P1 输入下让 `DailyForecastService.predict` 返回 `data_status=unavailable` 和 synthetic reason；断言 HTTP 503、`success=false`、error code/gate `model_not_applicable`、reason 透传、返回 snapshot 保持 unavailable，且此业务 unavailable snapshot 按当前实现成功持久化。它验证的是注册 handler 函数与 core/service 接线的 in-process 路径，不是 Robyn socket/dispatcher。 |
| O07 jsonl 正控制先于 persistence failure | 已补齐 | `tests/test_daily_forecast_api_contract.py:361-423` 先在同一隔离 RESULTS_DIR 通过真实 API 保存 positive control，确认单个 `snapshot.jsonl`、读取其中 forecast id 并核对响应，保存文件 bytes；之后才 monkeypatch `create_forecast` 抛错。失败响应 503/`persistence_failed`/未 saved；jsonl 文件列表与 positive bytes 均保持不变。恢复写入后重试成功，同 forecast id，文件数为两个且旧文件 bytes 未变。顺序、真实文件名、文件数量和存量内容阴性断言均正确。 |
| 缺 exchange 的结构化 unavailable 响应 | service 层合同断言已补，API 层缺 route case | `tests/test_review_orchestration_service.py:314-335` 及真实 P3 repo 用例 `:338-390` 断言 exchange 缺失为 `identity_validation=unknown`、top-level 失败且 `gate_state=model_not_applicable`；`daily_forecast` 是结构化 `data_status=unavailable` 对象，`forecast_id=None`、reason=`identity_unconfirmed`、3 个 horizon/target dates 均 unconfirmed/null，point return/price 全为 null；真实 P3 spy 不调用，仓储 `snapshot.jsonl` 清单不增长。符合 structured-unavailable 与不伪造数值的合同。当前没有通过 Robyn POST handler 验证“请求缺 exchange”时 HTTP 503 envelope 和同一 nested unavailable body；需要 route-level 验收时仍可增加，但现有 service 合同覆盖已经明确。 |

**结论：** 组长本轮要求的三项新增断言均已静态补齐，且 O07 满足“正控制先、失败负控制后”，直接检查真实 `snapshot.jsonl` 的数量和已有文件内容。缺 exchange 的 service 响应断言符合结构化 unavailable 合同；唯一边界是尚未经 API handler 做缺 exchange 的同构 envelope 断言。测试 hash 已复核，测试是否通过仍未知；没有运行 pytest，P4a 仍未验收，P4b/P5+ 仍关闭。

## P4a 冻结版后续 hash 漂移与缺 exchange 合同补充（2026-10-27）

完成上一节后再次读取磁盘时，API 测试文件 SHA 从指定复核版本 `F01617C2F2521C1AD165EEDC31191D6E557A03E1C40F760F8832F5B1C809F18C` 先变为 `DC43F2B2FF24B515C6E59109CAC2C25E17F178252CFED033A45B61F639885182`，随后本报告落笔前再次变为当前可见的 `CAC7F3B9E4B1E2E8A6514A40D8EDD41168E92AA092D30BC7105C21B55701210E`（最后文件时间 12:49:41）；service 测试仍为 `F2B9C340B1DD9888D3CF37B72695059AED7A58E9E9D624B4D380939C2B876139`。复读目标 O06/O07/O09 片段，未见这些定点断言被撤回或改变；API 文件还出现空体/非法 JSON 测试，此新增范围不在本次 O06/O07/O09 定点复核内。为防止把指定冻结 hash 误报成当前磁盘 hash，本节明确记录目标版本与观察到的后续版本区别。

缺 exchange 的结构化 unavailable 核心断言位于 service tests，而不是 API handler：`tests/test_review_orchestration_service.py:314-335,338-390` 对 top-level `model_not_applicable`、nested forecast `data_status=unavailable`、`forecast_id=None`、`identity_unconfirmed`、未知 target dates 和空 point values 均有断言；真实 P3 repo 路径还证明不调用 P3、`snapshot.jsonl` 不增加。该结构满足 unavailable 合同，不将无交易所解释为 401/非法请求，也不伪造收益点值。若验收另要求 HTTP wire envelope 层验证，当前两份测试未见缺 exchange POST API 用例；这属于 route 层补充，不影响 service-level 响应合同已经有结构化断言的判断。

## P4a 脱敏修复与异常原因码增量复核（2026-10-27）

按指定 SHA 对冻结 service 和两份测试做只读定点复核，范围限于 fetch error redaction/白名单、受控失败码、`factor_calculation_failed` 及关联 API 负向断言，并复看 O08 非空事件/标签 GET roundtrip。开始时三份 SHA 与指定值均匹配；未改代码/测试，也未运行 pytest。

| 文件 | SHA-256 |
|---|---|
| `webui/services/review_orchestration_service.py` | `787C938F424BD9F014149545BE200299AF8A363561DC8FC99827AE8D0D5A70D6` |
| `tests/test_review_orchestration_service.py` | `3419135911ACAE944B24536DBCA34A44359AF427252DDC0E22A9EEA50C6D0A23` |
| `tests/test_daily_forecast_api_contract.py` | `8A7AC33A54225D1B674AD598F84E12C934CAEC162D7D6AA383BC9A1ED6905148` |

### 定点结果

| 检查点 | 结果 | 证据与限制 |
|---|---|---|
| Free text、异常消息、未知 `error_code/state` 脱敏 | 通过静态检查 | `review_orchestration_service.py:195-209` 仅接受 `_SAFE_FETCH_ERROR_CODES` 精确小写匹配；其它字符串/异常对象一律归一为 `kline_fetch_failed`，不返回异常 `str()`。API 负向例 `test_real_post_fetch_failure_redacts_unknown_provider_details` 在 `test_daily_forecast_api_contract.py:351-385` 同时塞入含本地路径/token sentinel 的异常 message、未知 error_code、未知 state，断言 503 仅给 `fetch_failed/kline_fetch_failed`，完整 path、secret sentinel、provider_error 前缀和旧 timeout 字串均不出现在 JSON 响应。 |
| `synthetic_source_timeout` 旧 fixture 预期 | 通过静态检查 | service test `test_review_orchestration_service.py:246-268` 与 API test `test_daily_forecast_api_contract.py:297-330` 输入旧 synthetic 字符串，当前都断言固定 `kline_fetch_failed`；API 的负向用例还断言先有旧 snapshot 正控制，失败后 `snapshot.jsonl` 集合不变。 |
| 受控白名单 `kline_payload_unavailable` 正向保留 | **需最小测试修订** | service 白名单常量/normalizer 本身静态看起来正确；但 API 测试 `test_daily_forecast_api_contract.py:333-348` 名称声称保留可信码，实际 fake 返回 `(None, None)`。实现会由 `analyze()` 的 fallback 默认生成 `kline_payload_unavailable`，因此此断言没有把该码作为传入 error/error_code 值送入 `_reason_text`，无法证明白名单接受路径。最小修订：让 fake 返回 `(None, "kline_payload_unavailable")`，或返回 `error_code="kline_payload_unavailable"` 的轻量错误对象，再保留 `data/error.reason_codes` 精确断言。无需改服务实现。 |
| factor calculation 异常 | 通过静态检查 | service `review_orchestration_service.py:357-376,462-465` 捕获 factor 异常，只记录固定 `factor_calculation_failed`，并在 gate 判定中优先于普通 admitted；API case `test_daily_forecast_api_contract.py:466-519` 断言真实 POST handler HTTP 503、error/gate 固定码、行情 input_ref 保留、无预测/quant evidence、异常文本不回显且 P3/repository 均不调用。 |
| O08 GET 事件/标签 roundtrip | 通过静态检查 | `test_daily_forecast_api_contract.py:172-258` 从真实仓储读 committed snapshot，追加一条 status event 和 mature label，再调用真实 GET handler；逐项确认原快照、对应事件/标签和 actual_return 返回，GET 未调用 fetch/P3/clock/factor，且 snapshot bytes 不变。 |

**结论：** 脱敏行为及负向 sentinel 检查、固定 factor 异常映射、O08 roundtrip、timeout fixture 改为固定码均有静态覆盖；唯一发现的最小修订是让 `kline_payload_unavailable` 正向测试真实传入白名单码，而不是验证默认 fallback。通过修订并重新冻结测试 hash 后，应复核该单点；本轮不将静态检查表述为测试通过。

本报告写入后再次只读复查发现 API 测试文件继续变化：SHA-256 当前为 `914B65068AEBA2731E1F9F8F7CE36177A7AA7DC0D3D80C04C85EE2FAA8E7547F`，而本轮委派冻结值 `8A7AC33A...` 在开始时匹配。重新读取 `test_real_post_keeps_a_trusted_fetch_reason_code`，仍为 `(None, None)` fallback 输入，故上列唯一最小修订仍然成立；本报告不推断其它并发新增内容的验收状态。

## P4a 最终候选复核：trusted 正向输入与 label 时点（2026-10-27）

按最新委派再次检查当前最终候选哈希 `tests/test_daily_forecast_api_contract.py`=`914B65068AEBA2731E1F9F8F7CE36177A7AA7DC0D3D80C04C85EE2FAA8E7547F`、service tests=`3419135911ACAE944B24536DBCA34A44359AF427252DDC0E22A9EEA50C6D0A23`、service=`787C938F424BD9F014149545BE200299AF8A363561DC8FC99827AE8D0D5A70D6`。三者与当前文件 SHA 相符；API 候选 SHA 与上一轮实测 `914B650...` 完全相同，所以 leader 所述“已修正”尚未体现在此冻结候选内容。

| 核对点 | 结果 | 证据 |
|---|---|---|
| trusted `kline_payload_unavailable` 正向码输入 | **未满足** | API test `tests/test_daily_forecast_api_contract.py:336-351` 的 `get_payload` 仍返回 `(None, None)`，断言结果来自服务缺少 fetch error 时的默认 fallback，不是白名单接受路径。最小修订仍是传 `(None, "kline_payload_unavailable")` 或 error_code 属性为该值的对象，并保留响应断言。 |
| 旧 `synthetic_source_timeout` fixture 预期 | 满足 | service test `tests/test_review_orchestration_service.py:252,262` 与 API test `tests/test_daily_forecast_api_contract.py:316,329-330` 均以旧 fixture 输入但断言 `kline_fetch_failed`。 |
| GET label observed/recorded 晚于 target close 16:05 | **未满足** | `tests/test_daily_forecast_api_contract.py:188-201` 用目标日期构造 `label_observed_at = target_date + 16:05:00+08:00`，并将同一时刻赋给 `source.observed_at` 与顶层 `recorded_at`。因此两个时点等于目标日 16:05 收盘，不满足“晚于”的严格条件。最小修订为令两者均晚于该时刻（例如 16:06/16:10），仍保持 label target_date 与目标交易日一致。 |

**结论：** timeout fixture 正确固定为 `kline_fetch_failed`；另两项仍需最小测试修订：trusted 白名单正向用例的输入必须实际带 `kline_payload_unavailable`，label observed/recorded 时间必须严格晚于目标日 16:05。未改代码或测试，未运行测试；以上是静态复核，不代表通过。

## P4a malformed fetcher return 合同断言草案（2026-10-27）

按 Worker2 报告提示静态核对 `_fetch` 的 malformed return 分支及 POST 外层映射。当前 service SHA `787C938F424BD9F014149545BE200299AF8A363561DC8FC99827AE8D0D5A70D6`、API test SHA `914B65068AEBA2731E1F9F8F7CE36177A7AA7DC0D3D80C04C85EE2FAA8E7547F` 与本次读取一致；未改源码/测试、未运行测试。

- `webui/services/review_orchestration_service.py:179-193` 要求 fetcher 返回二元 tuple。非 tuple 或 tuple 长度不为 2 都映射成内部错误 `kline_fetcher_return_contract_invalid`；在 `:196-209` 该码属于安全白名单，会被原样保留。
- 由于 malformed return 被 `_fetch` 改写为 `(None, "kline_fetcher_return_contract_invalid")`，`run_review` 的 `:236-251` unavailable 快速路径会保留该原因码；gate 为 `fetch_failed`，`success=false` 且无 forecast/persistence。
- 真实 `POST /api/daily-forecast` handler `webui/robyn_app.py:2150-2168` 将该失败映射为 HTTP 503、顶层 `error.code="fetch_failed"`，并把 `reason_codes` 同时放在 `data` 与 `error` 中。

建议 API 合同测试采用最小参数化 fixture，分别覆盖非 tuple 和 tuple 长度错：

```python
@pytest.mark.parametrize("bad_return", [
    {"payload": _payload()},
    (_payload(),),
])
def test_real_post_maps_malformed_fetcher_return_to_structured_503(
    robyn_module, monkeypatch, bad_return,
):
    monkeypatch.setattr(
        robyn_module.webui_core,
        "STOCK_KLINE_SERVICE",
        SimpleNamespace(get_payload=lambda *_a, **_k: bad_return),
    )
    response = robyn_module.daily_forecast_create(_request(
        {"code": CODE, "exchange": "SSE", "request_id": "bad-fetch-contract",
         "mode": "current", "model_id": "zero-return-b0-v1"},
        path="/api/daily-forecast",
    ))
    body = _response_json(response)
    assert response.status_code == 503
    assert body["success"] is False
    assert body["error"]["code"] == "fetch_failed"
    assert body["error"]["reason_codes"] == ["kline_fetcher_return_contract_invalid"]
    assert body["data"]["reason_codes"] == ["kline_fetcher_return_contract_invalid"]
    assert body["data"]["daily_forecast"] is None
    assert body["data"]["persistence"]["status"] == "not_attempted"
```

这是一条补入组长唯一 API 测试文件的最小草案，覆盖两种 malformed 形状和 POST envelope；是否执行/通过仍须由组长在修订后冻结并运行 runner 确认。

## P4a API 三项最终候选复核（2026-10-27）

按最新冻结候选只读复核 `tests/test_daily_forecast_api_contract.py`。开始时磁盘 SHA 与委派值完全一致：`92351139051F8C7E88A4AF16CE357CEE0F99CF4CEC56C57907B48838FE6F2195`。不改测试/源码、不运行测试。

| 项 | 结果 | 证据 |
|---|---|---|
| trusted fetch 正向码 | 通过 | `tests/test_daily_forecast_api_contract.py:336-351` 的 fake 现在实际返回 `(None, "kline_payload_unavailable")`；真实 handler 响应断言 HTTP 503、`fetch_failed`，`error.reason_codes` 与 `data.reason_codes` 精确保留白名单码，不再只是 `(None, None)` fallback。 |
| target date 收盘后 label 时间 | 通过 | `tests/test_daily_forecast_api_contract.py:188-207` 用目标日期 `16:10:00+08:00` 生成 `label_observed_at`，并同时赋给 source `observed_at` 与顶层 `recorded_at`，严格晚于 16:05 收盘。 |
| malformed fetcher return 两种 shape | 大部分通过，缺一条调用级断言 | `tests/test_daily_forecast_api_contract.py:354-378` 参数化非 tuple dict 与长度 1 tuple，调用真实 `daily_forecast_create`，断言 503、`fetch_failed`、reason 为 `kline_fetcher_return_contract_invalid`、`daily_forecast=None`、persistence `not_attempted`，并断言 RESULTS_DIR 下没有 `snapshot.jsonl`。这证明没有 forecast 结果和没有持久化文件；但用例没有 spy/raise 断言 `DailyForecastService.predict` 未被调用，因此若“无预测”要求证明没有尝试调用 P3，最小补充是给 predict 加 fail-if-called/计数 spy 并断言 0 次。按 service 的 `_fetch` 早退实现，静态控制流在 malformed return 后直接返回，没有进入 P3 分支；该路径理由码与 service 的安全白名单一致。 |
| 旧 timeout fixture | 通过 | service test `tests/test_review_orchestration_service.py:252,262` 与 API test `tests/test_daily_forecast_api_contract.py:316,328-330` 保留 `synthetic_source_timeout` 输入，但都断言外显码固定为 `kline_fetch_failed`。 |

**结论：** trusted 白名单输入、16:10 label 时点、timeout 脱敏映射均已落实；malformed return 两种形状的 HTTP/status/reason/no-output/no-file 断言均已落实。唯一可选的严谨性补充是为 malformed API 用例断言 P3 `predict` 调用次数为零。以上均为静态复核，未运行测试；不代表 pytest 通过。

## P4a runner 隔离合同只读复核（2026-10-27）

依照本轮授权，仅检查最新 runner plan、guard、pytest fixtures 与 API 测试的静态内容；未运行测试，未改 runner/测试/源码，只更新本报告。

| 核对项 | 结果 | 证据与限制 |
|---|---|---|
| 唯一 runner 与串行执行 | 满足静态计划 | `P4A_RUNNER_PLAN_LEADER_20261027.md` 将范围固定为两份测试文件，只有一条 pytest 调用，没启用 xdist/`-n`，标题明确“不得并行”；单 pytest 进程按默认顺序执行。计划本身不是实跑证据。 |
| 临时结果与配置路径 | 满足计划，guard fail-closed | 命令把 basetemp 及 KRONOS_USER/CONFIG/DATA/RESULTS/LOGS/MODELS、APPDATA、LOCALAPPDATA、TEMP/TMP 指向 `lab_tmp/p4_integration_20261027`；`p4_acceptance_guard.py` 对 lab 外 Python 写入和 lab 外 sqlite3.connect 拒绝并计数。`tests/conftest.py` 的隔离 fixture 会清除部分 KRONOS 路径变量，留下 KRONOS_USER_DIR 供运行时回落；若代码尝试写到 lab 外，审计钩子应拒绝。 |
| 合成数据与外部服务 | 满足静态计划 | API fixture 来源为 `_records()`/`_payload()` 生成的合成 K 线、固定日历，`robyn_module` 设置 tmp_path 用户目录并直接导入/调用 handler；计划明确不启动 Robyn server，不接真实供应商、AI 模型或日历。两份目标测试范围内没有发现要求访问外部服务的 fixture。 |
| Token 与网络/进程 | 满足静态计划，有边界 | 命令设置 `TUSHARE_TOKEN=''`，guard 导入时及每个 runtest call 前再置空；audit hook 拒绝 `socket.connect/getaddrinfo/gethostbyname` 及 subprocess/os.system/spawn。静态目标测试未见真实 provider/service/生产 DB 命令。该 guard 是 Python 进程内防护，不是 OS 级网络隔离；不涵盖所有可能的原生扩展绕行方式，因此结论限定于本计划的 Python runner 和静态目标范围。 |
| 当前动态状态 | 未运行/未验收 | 计划记录执行策略拒绝启动 pytest；pytest 用例数 N=0，没有测试退出码或 guard summary。不能据此说测试失败，也不能说全部通过。 |

当前 runner plan SHA-256：`52B9BD78DFCC61D86C9BCF4F7DFF2D87E87F60A73743D6192637B828E48AA339`。本节是 runner 隔离合同的静态审查，不扩大为实现完整性结论，也不构成动态验收。
