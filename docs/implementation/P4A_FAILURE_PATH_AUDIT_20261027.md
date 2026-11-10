# P4a 失败路径与旧预测隔离审查

日期：2026-10-27  
范围：只读核查 P4a 编排服务以及现有 HTTP 调用边界；未改源码/测试，未运行测试或服务。  
工作区：`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`

## 审查对象与冻结身份

- `webui/services/review_orchestration_service.py`
- 当前 SHA-256：`2AC439D17D37CF5AB1B1CA6D875926E1DC379F2041AA487CF08A5B8D8797F478`
- 边界参考：`webui/robyn_app.py:2149-2188`、`analysis/daily_forecast_service.py:634-831`、`data_store/daily_forecast_repo.py:357-509`

## 结论：没有发现 POST 回退或泄漏上一条预测

1. POST 编排开始时初始化 `snapshot = None`，仅在本次完成 P3 后才赋值；fetch 失败、历史日期验证失败、P1 拦截、缺交易所、缺锚点时均不查询 repository 中的旧预测：`review_orchestration_service.py:218-248,271-310,341-407`。
2. P3 仅在本次请求通过数据门槛、当前 P1 gate 未拦截、交易所明确、锚点有效时调用：`review_orchestration_service.py:347-407`。repository 写入的也是这次 P3 返回的快照：`435-445`。
3. POST 返回 503 时仍将本次诊断结果放在 `data` 中，并同时给出 `success=false`、错误 gate 和 reason codes；服务没有改为读取“最新一条”结果：`robyn_app.py:2154-2168`。
4. GET 是用户明确提供 forecast_id 后的单记录读取，单独走 repository 的 `get_forecast/list_events/list_labels`：`review_orchestration_service.py:494-510`；它没有参与 POST 的失败回退链。

因此，失败路径不会静默拿之前一次预测冒充本次预测。HTTP 503 的 `data.daily_forecast` 若存在，属于本次生成的对象；不能把 `persistence_failed` 情况误读成“已保存”，该状态与 `success=false` 同时返回。

## 行情事实与预测状态

- fetch 成功后，P1 contract 的 `data_status` 独立决定行情数据状态；明确 fetch 错误或 `available=false` 会把数据状态降为 unavailable；缺记录会设为 invalid：`review_orchestration_service.py:250-269,341-345`。
- P2 仅在 records 存在、行情可用、且 current P1 gate 通过时执行：`349-350`。
- P3 不可用、身份不明或锚点缺失时，行情层仍可为 available；预测 snapshot 会是 unavailable 或 null，并给出 model-not-applicable / 相关原因；最终成功要求行情可用、P1 未阻断、P3 available 且本次保存成功：`362-407,447-490`。
- P3 自己的验证/模型数值错误以结构化 unavailable snapshot 和 reason codes 返回：`daily_forecast_service.py:648-706,776-829`。编排层会把 P3 原因加回顶层 reasons：`review_orchestration_service.py:435-438`。
- repository 写入异常会保留行情因子，将状态设为 `persistence_failed`，顶层加入 `forecast_persistence_failed`，API 返回 503：`review_orchestration_service.py:439-445,447-490`、`robyn_app.py:2160-2168`。写入前的本次 P3 对象可能仍出现在 503 的 data 中，但不会标为已保存。

## 发现的最小修复项

### P2 因子计算异常没有结构化失败处理（中等）

- 位置：`webui/services/review_orchestration_service.py:347-350`。
- 当前行为：`factor_calculator(...)` 直接调用且不在 try/except 中。该依赖若抛错，会绕过 `run_review` 的状态组装；HTTP route 只捕获 `ReviewRequestError`，见 `webui/robyn_app.py:2154-2168`，因此会变成未结构化的服务器错误，当前行情事实也不会作为正常业务响应返回。
- 不会造成旧预测泄漏，但会破坏“数据成功、预测或因子阶段失败”的分层表达，并丢失专门的 reason/status。
- 最小修法：捕获因子计算异常，令 `quant_evidence=None`，追加稳定的 `factor_calculation_failed:<ExceptionType>`，将 validation 标 unavailable，并跳过 P3；保留本次 `data_status` 和 `input_ref`，返回 `gate_state=model_not_applicable` 或单独的 `factor_failed`。如要在 HTTP 层区别因子失败，可增加明确映射，但不应伪报数据抓取失败。需另行批准后才能改源码。

### 日历供应器失败会被降级为缺日历（低，需确认契约）

- 位置：`review_orchestration_service.py:203-216`；结果消费在 `daily_forecast_service.py:708-723`。
- 当前行为：日历异常被吞并为 `None`；P3 会将 target date 标成 unconfirmed 并记录自身的 calendar reason，但仍可生成 `data_status=available` 的情景；所以预测响应可 success=true，即便精确目标日期未确认。
- 没有旧预测泄漏，reason 由 P3 保留；是否属于缺陷取决于产品是否要求必须确认交易日日期。若要求，最小修法是在调用 P3 前让 calendar supplier 的失败成为显式 validation/reason 并 fail closed；若 horizon 只按交易 session 表达，现有 P3 的 unconfirmed target contract 可能足够。

## 已检查路径的状态摘要

| 路径 | 旧预测回退 | 本次原因/状态 | 审查结论 |
|---|---|---|---|
| fetch 抛错或返回契约错误 | 无 | reason + `fetch_failed`，无 snapshot | 有结构化结果 |
| P1 数据不可用、历史日期不合格、current gate 拒绝 | 无 | P1 reasons 保留；P2/P3 不执行 | 分层正确 |
| 缺 exchange / 缺 anchor | 无 | identity/anchor reason；不调用 P3、不落预测 | fail closed |
| P3 返回 unavailable 或抛错 | 无 | P3 reason 或生成异常 reason；success=false | 状态保留 |
| repository create 失败 | 无 | `persistence_failed`、固定 reason；本次快照可能仍在 503 data | 不冒称已保存 |
| P2 factor calculator 抛错 | 无 | 当前无结构化 catch，HTTP 层不捕获 | 建议最小修复 |
| calendar supplier 抛错 | 无 | 降为 None；P3记录目标日期未确认原因 | 契约待确认 |

本次只读审查未运行测试；上述判断基于静态调用链，需组长单次验收 runner 验证实现行为。

## 获批的 P2 异常路径最小修复（2026-10-27）

主管确认并授权修复后，`review_orchestration_service.py` 的 P2 调用现用异常边界拦截因子计算器异常：行情状态和输入合同保持本次 P1 结果，异常不外泄；`quant_evidence=null`，顶层追加 `factor_calculation_failed`，设同名 `gate_state`，不运行 P3、不持久化，`success=false`。因子异常缺陷已关闭；日历供应器失败的契约待确认仍是未决项。

- 更新后的 service SHA-256：`59EE790F7843A47F4E082AF2E260AD8DE0383FAFC74D71175498BF71F3CD9EA7`
- 本修复只触及上述 P2 异常路径；未改测试/路由/P1/P2/P3 原模块，未运行测试或服务。需由组长单次验收 runner 验证。
