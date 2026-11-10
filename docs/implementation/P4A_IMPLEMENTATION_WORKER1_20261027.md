# P4a 编排/API 实现冻结记录

日期：2026-10-27  
工作区：`lab_tmp/coordinator_isolated_patch_20261023/customer_api/working`  
依据：`docs/implementation/INTEGRATION_P4_TASK_CARD_20261027.md` 与 `P4_BASELINE_MANIFEST_20261027.json`（`baseline_ready`）。

## 本次交付

仅完成 P4a 服务编排和 API 接线；未进入 P4b 页面或 P5+。没有改动 P1/P2/P3 已验收源码或页面模板。验收测试由组长单独补齐；本报告交叉记录对应测试文件哈希，未执行测试。

- 新增 `webui/services/review_orchestration_service.py`。入口为 `ReviewOrchestrationService.run_review(request)` / `get_forecast(forecast_id)`，兼容别名为 `analyze(request)` / `get(forecast_id)`。依赖注入 K 线 fetcher、P3 service、P3 repository、时钟、可选日历和因子计算器。
- `current` 每次要求 K 线 fetcher 使用 `force_refresh=True`、`purpose="current_review"`。P1 `analysis_allowed` 未通过时，保留 P1 状态和原因，阻止 P2/P3；不复用旧结果。结果分别给出 `fetcher_invoked`、`provider_request_state`、`gate_state` 和 `gap_status`。fetcher 被调用不等同于供应商一定收到请求；明确的早期准入阻断报告 `not_attempted`，无法证明则报告 `unknown`。
- `historical` 必须传明确 `anchor_date`，只保留日期可验证且 `<= anchor_date` 的记录，并用原始来源/复权/接收/临时性证据重建 P1 子集合同。历史预测 `analysis_as_of` 使用锚点日期。交易所只接受请求显式传入的 `SSE/SZSE/BSE`，未提供记为 `unknown`，不从证券代码推断；POST 状态为 `exchange_identity_status=caller_asserted_unverified` 或 `unknown`，不代表服务端已核验代码与交易所对应关系。缺交易所时不调用 P3、不保存预测，保留已可用行情事实及 P2 因子，返回 `daily_forecast.data_status=unavailable`、`reason_codes=[identity_unconfirmed]`、`gate_state=model_not_applicable`。明确传入交易所时可以继续，但身份仍标为调用方声明且未核验。
- 只有 P1 数据有效且当前资格通过才调用共用 P2 因子计算。P3 仅在有明确交易所参数且锚点有效时调用；P3 的快照原样交给 P3 repository。成功且快照 `data_status=available`、写入成功才标 `success=true`。P1/数据/模型不可用或存储失败均明确非成功；存储失败不会声称已保存。GET 只读快照，并依据快照中的交易所字段回传 `caller_asserted_unverified` 或 `unknown`；不将其描述为已核验交易所。
- 复核发现 P2 因子计算器抛错会逃逸到 HTTP 500。现已在编排层做最小 fail-closed 处理：不传播异常文本，保留本次 P1 `data_status=available`、`input_ref`、provider/gap 状态；`quant_evidence=null`，追加稳定 reason/gate `factor_calculation_failed`，跳过 P3 与预测落库，且 `success=false`。测试仍未运行。
- 新增 `POST /api/daily-forecast` 和 `GET /api/daily-forecast/:forecast_id`。参数错误 HTTP 400；仅成功预测并持久化 HTTP 200；明确业务失败 HTTP 503，并用 `gate_state` 分别标识 `gate_blocked`、`fetch_failed`、`model_not_applicable`、`persistence_failed` 或 `data_unavailable`。不能证明供应商请求已发生时，`provider_request_state` 保持 `unknown`/`not_attempted`。行情成功但 P3 不可用时仍返回本次行情因子和不可用原因，不回退旧结果。非法/不存在快照分别为 400/404。GET 仅读快照、事件和标签，不触发行情 fetch、因子或预测。
- `webui/core.py` 新增默认依赖装配与 `run_daily_forecast` / `get_daily_forecast` 接线。repository root 为 `RESULTS_DIR`，由 P3 repository 自行附加 `daily-forecast-v1` 命名空间。
- 默认 clock 使用带 `Asia/Shanghai` 时区的当前时间；GET 的构造路径不解析或调用 K 线 fetcher。
- 认证/租户边界：静态检查到 Robyn 有 `before_request`，但当前仅为已注释停用的设备授权门，未发现现存用户认证或 `user_scope` 建立点；本次未新增或绕过认证。`RESULTS_DIR` 由现有路径上下文解析；若部署要求按用户隔离，需由现有认证层在调用 core 前建立上下文，当前服务不声称已验证用户身份。
- 默认 clock 使用带 `Asia/Shanghai` 时区的当前时间；GET 通过不调用行情 fetcher 的存储读取路径。

## 文件 SHA-256

最后一次受限修正补上交易所身份未确认时的 fail-closed 行为：P3 不会把字符串 `unknown` 当作有效交易所；POST 保留行情和因子，但返回不可用预测，不调用/持久化 P3；GET 只陈述快照有交易所字段且身份未验证。此前 P1 current gate 未通过也会同时阻止 P2 因子和 P3；显式交易所参数只按调用方声明传入。业务源码现已再次冻结为下列 SHA。

| 文件 | SHA-256 |
|---|---|
| `webui/services/review_orchestration_service.py` | `787C938F424BD9F014149545BE200299AF8A363561DC8FC99827AE8D0D5A70D6` |
| `webui/core.py` | `B395CDDAA8CEEB11B30674A4A9E69F2D4BB7A678C0E6A1ED20B3BA017769B97C` |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` |

## 组长验收测试交叉记录

以下测试文件由组长补齐；本实现线程仅核对文件哈希，没有运行测试，也没有据此声称通过：

| 验收范围 | 文件 | SHA-256 |
|---|---|---|
| 编排服务契约 | `tests/test_review_orchestration_service.py` | `62A5784164D6F345E235A6BBA6951993C75B895377D8BC0C147B0E76318C1A26` |
| HTTP API 契约 | `tests/test_daily_forecast_api_contract.py` | `3207880119760B7E97AC60E8A9AC61E6490CCF26B10A9AEFECBAE7641EB310D0` |

状态：**未启动 / 未通过（尚无执行结果）**。需由组长按单次 runner 计划执行并记录结果。

## 冻结边界与验证状态

基线中列为保护对象的关键文件复核仍与冻结值一致：`analysis/quant_contracts.py`、`analysis/factors/daily.py`、`analysis/daily_forecast_service.py`、`data_store/daily_forecast_repo.py`、`webui/services/kline_service.py`、`webui/templates/stock_analysis_home.html`。P1/P2/P3 原实现和模板均未改。

本交付没有运行测试、启动服务、访问真实数据供应商或部署。P4a 仍待组长按冻结单 runner 执行固定验收；在验收前不宣称 O01–O11 已通过，也不进入 P4b。

## 交易日历缺失时的预测时间语义（只读复核，2026-10-27）

- 当前冻结 service SHA-256 仍为 `59EE790F7843A47F4E082AF2E260AD8DE0383FAFC74D71175498BF71F3CD9EA7`；未改源码或测试，未运行测试/服务。
- `review_orchestration_service.py:203-216` 在可信 `calendar_supplier` 缺失、抛错或返回非 dict 时都返回 `None`；不会根据自然日、工作日或个股 K 线补造目标交易日。
- P3 的 `analysis/daily_forecast_service.py:416-421,708-723,763-775` 将缺日历变成 `target_date=null`、`target_resolution=unconfirmed`，reason 为 `target_calendar_unconfirmed`，同时保留 `horizon_sessions=1/2/3` 及合法的数值情景。对应时限是锚点后的第 N 个交易时段，不宣称具体日期已确认。
- 这类快照**允许成功保存**，前提仍是 P1 输入有效、P3 数值情景有效且 repository 写入成功。P3 任务卡第23行明确要求日历缺失时不丢合法数值情景，第34行要求目标日期 null/unconfirmed；P4 任务卡第26行要求“target_date null 与 offset”。P4 第21行说目标日历未知“可令”预测不可用，是允许的 fail-closed 选择，不是必须把所有未确认日期的合法情景判失败。因此 `success=true` 表示该 session-horizon 情景已生成并留档，**不表示目标日历/具体目标日期已确认**；P4b 必须清楚展示 unconfirmed。
- 可观测性局限：未配置 supplier 与 supplier 调用异常目前都折叠为同一 `target_calendar_unconfirmed`。这不影响日期 fail-closed，也不推断具体日期；若之后需要运维区分，可增加非敏感的日历供应器状态原因码，但不能改变 P3 目标日语义。

复核结论：当前时间语义符合 P3/P4 任务卡，无需源码修正。此前失败路径审查附录对“是否允许未确认目标日期仍成功”的待确认项由本节结论取代；历史 review 的事实记录仍保留。

## Fetch 错误原因码信息泄漏修正（2026-10-27）

- Worker2 静态审查发现 `_reason_text` 会把未知错误对象的 `str(error)` 原文截断后放入响应 `reason_codes`，存在泄露本地路径或其他敏感文本的可能。
- 现改为严格白名单：仅接受编排层自身产生的 `kline_fetch_failed`、`kline_fetcher_return_contract_invalid`、`kline_payload_unavailable` 三个稳定代码；未知 `error_code`、`state`、自由文本及异常消息一律映射到固定 `kline_fetch_failed`。没有记录原文日志，现有 `fetch_failed` gate 与 HTTP 错误响应结构保持不变。
- 更新后的 service SHA-256：`787C938F424BD9F014149545BE200299AF8A363561DC8FC99827AE8D0D5A70D6`。仅修改该 service 与本实施报告；未改测试或路由，未运行测试/服务。

## 供应商异常文本能否控制 gap_status（只读边界审计，2026-10-27）

- 审计范围：`StockKlineService.get_payload → build_kline_input_contract → ReviewOrchestrationService.reason_codes → Robyn response`。当前 `webui/services/kline_service.py` SHA-256：`6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B`。
- 生产默认路径中，`gap_status` 由内部覆盖率判断生成（`complete`/`incomplete`）或来自固定状态（如 `blocked_source_rights`、`unknown_expected_timeline`）。分页供应商异常会使 `fetch_page_ok` 失败并使覆盖状态落为 `incomplete`；异常对象仅交给内部抓取观测记录，未用于 gap 状态文本。Sina/eFinance 的异常也未拼接进 `gap_status`。
- P1 `build_kline_input_contract` 会原样接受任意输入 payload 的 `gap_status`，并产生 `existing_gap_status:<value>`。因此自定义/未来 fetcher 若注入不可信 payload 字段，理论上可以把文本带入 reason code；但默认 Robyn 路由使用 `STOCK_KLINE_SERVICE.get_payload`，没有发现当前供应商异常文本到此字段的路径。编排层向结果传递的是 payload/contract 中的状态字段，没有另行读取供应商异常文本。HTTP 响应序列化 reason codes，但本路径没有供应商错误原文可序列化。
- 与 Worker2 报告（`docs/implementation/P4_REVIEW_WORKER2_20261027.md`）交叉核对：其已指出并修复的是 `_reason_text` 将自由异常文本放入 reason code 的独立泄漏路径；本审计未发现另一个“供应商异常 → gap_status → response”的生产默认路径。

结论：**当前生产默认路径下，供应商异常文本不能控制 `gap_status`/`existing_gap_status`；无需本次修改源码。** 对任意自定义 fetcher 的输入边界仍应视为不可信，若其进入生产，应在 P1 边界将 gap 状态约束为受控枚举。本次只读审计未修改源码/测试，未运行测试或服务。
