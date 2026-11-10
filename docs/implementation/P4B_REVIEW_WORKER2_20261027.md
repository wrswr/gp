# P4b Worker2 U01/U02 独立只读复核（基线阶段）

日期：2026-10-27（Asia/Shanghai）  
状态：已完成冻结模板基线检查；Worker1 的 P4b 候选模板 diff/hash 尚未出现在 `docs/implementation`，因此候选复核仍待补。此报告当前只记录基线证据，候选到达后需追加最终对照。未改模板/测试/他人文档，未运行测试。

## 复核对象与哈希

- P4b 任务卡：`docs/implementation/P4B_TASK_CARD_20261027.md`。范围仅 U01/U02，遵守一线 Worker1 唯一业务写者约束。
- 模板基线：`webui/templates/stock_analysis_home.html` SHA-256 `5D9FCBFCA14A6D0CFAC67791D87DC1A5AB36D8D1CC239AF917D233AF254827FC`，与任务卡冻结基线吻合。
- Worker1 P4b 候选：当前未发现 P4b 候选 diff、更新后模板 hash 或专属 Worker1 P4b 报告；故以下合格/缺口是基线审阅，不代表候选已通过。

## U01：低分/看跌仍显示，推荐资格与研判态分离

### 基线已具备

- `webui/templates/stock_analysis_home.html:4383-4398`：完成任务后用 `result.stocks` 全量生成表格；`passedStocks` 只用于单独正式推荐摘要，不作为表格过滤条件。每只股票分别显示推荐资格/未通过原因、研判分、5日涨跌历史参考、覆盖/依据与原模型状态。因此低分或未达推荐资格候选仍可见。
- `:4393-4397`：上涨概率与下跌概率均保留；样本不足显示“样本不足”，不是从推荐名单反推方向。`renderQuickReviewJob` 的表头/提示 `:4384-4388` 明确推荐资格与历史验证窗口分开。
- `:4400-4406`：通过项摘要单独列正式推荐；无通过项时仍显示“暂无已验证逻辑通过的正式推荐”和门槛说明，不将 0 只解释为行情缺失。
- `:5063-5068`：全市场 board 的正式推荐数量、研究观察候选分开计数；无正式推荐时显示独立说明。fallback 研究观察卡 `:5065-5066` 明确标“研究观察·非推荐”、分数、风险和未通过原因。
- `:4335`（下载报告）同样将“当前推荐资格”与“研判排序分”分开，且标注分数未校准、不是上涨概率。
- 旧三日情景组件 `:3134-3135, :3313` 同时展示历史上涨/下跌频率；它是基于历史日线的旧实现，不是当前模型输出，最终候选如替换该组件，仍需保留低/负方向情景可见且与推荐资格分离。

### 基线风险/验收注意

单只股票结果是否能完整保留推荐未通过的低分记录，取决于接口实际返回 `result.stocks`；模板本身不会主动按分数删行。最终候选应核对是否意外隐藏低分/看跌行、是否在 `qualified_count=0` 时仍展示成功分析结果及未推荐原因，而不是只看静态模板文字。

## U02：新请求、错误、无数据、模型不适用及旧结论

### 基线已具备

- `:4955-4958`：开始快速研判时立即用提交中状态替换旧 `quickReviewResult` 内容。
- `:5013-5022`：提交失败时同一结果区改为明确失败信息；`finally` 恢复启动按钮并清除 pending 标志。
- `:4364-4377`：失败 job 显示失败态；完成但零结果且存在处理错误时，显示“本次研判未完成”，明确不是低分/走势差/退市，并说明不显示旧研判或虚构概率。
- `:4593-4601, :4604-4619`：三日行展开时先替换成加载态；无日线显示“暂无行情”，异常显示“读取失败”；最终 `finally` 恢复按钮，错误/无数据没有置 `loaded=1`，保留再次点击机会。
- `:2581-2614`：K线请求有 request id 防止较早 K 线响应覆盖较新请求；但这主要保护 K 线响应，不足以清除三日场景旧内容。

### 明确缺口（须候选复核）

- `loadKline` 开始时只把图表改为加载态并清空统计（`:2592-2595`），没有立即清空或标旧 `#threeDayScenario`。如果已选 A 股有旧情景，随后选择 B 股/刷新且请求等待期间，旧情景可能继续留在面板；若日线返回不可用或请求失败，`:2598-2604` 与 `selectStock` 的 catch `:2559-2562` 也未清除/标旧该面板。属于 U02 必查问题：迟到响应/失败时不能把 A 的结论留作 B 的新结论。
- 基线没有 P4a `/api/daily-forecast` 对接，也未在该旧情景区域呈现明确 `no_data`、`error`、`model_not_applicable`、`analysis_success_not_recommended` 状态码的完整映射；目前 K线无数据、K线请求失败、研判任务失败、零结果处理异常是不同的文字路径，但不可据此认定模型不适用态已实现。
- 页面已有单只研判结论中的资格/分数分离（`:4335`）及批量观察态，但候选需要证明 API 成功返回“分析已完成、推荐 0”的状态不会落入 error/no_data，也不会遗留上一请求的预测方向。

## 最小修正建议（供 Worker1 候选复核）

1. 每次切换股票或发起预测/研判请求时，先同步清空该股票预测/情景面板，或显式标记“上一请求/旧快照”；状态中携带股票代码/请求身份，响应只更新其发起对象。
2. 将后端状态码分别映射为可辨识文案：`no_data`、`error`、`model_not_applicable`、成功但未达推荐门槛；分析成功且未推荐时保留可用分析事实、分数/负方向结果与未通过原因，不把推荐数 0 当错误。
3. 对可重试的错误/无数据保留重试入口；任何完成、失败或超时都在 finally 恢复按钮。此项仅为静态验收建议，不证明浏览器交互。

## 最终复核待补

收到 Worker1 P4b 模板候选 SHA/diff 后，按任务卡 U01/U02 逐项对照本节：模板新 hash 是否由唯一模板写者交付；低分/看跌是否仍显示；推荐资格与结果态是否分离；四种状态是否清晰；新请求、错误、无行情及模型不适用是否清空或标旧旧结论；报告将记录候选证据、最终通过项/缺口与最小修正建议。未收到候选前不宣告 U01/U02 候选通过。

## P4a 响应字段到页面状态的最小映射（只读建议）

依据本地已冻结的 P4a 合同代码逐字段核对。以下是给 P4b 模板写者的映射建议，不代表当前模板已经实现。UI 状态标签 `no_data` 是展示文案；P4a 实际合同没有同名 gate_state。

| 页面语义 | 可依据的 P4a 字段 | 建议展示与清旧规则 | 合同边界 |
|---|---|---|---|
| `no_data` | 成功返回但行情不可用时，外层 `data.data_status="unavailable"`，`data.gate_state="data_unavailable"`，`data.reason_codes`；快照不存在时 `data.daily_forecast=null`。`review_orchestration_service.py:258-276, 487-490, 492-519`。若 fetch 完全失败则实际 `gate_state="fetch_failed"`，应归 error 而非 no_data（`:236-256`）。 | 显示“暂无可用行情/输入数据”并列出可读原因；清空当前方向/区间/点价或将旧内容显式标记为旧快照，不能显示旧涨跌结论或把缺失当 0。 | P4a 用 `data_unavailable` + P1 `data_status/reason_codes` 表达输入缺失；不存在字面 `gate_state="no_data"`。应按完整字段组合分类，不能只因 HTTP 503 就叫 no_data。 |
| `error` | HTTP 非成功体的 `error.code`（route 取 service `gate_state`，fallback `review_unavailable`）及 `error.reason_codes`；同时 `data.gate_state`、`data.reason_codes`、`validation_status` / `persistence.status` 可作解释。`robyn_app.py:2154-2168`；service `:236-256, 457-490, 492-519`。错误 gate 包括 `fetch_failed`、`factor_calculation_failed`、`persistence_failed`。 | 显示“本次请求失败”及 reason；立即清除/标旧该股票旧预测，不保留旧方向当新结果；保留可重试入口，恢复按钮。 | `error.code` 的运行时范围不是封闭 enum：代码只用 gate_state 或 fallback。未知 code 必须显示通用错误/unknown，不能猜成 no_data 或模型不适用。 |
| `model_not_applicable` | HTTP 503 的 `error.code="model_not_applicable"`；`data.gate_state="model_not_applicable"`；通常 `data.validation_status="unavailable"`、总体 `data.data_status="available"`，但 `daily_forecast.data_status="unavailable"` 且带 `reason_codes`。`review_orchestration_service.py:381-429, 480-490, 492-519`；route `robyn_app.py:2160-2168`。 | 显示“行情/研判输入可读，但当前模型/预测不可用”并呈现 reason；清旧方向、scenario bands 和点位，不应显示空概率/零概率，也不把它叫采集失败或无行情。 | 这是 gate-level 语义；具体不可用原因由 `reason_codes` 决定。不要仅用 `daily_forecast=null` 分类，因为不适用时可能有 unavailable snapshot，其他早退也会 null。 |
| `analysis_success_not_recommended` | **P4a 无此推荐字段/状态。** P4a 的 `success=true`、`gate_state="admitted"`、`daily_forecast.data_status="available"` 仅证明预测合同可用、快照已保存，不表示推荐资格。推荐资格必须来自独立分析结果中的 `admission.eligible`/`admission.reasons`（此属于 review/result 合同，不是 P4a forecast 字段）；缺失时显示 unknown/待核对。 | 当外层预测成功而独立 admission 明确 `eligible=false` 时，可同时显示预测快照和“分析完成，未达推荐门槛”及未通过原因；不能清除有效预测，也不能把预测成功直接升为推荐。新请求/新股票仍应清旧旧快照，成功响应只绑定自身 request_id/code。 | P4a `request_id`、`code`、`gate_state`/success 对应 forecast 请求身份/预测可用性；P4a 无 `recommendation_eligible` 或 `admission` 字段（service `:492-518`，成功快照 `:450-456`）。没有 admission 响应合同就将推荐态标 unknown/待确认，不可从评分或 `gate_state=admitted` 推断。 |

### 对本轮 U02 的落实边界

- 建议状态判定优先按返回体的 `data.gate_state` / `error.code`，再以 `data.data_status`、`data.daily_forecast.data_status`、`reason_codes` 说明细因；未知状态落入 unknown/error 文案，且失败闭合清旧，不要显示旧方向。
- 成功预测快照最少按 `data.request_id` 与 `data.code` 绑定渲染；它们是 P4a 已有字段（service `:240-244, 406-420, 492-504`）。页面如需推荐资格，必须从独立 admission 结果按同一股票/请求核对；P4a 单独不能完成推荐状态判断。
- 本节仅给出 P4a 合同字段的静态解释和缺口，不证明候选模板已将这些状态接好，也不构成 E2E 验收。Worker1 候选 hash 尚未出现，最终候选审查仍待补。

## P4b Worker1 候选 U01/U02 复核（2026-10-27）

### 复核 hash 稳定性

- 检查开始 SHA-256：`2FC1AE0FE8A982D96965FEC31320AA3616DBA33645C1DB4C5EB41C7EC2A932E8`。
- 检查结束（源码阅读完成、写本报告前）SHA-256：`2FC1AE0FE8A982D96965FEC31320AA3616DBA33645C1DB4C5EB41C7EC2A932E8`。
- 开始与结束完全一致；以下候选结论针对该稳定模板 hash。报告仅更新本 Worker2 文件。静态复核，未运行测试。

### U01 低分/看跌可见、推荐资格独立

**通过（静态）：**

- `:4289-4304` 以 `stocks.map(...)` 渲染完成结果，不按分数或 admission 过滤表格；`:4299-4303` 在同一行分别展示研判分、涨跌参考和 admission/未通过原因，因此低分候选仍能保留。负方向可见：`:4300-4301` 显示历史跌幅参考；P4a 快照卡 `:3228-3237` 显示后端 `point_return` 的正负号，并同时展示下/上行情景值。
- `:4311-4312` 将正式推荐摘要独立于明细表；零正式推荐仍明确显示“暂无已验证逻辑通过的正式推荐”并说明下方列出逐股未通过原因。
- 推荐资格没有从 P4a `gate_state="admitted"` 推断：`:3208-3210` 从对应 code 的独立 stock result 查 `admission`；`:3239-3241` 明说 P4a 不决定推荐资格。

**缺口（最小修法，不放宽门槛）：**`:3240` 对任何 truthy admission，只要 `eligible !== true` 就显示“推荐门槛：未通过”。若 admission 存在但 `eligible` 缺失/null/非 boolean，这会把未知误写成未通过。应仅在 `eligible === false` 时显示未通过；true 显示通过，其余显示“待核对/资格未知”。保留原推荐门槛和 reasons，不以 P4a admitted 代替。

### U02 四态、旧三日预测清理、失败重试

**部分通过：**

- 状态映射位置 `:3211-3220`：`fetch_failed`、`persistence_failed`、`factor_calculation_failed` 显示请求错误；`data_unavailable` 或总体 `data_status !== available` 显示无可研判行情；snapshot 缺失/不可用显示模型不适用；独立 admission 明确 false 时显示成功但未达推荐门槛。
- `:3167-3172` 每次 forecast 请求生成 panel token 并绑定 code，且先清空 panel；`isLatest()` 在响应及 catch 前拒绝过期响应。`submit`/API 错误 catch `:3253-3257` 清掉预测、显示请求错误，并保留重新研判按钮；`:3173-3178` retry 使用同股票/模式/锚点参数。这部分可防止同一 forecast panel 的迟到预测覆盖新请求。
- P4a 没有 `analysis_success_not_recommended` 字段；候选正确使用独立 admission 作此判断，并显示 P4a 不决定资格的提示（`:3208-3210, :3239-3241`）。无 admission 时有分离说明，未借 `admitted` 自动推荐。

**缺口/失败项与最小修法：**

1. **状态组合过宽，`gate_blocked` 会被错标为“模型不适用”。** 当前第三分支 `:3216-3217` 只看 `!snapshot || snapshot.data_status !== 'available'`，没有显式要求 `result.gate_state === 'model_not_applicable'`。P4a service 对 P1 gate failure 可返回 `gate_state='gate_blocked'`、`data_status='available'`、`snapshot=null`（`webui/services/review_orchestration_service.py:472-490, 492-519`），因此前端会错误归入模型不适用。`data_status !== 'available'` 也把任意未知/invalid 值都标成无行情。**最小修法：**按精确 gate 状态优先分流：fetch/factor/persistence -> error；`data_unavailable` -> no data；`model_not_applicable` -> model N/A；`gate_blocked` 和未识别状态 -> blocked/unknown（显示 reason_codes），不要猜成模型不适用或无行情；再校验 snapshot 与 gate 状态一致。
2. **admission 字段缺失被误报为未推荐。** 如 U01 所述，`:3240` 把 `eligible` 非 true 的 truthy admission 全部按 false 显示。应要求 boolean 三态显示；未知时“推荐资格待核对”。
3. **daily Kline 请求开始时旧场景仍可闪现，且失败 catch 缺请求序号保护。** `loadKline` 在 `:2585-2599` 将 daily scenario 设为可见并开始等待请求，但未在开始处清空/标旧该 panel；切换到新股票且仍为 daily 时，上一股票的三日预测可能在新 Kline 请求返回前继续展示。请求失败后的 `renderKlineEmpty` `:2899-2905` 会清空面板，因此同一请求结束后不会永久残留；但调用方 `selectStock` 的 catch `:2563-2566` 无条件 `renderKlineEmpty`，没有检查 `klineRequestId`，旧股票的迟到失败可能清除新股票面板（`switchChartStock` 同类路径 `:2582`）。**最小修法：**daily 请求开始立即清空旧 scenario 并写入 code/request token 的加载态；把 catch 纳入 `loadKline`，仅当该请求仍是最新且 code 匹配时渲染错误；过期错误不得清空当前面板。保留 `renderKlineEmpty` 的终态清理。
4. **Kline 阶段失败缺面板重试入口。** P4a forecast 请求错误有“重新研判”按钮（`:3255`），但 Kline fetch 失败被 caller catch 直接交给 `renderKlineEmpty`（`:2563, :2582`），而 `renderKlineEmpty` 只显示消息并清空三日 panel（`:2899-2905`），没有在场景区保留日线重试按钮。**最小修法：**Kline 请求错误状态显示一个绑定当前 code/最新请求 token 的重试入口；只重试 Kline 与后续 forecast 流程，旧预测仍保持清除。

### 逐项结果

| 要求 | 结果 | 证据/说明 |
|---|---|---|
| 低分/看跌仍可见 | 通过（静态） | `:4289-4303, :4311-4312, :3228-3237` |
| no_data / error / model_not_applicable / success-not-recommended 四态可区分 | 部分通过 | 代码有三类明确文案；P4a 无推荐字段，按独立 admission 正确分离。但 `gate_blocked`、未知 `data_status` 被宽泛误分，且 admission truthy 但 eligible 未知误报未推荐。 |
| 推荐资格不由 P4a admitted 推断 | 通过（静态） | `:3208-3210, :3239-3241` |
| daily Kline 失败不残留旧三日预测 | 部分通过 | 终态 `renderKlineEmpty` 会清空 `:2899-2905`；但请求启动时旧 panel 暂时可见，迟到失败 catch 无序号保护，可能覆盖/清除另一股票的新 UI：`:2585-2599, :2563-2566, :2582`。 |
| 失败后重试 | 部分通过 | P4a 请求失败有 retry `:3253-3257`；Kline fetch 失败路径仅 `renderKlineEmpty`，没有场景 retry `:2563, :2582, :2899-2905`。 |

### 结论

模板候选 hash 在复核起止一致。U01 主路径符合要求，但 admission 未知态需修正；U02 尚有状态精确分类、daily Kline 请求切换时清旧/保护迟到失败、Kline 错误态重试入口三个小缺口。最小修正只涉及模板状态处理与请求 token 防护，不改模型、评分、推荐门槛或冻结 API。静态复核不证明实际浏览器交互；未运行测试。

## P4b Worker1 候选复核补记（控制版本，2026-10-27）

### Hash 漂移与本次复核边界

上一节针对 `2FC1AE0FE8A982D96965FEC31320AA3616DBA33645C1DB4C5EB41C7EC2A932E8` 的静态结论已被后续候选替换，不作为当前验收结论。观察到模板变化后，本次对 `webui/templates/stock_analysis_home.html` 在源码检查前、检查后取 SHA-256 均为 `67340A480044478B34F13ADF3035F89E1CF41A59D54A1BA156CCFC304DB0C73A`；长度 438225，LastWriteTimeUtc 2026-10-27 09:13:39。以下只评 `67340...`。只读静态检查，没有运行测试或浏览器交互。

### 当前候选结果

**U01 低分/负方向可见及推荐资格独立：主路径通过，资格未知态仍有误报缺口。**

- `:4260-4274` 用全部 `result.stocks` 建行；正式通过项另由 `eligible === true` 计算，不把低分、未通过候选从研究表移除。每行还显示决策分、独立的历史涨/跌/平参考、覆盖及原因。`passedStocks` 仅用于推荐摘要。静态上低分和负方向候选仍可见。
- `:3187-3188, :3211` P4a 快照和 recommendation admission 分开处理；P4a 的 `gate_state='admitted'` 不作为推荐许可。无 admission 时页面声明资格由独立研判门槛判断。
- **缺口：** `:3211` 对存在 admission 但 `eligible` 既非 `true` 也非 `false` 的情况仍写“推荐门槛：未通过”；`:4263-4264, :4274` 行表里的默认 admission、pill 和原因也可能把缺失/未知资格显示成“当前推荐门槛未通过”。这会把未知状态伪装为否决。最小修正是 boolean 三态：true=通过、false=未通过、其他=待核对/未知；未知态不生成“门槛未通过”理由，也不改变原门槛。

**U02 请求状态、旧情景清理、错误重试：Kline 旧结果残留问题已修复；四态映射仍部分失败。**

- 日线 `loadKline` (`:2598-2645`) 开始时提升 request id、绑定股票代码并将旧三日情景替换为本股票加载态；旧 Kline 请求的错误/响应在 request id 过期时不再改当前 UI。失败与无数据分别显示状态并附带日线重试按钮 (`:2585-2596`)。相较前一个 hash，本次静态确认了旧情景即时清除、迟到结果保护、Kline 重试入口三处修正。
- P4a 请求本身在 `renderThreeDayScenario` 中生成 token/code，先清旧内容；响应与错误只在仍为最新时更新面板；错误显示重试按钮，按钮重用相同 code/mode/anchor (`:3118-3137, :3157-3168, :3228-3236`)。已观察到失败后重试路径和旧预测不沿用。
- 当前分支 `:3181-3188` 将已知错误映射为 error、`data_unavailable` 或任何 `data_status !== available` 映射为 no-data、snapshot 缺失/非 available 映射为“模型不适用”，独立 admission false 显示“分析成功但未达推荐门槛”。但 P4a 服务 `webui/services/review_orchestration_service.py:472-490` 明确还会返回 `gate_blocked`（`data_status` 可为 available、snapshot 为空），前端因此会误标为“模型不适用”；此外宽泛的 `data_status !== available` 会把 `invalid` 或未知值也归为“暂无行情”。最小修正：先按精确 `gate_state` 分派已知状态；`gate_blocked` 显示阻断/待核对及 `reason_codes`，仅精确 `model_not_applicable` 显示模型不适用；精确 `data_unavailable` 显示无数据，未知/矛盾组合显示未知或请求异常，不推断原因。
- 成功快照与“未达推荐门槛”目前可区分，但门槛资格是独立轴：`admission === false` 才能显示成功但未推荐，资格缺失应显示待核对，不影响 P4a 快照状态。

### 验收表（控制 hash `67340...`）

| 检查项 | 结果 | 证据 |
|---|---|---|
| 低分/负方向继续可见 | 通过（静态） | `:4260-4274` 全量 stocks 映射及分列历史涨跌参考；推荐摘要独立 |
| P4a 不推导推荐资格 | 通过（静态） | `:3187-3188, :3211` 使用独立 admission |
| admission 未知不会伪装为未通过 | 未通过 | `:3211, :4263-4264, :4274` 对缺失/非 boolean 仍可能展示否决文案 |
| no_data / error / model_not_applicable / 成功但未推荐 | 部分通过 | 已有各类文案与重试；`gate_blocked`、`invalid`/未知状态仍会误分类，需精确枚举 |
| 日线请求切换股票时清旧预测 | 通过（静态） | `:2600-2611` 启动即绑定 code/token 并替换旧内容 |
| 日线迟到响应/错误不会覆盖当前股票 | 通过（静态） | `:2599, :2628-2630, :2634` request id 检查 |
| 日线失败可重试 | 通过（静态） | `:2585-2596` 当前 code 绑定的重试按钮 |

### 最小修正建议

1. admission eligibility 做严格三态渲染；未知时不得显示为未通过或生成否决原因。
2. P4a 状态按精确 gate enum 先映射，再校验 data_status/snapshot 一致性；`gate_blocked` 与未知/非法组合不可归入模型不适用或无数据。
3. 上述修正只影响 UI 状态表达，不改冻结预测逻辑、资格阈值或接口契约。

静态复核未证明浏览器交互。最终合并验收仍需由主线运行其既定验收流程；本 Worker2 未运行测试。

## P4b Worker1 U01/U02 复核（目标 hash 03AF，2026-10-27）

### Hash 稳定性与范围

本次检查开始和结束对 `webui/templates/stock_analysis_home.html` 取 SHA-256，均为 `03AF7E5FEEE1B6B36F115A362B22F95044FDC1D41B965D7D34BB814EB0E40256`（文件长度 448213，LastWriteTimeUtc 2026-10-27 09:33:14）。候选在本次只读检查期间稳定。之前 2FC1 / 67340 的复核不作为本节结论；本节只针对 03AF。未改源码，仅追加本 Worker2 报告；未运行测试、请求或服务。

### U01：admission true / false / unknown；低分/看跌可见

**通过（静态）：**

- `:3076-3083` 的 `admissionPresentation` 对 `eligible === true`、`eligible === false` 和其他情况分别给出通过、未通过、待核对/未知；unknown 文案明确不判断通过或未通过。
- `:4302-4315` 对全量 `result.stocks` 逐行渲染；admission 标签、样式和原因按 true/false/unknown 三态处理，缺失字段不会伪装成门槛否决。推荐汇总仍仅计 `eligible === true` (`:4300`)；该规则没有删去其他股票明细。
- `:4315` 对历史五日涨、跌概率分别检查缺失；两者存在时同时显示涨/跌/平，低分或负方向行仍与推荐资格分列。因此资格过滤不会推导预测方向，也不会隐藏低分/看跌记录。
- P4a 三日组件中 admission 状态由 `admissionPresentation` 输出，`eligible === false` 才将成功分析文案标为“分析成功，但未达推荐门槛”；unknown 明示资格待核对 (`:3186-3209, :3242`)。不从 P4a `gate_state='admitted'` 推导推荐资格。

### U02：gate_state 精确分类；日线错误/无数据重试；旧预测失效

**通过（静态）：**

- `:3193-3213` 使用精确 gate/data/snapshot 组合：已知 fetch/persistence/factor 失败归为请求错误；`gate_blocked` 仅在数据可用时显示门槛阻断；仅当 gate 为 `data_unavailable` 且数据/快照一致时显示无行情；仅精确 `model_not_applicable` 的相符组合显示模型不适用；`admitted && success===true && data_status/snapshot` 均可用才标为分析完成。其他未知或矛盾组合保留默认的“状态待核对/未知”，不会猜成无数据或模型不适用。原因通过 `:3214` 从后端 reason codes 展示。
- `:2585-2596` 的日线失败与无数据终态都带重试入口；错误与无数据文案分开。按钮重调当前股票的 `loadKline(code)`。
- `:2598-2613` 每次 Kline 请求提升 request id，绑定当前股票 code，并在 daily 模式立即把旧三日预测替换成当前股票的加载状态；切离 daily 则清空并隐藏情景面板。旧请求的失败或结果均受 `requestId === klineRequestId` 守卫 (`:2626-2633`)，避免旧股票的迟到响应清空/覆盖当前面板。
- `:2634-2640` 对当前请求返回的日线无数据，先清理行情，再显示当前股票 no-data 与 retry 状态；对请求异常在 `:2625-2631` 显示 error/retry。`renderKlineEmpty` 清理旧情景 (`:2930-2935`)。P4a forecast 请求也通过 forecast token + code 判断是否最新，开始时清旧内容，异常状态显示重试且不复用旧结果 (`:3139-3146, :3153-3159, :3234-3240`)。

### 逐项结论

| 要求 | 结果 | 证据 |
|---|---|---|
| admission true / false / unknown 三态 | 通过（静态） | `:3076-3083, :4302-4314` |
| 低分与看跌记录继续可见，资格独立 | 通过（静态） | `:4300-4315` |
| P4a gate_state 精确分类，包括 gate_blocked 与 unknown | 通过（静态） | `:3193-3214`；未知/冲突组合回落到待核对 |
| 日线失败、无数据可重试 | 通过（静态） | `:2585-2596, :2625-2640` |
| 切股时使旧预测失效，失败清理不覆盖新股票 | 通过（静态） | `:2598-2613, :2626-2633, :2930-2935` |

### 限制

上述是源代码静态证据，不证明实际 DOM/浏览器交互、异常时序或数据服务行为；本 Worker2 未运行测试、请求或服务。没有发现本次列明 U01/U02 范围内的代码缺口。

## P4b 冻结候选最终复核：U01/U02（2026-10-27）

### 目标与 hash

Worker1 已声明候选冻结。对 `webui/templates/stock_analysis_home.html` 在检查开始和结束分别取 SHA-256，均为 `1A823F793F01C1C25765006D39AF870A7E90C4C103AC63541E31D52EF04988C1`；文件长度 449251，LastWriteTimeUtc 2026-10-27 09:40:03。本节仅针对该稳定候选。只读静态检查；没有改源码、测试或他人文件，也没有运行测试、请求或服务。

### U01 — 资格三态与低分/看跌可见：通过（静态）

- `:3076-3083` 的 `admissionPresentation` 严格区分 `eligible === true`、`eligible === false` 和其他值，未知时显示“推荐资格待核对 / 未知”，并说明不判断通过或未通过。
- `:4299-4315` 的明细表对完整 `stocks` 列表逐行渲染；只有推荐汇总 `passedStocks` 使用 `eligible === true`。每行资格标签、样式和原因同样按 true/false/unknown 分开，缺失值不会被当作拒绝。
- `:4314-4315` 同行展示历史涨、跌、平参考；任一涨/跌概率缺失时标为“样本不足”。表格没有按分数、资格或方向过滤记录，故低分/看跌明细保持可见，并与推荐资格独立。
- P4a 预测结果也使用独立 admission 状态；只有资格明确为 false 才显示“分析成功，但未达推荐门槛”，unknown 显示“预测已完成；推荐资格待核对 / 未知” (`:3193-3210, :3244`)。未用 P4a 的 `gate_state='admitted'` 推导推荐资格。

### U02 — gate_state 精确分类、日线失败/无数据重试与旧结果失效：通过（静态）

- P4a 状态映射位于 `:3193-3213`：fetch/persistence/factor 失败显示请求错误；`gate_blocked` 只在数据可用时显示阻断；无数据须同时满足 `gate_state='data_unavailable'`、结果 data unavailable 和 snapshot 缺失/无数据；模型不适用须精确匹配 `model_not_applicable` 且数据 available、snapshot 缺失/无数据；成功要求精确 `admitted`、`success === true` 且结果和 snapshot 数据均 available。未知 gate 或矛盾组合保留默认“状态待核对 / 未知”，不推断为无数据或模型不适用。错误原因优先读取后端 reason codes (`:3213-3215`)。
- 日线失败与无行情路径分别落入 error/no-data 面板，均带当前股票重试按钮 (`:2585-2596, :2623-2640`)；重试会重新调用 `loadKline(code)`。
- 每次 `loadKline` 开始递增 Kline request id，并立即更新情景面板的 forecast token 与股票 code。Daily 模式即以新股票加载态清掉旧内容；非 daily 模式隐藏并清空该面板 (`:2598-2618`)。Kline 请求异常和响应在更新 UI 前都检查 request id (`:2626-2633`)，过期股票的迟到成功/失败不会覆盖当前面板。
- 当前 Kline 失败/无数据先由 `renderKlineEmpty` 清理旧图表统计及三日情景，再显示带 retry 的终态 (`:2634-2640, :2930-2935`)。P4a 请求本身也通过 panel token + code 判断是否最新，发请求前清空旧预测；其错误路径显示请求错误和重试按钮，不复用旧快照 (`:3139-3159, :3234-3240`)。

### 验收结论

| 要求 | 结果 | 静态证据 |
|---|---|---|
| admission true / false / unknown 三态 | 通过 | `:3076-3083, :4302-4313` |
| 低分/看跌仍可见且推荐资格分离 | 通过 | `:4299-4315` |
| gate_state 精确分类（含 gate_blocked、未知/矛盾值） | 通过 | `:3193-3215` |
| Kline error/no-data 重试 | 通过 | `:2585-2596, :2623-2640` |
| 清除旧预测并阻止迟到响应污染当前 UI | 通过 | `:2598-2618, :2626-2633, :2930-2935` |

### 限制

以上结论来自稳定冻结模板的静态阅读，不证明浏览器 DOM 事件、服务端状态语义或并发时序在运行时表现正确；本次按委托未运行测试或请求。当前 U01/U02 复核未发现待修缺口。

## P4b 最终复核补记：U01/U02（最终冻结候选 18DB，2026-10-27）

本节取代上一节基于 `1A823F793F01C1C25765006D39AF870A7E90C4C103AC63541E31D52EF04988C1` 的“最终复核”结论；1A823 仅作为历史版本记录，不是 P4B 最终候选结论。

### Hash 与检查范围

Worker1 已发最终冻结 hash。对 `webui/templates/stock_analysis_home.html` 检查开始及结束的 SHA-256 均为 `18DBA9AEED6967B62D5E041F09B24C6DD1AA13DF8C0947D35724611582F4884E`；长度 449509，LastWriteTimeUtc 2026-10-27 09:52:10。候选在本次检查期间稳定。只读静态复核；未改源码/测试/他人文件，未运行测试、请求或服务。

### U01 — admission 三态与低分/看跌可见：通过（静态）

- `:3076-3083` 严格区分 `eligible === true`、`eligible === false` 与其他状态；缺失、null、非 boolean 显示“推荐资格待核对 / 未知”，不会解释成未通过。
- `:4299-4315` 对全部 `result.stocks` 渲染明细行；通过计数只用于推荐摘要 (`:4300`)。每行资格标签/样式/原因采用三态判断；未通过文案仅用于 `eligible === false`。缺失资格不会排除该股票或伪装成拒绝。
- 同行历史参考分别读取上涨和下跌概率，缺失时显示样本不足 (`:4315`)；低分/负方向的历史记录仍在明细表中，并与推荐资格分开显示。
- P4a 的成功状态也只在 admission 明确 false 时显示“分析成功，但未达推荐门槛”；unknown 显示预测已完成但资格待核对 (`:3193-3210`)。没有根据 P4a admitted gate 推导推荐资格。

### U02 — gate_state、日线错误/无数据重试与旧预测清理：通过（静态）

- `:3193-3213` 对 P4a gate 做精确分派：列明的 fetch/persistence/factor 错误映射请求错误；`gate_blocked`、`data_unavailable`、`model_not_applicable` 分支分别要求对应数据状态及快照状态一致；成功要求 `gate_state='admitted'`、`success === true`、结果及快照均 available。未知 gate 或字段组合矛盾时保留“状态待核对 / 未知”，而非猜测无数据或模型不适用。后端 reason codes 在 `:3213-3215` 展示。
- `:2585-2596` 对日线请求错误和无日线数据分别显示失败/无数据状态，并提供重试按钮；重试重新请求相同股票的 K 线。
- `:2598-2618` 每次 Kline 请求开始时更新 request id、code 和 forecast token；daily 请求立即把旧三日预测换成本股票加载态，非 daily 请求清空并隐藏情景面板。`requestId` 校验位于 `:2626-2633`，旧请求迟到的成功/失败不会覆盖当前选择。
- 当前请求日线无数据时先调用 `renderKlineEmpty` 清旧情景，再渲染可重试的 no-data 态 (`:2634-2640, :2930-2935`)；请求异常同样清理旧内容后呈现可重试 error 态 (`:2623-2631`)。P4a 预测面板另有 token+code 最新请求保护、开始即清旧结果、失败后重试 (`:3139-3159, :3234-3240`)。

### 最终逐项结论

| 检查项 | 结果 | 证据 |
|---|---|---|
| admission true/false/unknown 三态 | 通过（静态） | `:3076-3083, :4302-4313` |
| 低分/看跌记录保留且资格独立 | 通过（静态） | `:4299-4315` |
| 精确 gate_state 分类，含 gate_blocked/unknown | 通过（静态） | `:3193-3215` |
| Kline 请求失败与无数据重试 | 通过（静态） | `:2585-2596, :2623-2640` |
| 旧预测清理、过期 Kline/P4a 响应失效 | 通过（静态） | `:2598-2618, :2626-2633, :2930-2935, :3139-3146` |

本次 U01/U02 未发现需要修正的缺口。静态代码阅读不证明浏览器或服务运行时行为；本次按委托未执行测试、请求或服务。
