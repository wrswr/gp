# P4b Worker3 静态审查：U03/U04（候选复核）

日期：2026-10-27（Asia/Shanghai）  
范围：只读审查 `docs/implementation/P4B_TASK_CARD_20261027.md` 中 Worker3 的 U03/U04；不审查 U01/U02/U05/U06/U07。  
模板审查对象：`webui/templates/stock_analysis_home.html`  
此前曾复核中间版本 `1A823F793F01C1C25765006D39AF870A7E90C4C103AC63541E31D52EF04988C1`；其 U04 两项发现后由 Worker1 做了最小修正。本轮在 Worker1 明确重新冻结后复核。  
本轮复核 SHA-256（开始）：`18DBA9AEED6967B62D5E041F09B24C6DD1AA13DF8C0947D35724611582F4884E`  
本轮复核 SHA-256（结束）：`18DBA9AEED6967B62D5E041F09B24C6DD1AA13DF8C0947D35724611582F4884E`  
开头与结束 SHA 一致，与 Worker1 冻结声明一致。以下最终静态结论仅适用于该 SHA，不代表动态测试或浏览器验收。

## 最终静态结论（U03/U04）

- **U03：静态源码满足。** 三个调用点均进入同一异步渲染器并由其 POST `/api/daily-forecast`；图表点位和范围读取 P4a 快照字段，没有前端第二套 drift、中线或概率推理。
- **U04：静态源码满足本次审查要求。** request/forecast ID、generated_at、backend source/cutoff/anchor、重建状态及目标确认状态均有映射；复用状态缺失/空白显示“后端未提供 / 未知”。历史 K 线只在后端 anchor 是有效日期时显示，并按 anchor 截止；anchor 缺失或无效时历史 K 线数组为空并显示说明，不再回退 cutoff。

复核为只读静态核对。未运行测试、未发起 API 请求、未验证真实浏览器渲染。

## 中间候选记录：`1A823F793F01C1C25765006D39AF870A7E90C4C103AC63541E31D52EF04988C1`

该哈希已被本轮冻结候选替换，不是最终结论对象。该中间版本的两项 U04 观察是：`reuseLabel` 只检查 `typeof === 'string'`，没有 trim，空字符串会显示空白（旧 `:3254–3256`）；图表历史在缺少有效后端 anchor 时回退到 `snapshotCutoffDate`（旧 `:3217–3224`），无法保证历史不晚于 anchor。Worker1 随后报告修正这两处并冻结 `18DBA9…F4884E`，本报告下面只对该冻结版本下最终结论。

## U03 证据：三个调用点、POST 合同与图表数据

候选源码包含三个真实调用点（函数定义不是调用点；重试处理器是内部重试，非额外入口）：

| 位置 | 调用与模式 | 静态证据/结论 |
| --- | --- | --- |
| `stock_analysis_home.html:2645` | `await renderThreeDayScenario(..., forecastPanel, null, { code })` | 主日线面板进入公共渲染器；无显式 mode 时由范围是否非空推导 current/historical（`:3135–3143`）。 |
| `stock_analysis_home.html:4210–4213` | `await renderThreeDayScenario(..., { code, admission, mode })` | 报告导出明确区分历史区间与当前研判；将 admission 显式绑定本次 stock。 |
| `stock_analysis_home.html:4540–4543` | `await renderThreeDayScenario(..., { code, admission, mode })` | 列表展开明确区分历史/当前模式，并绑定本行股票 admission。 |

共用渲染器位于 `:3128`，POST body 在 `:3170–3174`，字段为 `code`、由证券代码映射的 `exchange`、本次 `request_id`、`mode`、`model_id='legacy-drift-b1-v1'`，历史模式另带 `anchor_date`；请求方式和 URL 在 `:3175–3178`。P4a parser `webui/services/review_orchestration_service.py:68–110` 要求有效 `code/request_id/mode/model_id`，历史模式要求 `anchor_date`、current 不允许该字段；候选 body 与该合同吻合。前端未发送原始 `input_snapshot`，由服务端 fetcher 建立输入合同；本审查不验证请求的运行结果。

收到 `{success,data}` envelope 后从 `result.daily_forecast` 读取快照（`:3179–3186`）。逐期卡片消费 `point_price`、`point_return`、`lower_scenario`、`upper_scenario`、`availability`、`reason_codes`、`label_state`、`target_resolution`（`:3225–3242`）；缺价显示“暂不可用”、缺边界显示“后端未提供情景上下界”，并明示“未校准”。`renderDailyForecastChart` 在 `:3086–3126` 从 `snapshot.anchor` 和 `horizon_results` 取得预测值；折线使用 `point_price`（`:3108–3109`），情景带使用 `upper_scenario/lower_scenario`（`:3110–3112`）。坐标范围只以实际收盘和后端点位定标（`:3095–3103`），不反推预测值/区间。不可用快照不会切换至前端估算（`:3261–3263`）。当前函数无 drift、中线外推或前端概率计算；页面声明点位/区间不是校准概率或买卖建议（`:3264`）。

**U03 静态判定：满足。** 结论限于稳定 SHA `18DBA9…F4884E` 的源码；没有运行态证据。

## U04 证据：身份、来源、cutoff、anchor、重建和复用状态

| 字段/状态 | 候选证据 | 判定 |
| --- | --- | --- |
| 请求/预测身份 | body 用唯一 `requestId`；展示响应 `result.request_id`（缺失才回退本地提交 ID）及 `snapshot.forecast_id`；无快照显示“未生成快照”（`:3166–3177`, `:3260`, `:3267`）。 | 两种身份有区分。 |
| 生成时间 | 优先 `snapshot.generated_at`，其次 `result.generated_at`，缺失显示“未提供”（`:3260`）。 | 有展示。 |
| source/cutoff | 后端 `input_ref` 由 `result.input_ref` 或 snapshot input ref 取得（`:3186`）；分别显示 K 线参考源和预测快照来源，截止优先 `snapshot.analysis_as_of`、再 input ref `data_as_of/last_bar_at`（`:3257–3260`, `:3265`）。 | 来源区分，缺项显示“后端未提供”。 |
| anchor | 只展示 `snapshot.anchor.date`/`snapshot.anchor_date`，缺失显示“后端未提供”（`:3258`）；不回退 UI 历史请求 anchor。 | 来源明确。 |
| reconstruction | `origin_mode` 及 `result.reconstructed` 的组合映射为历史重建/当前前瞻，否则显示“后端未提供”（`:3248–3253`）。 | 未从请求 mode 推断后端重建结果。 |
| 新建/复用快照 | `snapshot_reuse_status` 先 `trim()`，非空才展示原状态；缺失或空白回退“后端未提供 / 未知”（`:3254–3256`, `:3260`）。静态搜索在 P4a service/core/routes/repository 未发现该字段。 | 缺字段、空字符串和纯空白均显式呈现未知，不从 ID 或时间推断。 |
| 目标确认/标签状态 | 目标日期及 `target_resolution` 控制卡片和图标；日期缺失用“未来第 N 个交易日（日期未确认）”；标签有 mature/pending/unavailable/missing/ambiguous/unknown 映射，缺失也显示 unknown（`:3120–3121`, `:3227–3242`）。 | 未确认与缺失有明确状态。 |
| anchor 后行情排除 | `hasValidSnapshotAnchor` 要求 anchor 日期符合 YYYY-MM-DD 且可往返解析（`:3217–3221`）；只有为真时才筛选 `<= snapshotAnchorDate` 的最近三根历史行，否则 `chartHistory=[]`（`:3222–3224`）。展示 chartHtml 时 anchor 无效会附明确说明（`:3262–3264`）。 | 满足：无 anchor 不回退 cutoff，也不渲染历史行情点。 |

**U04 静态判定：满足本次审查要求。** 追溯字段均有消费；复用状态缺失或空白显式为未知；历史行情仅在有效后端 anchor 存在时显示，并严格过滤掉 anchor 后数据。

本轮复核确认此前 U04 的两个具体缺口已在稳定候选中修正；未发现需要追加的 U03/U04 最小修法。

## 先前基线记录（仅供差异背景）

任务卡冻结基线 SHA-256：`5D9FCBFCA14A6D0CFAC67791D87DC1A5AB36D8D1CC239AF917D233AF254827FC`。基线三处调用分别在 `:2609`、`:4293`、`:4612`，当时均本地计算 drift/中线/区间与历史频率。本次候选将该旧实现替换为上述 P4a 调用和响应消费。以下原始基线段落只保留背景，不能作为候选结论。

## 历史基线 U03：调用点与图表数据来源

在此基线中，三个真实调用点均把 K 线记录交给前端 `renderThreeDayScenario`，没有请求 `/api/daily-forecast`：

| 调用位置 | 基线代码 | 静态结论 |
| --- | --- | --- |
| `stock_analysis_home.html:2609` | `renderThreeDayScenario(selectedKline.records || [], selectedKline.source || '未知')` | 主日线视图沿用 `/api/stock-kline/...` 返回的记录和来源；本处无 P4a 请求/响应。 |
| `stock_analysis_home.html:4293` | `renderThreeDayScenario(records, klineSource, scenarioPanel, savedRange)` | 报告导出路径把已取回记录和历史区间传入前端推理；本处无 P4a 请求/响应。 |
| `stock_analysis_home.html:4612` | `renderThreeDayScenario(kline.records, kline.source || '未知', panel, savedRange)` | 单股展开路径由 `/api/stock-kline/...` 获取数据后直接前端推理；本处无 P4a 请求/响应。 |

前端仍自行生成价格和历史频率：`renderThreeDayScenario` 定义于 `:3093`，将 `rawRecords` 归一化并按历史范围过滤（`:3100–3110`），以历史收益构造 `mean5`/`mean20`（`:3180–3189`），以 OHLC 与收盘收益估波动（`:3190–3194`），再以 `drift` 构造 `mid`、`upper`、`lower`（`:3202–3205`）。图表和比较表消费这些本地数组（`:3211–3215`, `:3334–3342`），而非后端快照中的 `point_price` 和未校准情景带。函数还按历史三日区间计算上涨/下跌/平盘频率（`:3137–3150`），并做历史 walk-forward replay（`:3151–3178`）。现有文案将频率称为“历史上涨/下跌频率”、将回放称为历史检验且声明不代表未来胜率（`:3312–3313`），这降低了冒充本次预测概率的表述风险，但这些统计仍是前端重算，不能替代 U03 要求的唯一后端情景数据流。

**U03 基线判定：不满足。** 三处均未调新 API；图表价格/情景范围仍由浏览器基于历史 K 线独立推算。缺失/不可用字段是否有明确状态也未通过 P4a 字段消费逻辑实现，因为此版本没有 P4a 响应。

## P4a 快照字段合同（候选复核参照）

静态查看 `analysis/daily_forecast_service.py`，P4a 预测快照结构包含：

- 身份/时间：`request_id`、`forecast_id`、`identity_hash`、`generated_at`；另有 `code`、`exchange`、`origin_mode`、`schema_version`。
- 输入/锚点：`analysis_as_of`、`anchor.date`、`anchor.price`、`input_ref`、`model_ref`、`data_status`、`reason_codes`。
- 目标合同：`target_definition_version`、`target_contract`（含 `target_dates`、`target_resolution`、交易日历引用及 horizon 定义）。
- 每一期 `horizon_results`：`horizon_sessions`、`target_date`、`target_resolution`、`point_return`、`point_price`、`lower_scenario`、`upper_scenario`、`interval`、`availability`、`reason_codes`、`label_state`。
- unavailable 快照的每期 `point_price`、`lower_scenario`、`upper_scenario`、`target_date` 均为 `null`，`availability` 为 `unavailable`，目标为 `unconfirmed`；应展示明确不可用/未确认状态，不应从历史值补造。
- 可用情景的 `interval.method` 为 `legacy_uncalibrated_1sigma`，`nominal_coverage` 为 `null`，`calibration_n` 为 0，`interval_target` 为 `close_scenario_not_calibrated`；不能将它标成校准置信区间或概率。

字段证据：`analysis/daily_forecast_service.py:594–629`（unavailable 结构）；`:708–734`（目标确认合同及身份输入）；`:755–775`（未校准区间与逐期结果）；`:811–830`（成功快照字段）。接口路由静态注册在 `webui/robyn_app.py:2149`（POST）和 `:2171`（GET）；本基线模板没有接入它们。

## 历史基线 U04：可追溯性核对

| 任务卡要求 | 基线观察 | 候选复核要确认 |
| --- | --- | --- |
| 请求/预测身份 | 三个调用点传记录/来源，不传 `request_id` 或 `forecast_id`；函数输出未展示 P4a 身份。 | 页面展示本次响应的 `request_id`、`forecast_id`，且与正在显示的股票/请求一致。 |
| 生成时间 | 旧函数没有快照 `generated_at`；图表没有 P4a 生成时间。 | 展示快照 `generated_at`，不以浏览器当前时间冒充生成时刻。 |
| 输入数据 cutoff / 来源 | 主面板传旧 K 线源字符串；报告/展开路径也传 K 线源字符串。未显示 `analysis_as_of` 或 `input_ref` 中的截止时刻/来源身份。 | 显示并忠实映射后端 cutoff、数据来源及输入引用；缺项应标未知/不可用。 |
| anchor / 历史范围 | 前端用过滤后的记录自行选择 `anchorDate`/`latestDate`，并显示选定历史区间；并非 P4a 返回 anchor 的权威展示。 | 当前预测的锚点与价格来自快照 `anchor`；历史回看区间单独标识，避免混淆输入快照。 |
| 是否由历史输入重建 | 没有 P4a `origin_mode` 展示，也没有重建状态。 | 展示后端 `origin_mode` 或合同定义的 reconstruction 标志；不得根据 UI 路径推断。 |
| 原快照还是新生成 | 未展示快照持久化/重用状态或来源；三处函数只接收 K 线。 | 明确区分响应是原有快照、重建快照还是本次新生成；仅有身份字段不足以推断该状态。 |
| 目标日期确认 | 旧函数用历史实际后续记录日期或“未来第 N 日”绘图（`:3210–3215`, `:3344`），但没有消费 P4a `target_resolution`/`target_date`。 | 使用后端 `target_resolution` 和 `target_date`；未确认时显示“未来第 1/2/3 个交易日”，不编造日期。 |

**U04 基线判定：不满足。** 基线未向页面提供 P4a 请求/预测身份、快照生成时间、输入 cutoff 引用、重建标志、原/新快照状态或目标日历确认状态。页面已有的 K 线源和本地日期/区间说明不等价于这些后端快照元数据。

## 历史基线遗留建议（现按候选结果重新核对）

1. 让以上三个调用路径统一取得 `/api/daily-forecast` 响应，再把快照传给展示层；报告导出若属于历史回放，应使用明确的历史/重建模式并单独标识，不能直接复用当前请求标签。
2. 前端图表直接读取逐期 `point_price`、`lower_scenario`、`upper_scenario`；删除对当前预测的前端 drift、中线、情景带及伪概率二次推算。空值/不可用状态原样呈现，不作默认补值。
3. 将 `request_id`、`forecast_id`、`generated_at`、`analysis_as_of`/`input_ref` cutoff 与 source、`anchor`、历史输入重建状态、快照新旧状态及 `target_resolution`/`target_date` 连同展示上下文呈现，并把 historical replay 统计保持为独立历史说明。

## 审查边界

本轮只读检查源码，没有运行测试、发起 API 请求或启动服务。结论仅为静态源码审查，不能替代任务卡要求的动态测试和页面行为验收。报告保留冻结基线作为差异背景。
