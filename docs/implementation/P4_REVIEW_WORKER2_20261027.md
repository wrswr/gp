# P4a 数据截止、历史子集与资格/失败语义静态审查（Worker 2）

日期：2026-10-27（Asia/Shanghai）  
范围：完整阅读 `INTEGRATION_P4_TASK_CARD_20261027.md`；只审 P4a 当前/历史截止、P1 子集合同、P3 输入资格和失败语义。P4a 独占服务文件当时不存在，故对现有 P1/P3/Kline 依赖做静态可落地性核对；没有声称审过 P4a 实现。未改源码、未运行测试/服务、未访问真实供应商/模型；P4b/P5+不在本报告范围。

## 观察快照

P4a 实现文件 `webui/services/review_orchestration_service.py`、`P4_IMPLEMENTATION_WORKER1_20261027.md` 不存在。故当前还没有可对照任务卡冻结哈希的 P4a 服务源码。

只读依赖源码观察哈希：

- `webui/services/kline_service.py` `6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B`
- `webui/services/kline_default_adapters.py` `4C1D178E2385CF4423D3336A6BE04506FA3B175C49D448E942CAEB756D32B5FB`
- `analysis/quant_contracts.py` `2E993552F7587EEE1EAB80150ED45E2C5492147C281DEDC3574F2783D020E76C`
- `analysis/daily_forecast_service.py` `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`
- `analysis/factors/daily.py` `83CA695BF3CE2D0A2B26248A384372B5D706B153ABC37F70E246D89570320A0E`

## 任务卡前置可落地差距

1. **默认当前线上检查是 fail-closed 阻断路径，不是已可用的线上取数路径。** 任务卡要求每个 current 请求强制 `force_refresh=true, purpose=current_review`。现有 `build_default_stock_kline_service` 明确不注入 trusted timeline 或 range-provider capability，并说明 current_review 会在缓存/网络前阻断（该文件1–8、17–31行）。`StockKlineService._get_payload_impl` 虽把 current_review 强制成刷新（`kline_service.py:1393–1404`），但 `:1454–1480` 在无可信时间线/完整分页来源/W0许可时直接返回 unavailable，早于cache/provider读取。因而默认core可诚实返回不可用，但无法声称每次都做了供应商在线检查或能产出current预测；后者必须留待明确注入且获授权的适配器，不能靠改资格门补猜。
2. **现有Kline响应没有仓储/合同代码显式声明 `provisional`。** `StockKlineService`返回路径未见顶层`provisional`字段；P1 builder只从payload读取，缺失就输出`null`（`quant_contracts.py:150–201, 478–515`）。P3输入门将任何非`false`（包括unknown）拒绝；prospective还要求P1 `analysis_allowed=true`、`purpose=current_review`、`completeness=complete`（`daily_forecast_service.py:239–251`），retrospective虽不要求analysis_allowed，仍要求`data_status=available`及`provisional=false`（`:242–245`）。当前默认链路因此不能凭新鲜时间戳把bar终态推成已完成。P4a必须保留unknown并返回具体unavailable，除非有上游可核验的完成证据；不得补`false`。
3. **历史抓取目前不是任意日期范围接口。** `StockKlineService.get_payload`使用`limit`而非start/end范围，且限制30–500（`kline_service.py:1351–1409`）。任务卡允许首期要求显式`anchor_date`，因此能否服务该日期取决于该日期实际出现在最多500条已取样记录中；更老、缺失或无法精确截到该日期时应明确unavailable，不得静默选邻近bar。若仍保留history range输入，需在冻结前明确范围到记录的解析合同；当前卡允许先限为anchor_date，避免扩写为未定义通用历史接口。
4. **P1有可复用纯builder，但历史切片必须先重建完整payload。** `build_kline_input_contract`按实际`records`计数，保留行序，基于本次payload的code/frequency/source/adjustment与canonical records算hash（`quant_contracts.py:150–157, 203–211, 423–471`）。所以P4可以先过滤`date<=anchor_date`再调用builder；不可复制全量`input_hash`或只改`record_count/last_bar_at`。P3也会重新检查行数、严格升序、所有bar不晚于anchor、末bar日期等于anchor及P1 hash（`daily_forecast_service.py:278–334`）。但是P4服务不存在，当前不能确认实际调用顺序已先切片、再建合同、再交P3。
5. **资格与呈现/研究结果必须分离。** P1 `display_history`不授予analysis资格；P3 `retrospective_reconstruction`仅略过`analysis_allowed`门，仍需可用数据、已完成日线和可验证输入合同。当前有效行情事实不可因推荐资格/旧评分为0而清空，反之P1 unknown/unavailable也不能把旧结论作为本次成功结果。P4a应返回结构化data_status/reason_codes与空的本次分析结果，并保留成功取得且有效的事实；旧结论清理属于P4b，不在此审查。
6. **API响应合同仍未冻结。** 任务卡指定错误HTTP状态/错误分类，但精确`success/data/error` envelope 要在测试冻结前对齐`_json_response`（P4卡约定此事）；实际 `_json_response` 只做JSON-safe转换和序列化，不固定任何envelope（`robyn_app.py:166–172`）。实现/测试开写前应登记一个稳定的当前/历史/数据失败/模型不可用/仓储失败映射；合法请求但资格或模型不适用必须是结构化unavailable，不能误报401、成功或persistence已保存。此项是卡上明确留给冻结前的决策，不应由本审查自行补字段猜测。

## 当前/历史边界核对

- current: `purpose=current_review`触发现有强制刷新，并由P1核验可用性、来源、完整性、截止和final bar资格；但默认组装暂缺支持current_review的时间线/精确分页capability，且没有明确`provisional=false`来源证据。因此静态可确认的是失败关闭路径，不能确认成功预测路径。
- historical: task card 的切片式定义和P3逐行截止校验可对齐；历史来源/复权/观察引用必须留存，`origin_mode=retrospective_reconstruction`不能借分析授权冒充prospective。历史`analysis_as_of`、provider `data_as_of`、`received_at`与anchor应保持不同字段语义；今天重新抓到的历史行不等于当时可得输入。
- 日历缺失：按P3既有合同目标日期应保持null/unconfirmed并保留offset，不用工作日或本地布尔日历推造。此点是既有P3服务边界，P4不得绕过。

## 审查状态 / 后续闭环

本轮是任务卡与既有依赖的可落地性差距检查，不是P4a验收。P4a service、精确request/response schema、hash冻结和测试文件尚未出现；因此不能对实际实现给通过结论。最小下一步是由唯一写者/组长在`baseline_ready`前登记构造/函数接口与响应envelope；写者冻结后再按同一范围对真实P4a diff/hash复核。此报告不改变阈值、来源顺序、授权/日历门，也不建议启动P4b或P5+。
# P4a 编排实现静态复核补充

## P4a 编排实现静态复核（观察快照；2026-10-27）

实现文件现已出现，当前观察 SHA-256：9DC568A24CE089A533808C58779444AB3F2C9F6D4D72C4F44F69B8D78DDDA723。该文件时间戳为 09:49:21；未见 P4_IMPLEMENTATION_WORKER1 报告、core/Robyn 接线或冻结测试，故这是在写者最终冻结前的静态观察，不是最终源码审查/验收。只读核查，没有运行代码。

### 阻塞性接口差异（需写者在冻结前对齐）

1. P3 input key 不兼容。编排构造 input_snapshot 写入 bars: records（service行230–238），但冻结 P3 DailyForecastService 只读取 input_snapshot.get("records")（analysis/daily_forecast_service.py:278–280）；实际调用将触发 daily_records_missing，且当前没有捕获 predict()异常并转结构化错误（行245–251）。因此任何到达此处的 current/historical 请求都不能成功预测/留档。
2. origin_mode 值不兼容。编排传 current（行207–208），P3只接受 prospective 或 retrospective_reconstruction（P3行239–241），故当前路径会先触发 origin_mode_unsupported。按任务卡当前模式应映射到 prospective，历史映射到 retrospective_reconstruction。
3. 当前锚点取系统日期而非最后已完成日线日期。current下 analysis_as_of=now.date()（行207–208），然后该值被传为P3 anchor_date（行230–238）。P3要求末条记录日期严格等于anchor（analysis/daily_forecast_service.py:313–317）。非交易日、盘中、或最新可用完成日线早于今天均会拒绝；反之把系统日期当输入截止也会误述数据截止。应以经P1校验的实际last_bar_at/锚点行日期确定预测anchor，generated_at/请求观察时间独立记录。
4. 证券交易所缺省与任务请求合同未闭环。P4卡POST body列code/request_id/mode/model_id，未要求exchange；实现将exchange作为可选字段且不按代码猜（行133–137），但P3拒绝空exchange（analysis/daily_forecast_service.py:260–261）。当前未见可靠交易所解析源或请求必填裁决；合法的卡内请求在P3处失败，需在服务/API合同明确由可信映射取得，或将exchange纳入冻结请求schema。不得静默猜交易所。

### 数据截止、历史子集和资格边界

- current路径显式force_refresh=True, purpose=current_review（行140–151）；fetcher包装器被调用会记录fetcher_invoked=True，而_explicit_provider_state对未明示实际请求状态默认unknown，不会把包装器调用冒称供应商网络已发生（97–108、141–151行）。此处符合主管补充语义；但当前默认Kline adapter在无timeline/capability/授权时会fetch前阻断，P4包装结果须继续透传该具体gate与not_attempted，不能把它说成线上刷新。
- current在P1 analysis_allowed非true时停止在因子/P3之前，并保留P1原因和少量input_ref（行177–195）；这符合无准入不调用模型/因子的失败关闭方向。检查的是P1 current资格，不应把未知复权/未完成bar补成false。
- historical先对records筛date<=anchor_date并要求最后选中行日期等于anchor，再对切片payload重新调用P1 builder（行209–224），所以没有复制全量hash再改数量的表面做法。P1 builder会按实际行重新计数/哈希；不过紧接着代码手改其派生合同analysis_allowed、analysis_scope（行223–226），且传给P3时analysis_as_of=anchor_date被当成预测anchor，同时真实重建生成/观察时间仅在generated_at=now，需与P3冻结模板对账，避免覆盖/混淆analysis_as_of与输入data_as_of/received_at。P3要求provisional is False且data_status=available，历史模式也不会豁免这两门（P3:242–245）。
- 对历史不完整/data_status != available、provisional未知/true、缺少P1完整输入引用等情形，当前服务仍会运行因子并调用P3（行177–251）；P3可能抛出校验异常，服务没有将其结构化为unavailable。这既有不必要计算，也会把请求变成未处理异常，而非任务卡规定的结构化失败。进入P2/P3前需做明确资格检查/捕获合同拒绝，但不得放宽P3门。
- _date_value只取字段文本前10字符并用正则形状判定（行292–300）。P1重建最终会进行日期解析，但历史筛选前的值可能是非法或别名冲突字符串；应让严格P1/日历日期解析先拒绝歧义/非法值，不能让宽松切片语义决定锚点资格。

### 当前交付/限制

截至本次复核，webui/services/review_orchestration_service.py存在（上述观察SHA）；P4_IMPLEMENTATION_WORKER1_20261027.md、tests/test_review_orchestration_service.py、tests/test_daily_forecast_api_contract.py不存在；webui/core.py和webui/robyn_app.py仍与冻结before hash一致，尚无薄接线/API路由。因此P4a未达到可端到端审查状态。建议写者冻结前关闭上述P3接口和值不匹配、锚点与交易所解析/请求合同问题；其后我再按最终hash复核本分工内的数据截止、子集与资格语义。测试由组长单runner执行，本审查不运行测试。
# P4a 最新观察版本复核补充

## P4a 最新观察版本复核补充（2026-10-27 09:51）

编排文件在审查期间有更新。当前 SHA-256 为 B4F579BC981694A7AE8F1DDCDF7AD4D7AB2C866EAE204CC71A8D2911594C3A41（315行，时间戳09:51:48）。以下内容针对这个观察快照；未收到写者冻结声明，仍不是最终冻结复核。

### 已关闭的上一观察差异

相较上一观察版本，当前 P3调用已改为 records，并将当前mode映射为 prospective、历史映射为 retrospective_reconstruction；预测锚点当前取 contract.last_bar_at，而非直接使用系统日期。当前资格失败会在调用P2/P3前阻断，P3异常被转换为 unavailable，符合失败关闭方向。上一节列出的 bars/records、origin_mode=current、system date作为anchor 三项差异已在此观察版本消失。

### 当前仍需裁决/修正的本范围问题

1. **证券交易所通过代码前缀推断，且会错分920xxx。** _exchange（96–103行）将所有6/9/5开头映射SSE、4/8映射BSE；920xxx代码会落到SSE，虽然该前缀属于北交所新代码段。与此同时9开头历史上也有上交所代码，不能安全地把所有9改成BSE。P4请求卡没有要求exchange，故目前实现依赖未经来源标明的硬编码推断。此字段会进入P3快照和calendar supplier；必须由明确受控的证券身份映射/调用合同解决，或将其作为不确定原因阻断，不能以本地前缀推断宣称验证了交易所。另P3b成熟标签身份门当前仅支持沪深；即使快照允许BSE，成熟标签链也不应被描述为北交所已支持。
2. **历史切片会先静默丢弃日期无法解析的记录。** _record_date（106–114行）对日期文本只取前10字符并做格式正则；history slice（210–230行）仅保留解析出日期且<=anchor的记录。若输入中有缺失/非法日期行，行会在调用严格P1 builder前被丢弃，重建的record_count/input_hash就不再代表原请求记录的完整可核验子集。这使“按P1纯builder重建”虽避免篡改hash/计数，却掩盖了被过滤的原始坏行。应先验证所有候选输入行日期结构，遇坏行拒绝该请求/子集；再对合法的>anchor未来行按任务卡进行截止剔除。不能把无法解析日期当成未来行或普通缺行。
3. **当前现有P1无分析准入时可区分gate，但失败回复缺少实际供应商请求状态。** 当前service在payload返回后检查analysis_allowed（248–257行）；但它没有将fetcher_invoked/provider_request_state/gate_state放入结果（293–305行），本层也无法从fetcher wrapper调用推断供应商实际请求。若Robyn/core薄接线或fetcher适配层负责该字段，则需在最终API合同/报告确认实际not_attempted/attempted/unknown来源；否则不能满足主管要求区分wrapper调用与网络请求。此项待看实际core/Robyn接线，当前接线文件仍与freeze hash一致。

### 当前可见交付

截至复核：编排service文件存在（上述观察SHA）；P4实现报告和两个P4a测试文件尚不存在；core/Robyn尚未改动。因此P4a无法作实现冻结结论或端到端确认。本审查只覆盖数据截止、历史子集、资格/失败语义；无代码修改、无测试。
# 接线同步观察

## 接线同步观察（2026-10-27 09:52；仅记录直接影响数据调用）

P4a core/Robyn 文件已开始改动，观察哈希：core 1BABED9866B23385B25ED29E086CD4A6C6A5AC57D999BA4A6AB7CF10FF8068E0；Robyn 4BCF34704DE6BE75BA9542C905D86E8789676BCFCE04E44034BADF5459C2C9EA。下列接线不一致属于工人3/组长固定API合同复核范围，我在此仅作阻塞提示：

- core.py 存在两组同名 build_review_orchestration_service/run_daily_forecast/get_daily_forecast 定义（约4321起及4375起）；后面的定义覆盖前者。最终 build_review... 将 STOCK_KLINE_SERVICE 对象原样传给 kline_fetcher，但当前 B4F... 服务构造器要求 kline_fetcher callable（service:37–51），不会自动调用对象的 get_payload；且 core最终入口调用service.analyze()/get()，当前服务公开的是run_review()/get_forecast()。当前默认API因此存在构造/调用接口不匹配，可能在进入实际K线获取前失败。
- 这也意味着不能将当前状态标成“fetcher包装器已调用”或“供应商请求attempted”；根据实际分支，这时是接线失败、供应商请求未发生。具体状态由单一core seam修正并由组长固定用例验收。

实现服务仍处于观察快照状态；未运行测试验证以上运行时行为。

## P4a 最新冻结候选只读复核（2026-10-27）

依据 `docs/implementation/INTEGRATION_P4_TASK_CARD_20261027.md`、`docs/implementation/P4A_IMPLEMENTATION_WORKER1_20261027.md`、`docs/implementation/P4_IMPLEMENTATION_WORKER1_20261027.md` 和 `lab_tmp/p4_integration_20261027/P4A_TEST_PREP_LEADER_20261027.md`。本节仅复核隔离工作区磁盘快照；不运行测试/服务、不发网络请求、不改源码。

### 实际哈希与冻结声明

本次观察到：

| 文件 | 磁盘 SHA-256 | 声明/预期 | 结果 |
|---|---|---|---|
| `webui/services/review_orchestration_service.py` | `37797F644D47ED1A4EB47E0BC4B1AE09E9DA6BDD56B3427C7410F8844C9DD05C` | 此次复核指定值 `805B3E46…`；P4A 实现报告表列值 `72F63755…` | 不匹配；实现报告不是当前磁盘服务版本的哈希绑定冻结记录 |
| `webui/core.py` | `B395CDDAA8CEEB11B30674A4A9E69F2D4BB7A678C0E6A1ED20B3BA017769B97C` | 预期/实现报告同值 | 匹配 |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` | 预期/实现报告同值 | 匹配 |

P4A 报告本身还声明“未运行测试，待组长按冻结单 runner 验收”。其所列 service SHA 与当前文件不同，且 P4 早期报告已自行标注为过时；因此当前只能给出最新磁盘快照的静态复核，不能把旧报告的候选状态称为已冻结或已验收。哈希/时间不一致应先由唯一写者重新发布最终哈希绑定记录，测试 runner 仍须等待审查闭环。

### 数据截止、P1 gate 与历史切片

1. 当前路径的截止锚点来自 P1 contract 的 `last_bar_at`，历史路径要求显式 `anchor_date`；历史行先经过日期歧义/格式检查，再仅保留 `date <= anchor_date`，且切片中必须含锚点行。由切片 payload 调用 P1 builder 重建 contract/hash/count/last-bar；不会把未来行带入 P3 的输入身份。有效切片时还保留原始来源、复权、接收时间、provisional 等元数据（在顶层缺失时回填自原 P1 contract）。不支持日期无效行静默丢弃：无效/歧义日期会使历史请求失败关闭。
2. 对 `mode=current`，当 `analysis_allowed` 不为 true 时，`quant_evidence` 保持 null，因子计算器与 P3 均不调用，结果为 blocked；这是 P4a 测试准备文件明列的门禁合同。此处是数据/分析准入，不是“正式推荐分数”门。另一方面，只要 P1 合格，P3 自身因模型/复权/目标日历等原因不可用时，服务仍保留本次 P2 因子事实与 P3 不可用原因；这符合任务卡“推荐资格独立、低分/看跌不隐藏事实”的意图。不要把这两类 gate 混写。
3. 当前模式的 P1 failure reason 与 provider request state 被区分：包装器调用不能单独证明供应商请求已发生；早期 P1 阻断可标 `not_attempted`，证据不足为 `unknown`。代码层只能确认这些状态的传播设计；真实供应商刷新/授权/数据可得性仍未验证。
4. 交易所由请求显式输入并限于 `SSE/SZSE/BSE`，未提供时保留 `unknown`，未见按代码前缀猜测。传给 P3 的 exchange 为 `unknown` 时应维持不可用/未确认语义；该输入不构成证券主数据或供应商交易所映射的验证。

### 当前审查结论与验收边界

- 静态实现对本次指定范围（current 失败门、历史严格 cutoff 与 P1 子集重建、来源/复权/观测元数据保留）未发现新的阻塞性逻辑差异；这只是代码阅读结论，仍需固定的单 runner 测试验证断言和实际路由。
- P4A 测试准备报告仍明确禁止在源码冻结/三项审查闭环前运行测试。当前 P4A 实现报告声明未跑测试，且其 service SHA 过期；本次未找到最终哈希对齐后的验收报告，故通过状态为 **未验收**。
- 不把静态核查称为预测准确率验证。该 P4a 路由/仓储工程用例本身不测 5 分钟方向命中率、概率校准或交易收益；主项目目前亦未出现新的成熟预测评估产物。

## P4a 指定最终候选复核更正（2026-10-27）

按主管指定的最终候选重新检查后，下面结论取代本报告上一节中针对 service SHA `37797F64…` 的状态判断。旧 `37797…` 哈希及当时“尚未冻结”的描述仅作为审查过程历史记录，不代表本次实际复核对象。

### 复核对象哈希

| 文件 | 当前 SHA-256 | 与本次指定值 |
|---|---|---|
| `webui/services/review_orchestration_service.py` | `2AC439D17D37CF5AB1B1CA6D875926E1DC379F2041AA487CF08A5B8D8797F478` | 匹配 |
| `webui/core.py` | `B395CDDAA8CEEB11B30674A4A9E69F2D4BB7A678C0E6A1ED20B3BA017769B97C` | 匹配 |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` | 匹配 |

### 本次限定检查

1. **当前 P1 门：**仅当 `mode=current` 且 `contract.analysis_allowed is not True` 时设置 `p1_current_blocked`。此条件会阻断 `factor_calculator`，随后进入 blocked 状态，不调用 P3；原 P1 `reason_codes` 被并入结果，并加入 `current_review_p1_qualification_not_satisfied`。因此“current P1 准入失败不算因子、不预测、保留原因”在静态代码路径上成立。P1 `analysis_allowed` 合格时，进入因子计算；其后 P3 不适用仍会保留因子证据，与正式推荐资格分离。
2. **历史截止：**`mode=historical` 先对所有 records 调 `_historical_dates_are_unambiguous`；坏结构、缺日期、日期格式/日历日期无效或 date/timestamp aliases 不一致时直接返回 `historical_record_date_invalid_or_ambiguous`，不会被过滤后静默消失。所有输入行日期合法后才筛选 `date <= anchor_date`；切片必须非空且最后一条日期等于锚点，否则以 `historical_anchor_not_present_in_records` 返回 unavailable。然后仅对切片 payload 调用 P1 builder 重建合同，不把 future rows 纳入 P1 hash/count/last-bar。P1 返回的历史分析准入仍依 display_history 合同表达，不被改写成 current eligibility；P3 输入使用 `retrospective_reconstruction`。
3. **缺交易所：**请求未给 exchange 时解析结果为 `None`，身份状态为 `unknown`。若 P1 行情数据合格，服务仍计算并返回可用的 `quant_evidence`；同时不猜交易所、不调用 P3 正常预测路径，而构造三期限均为 null/unconfirmed 的 unavailable snapshot，原因 `identity_unconfirmed`，预测身份字段 `identity_validation=unknown`。外层 `validation_status=unavailable`、`gate_state=model_not_applicable`、`success=false`；API 映射为 HTTP 503，响应 error.code 取 gate_state 且携带 reason_codes。显式提供的交易所只标 `caller_asserted_unverified`/`unverified`，不是已核验的证券主数据事实；calendar supplier/P3 才继续校验其下游适配。
4. **原因语义：**P1 gate 的原始原因和服务补充原因分层保留；缺交易所明确为 `identity_unconfirmed`，不泛化成 `unauthorized` 或伪造 fetch failure。无法证明供应商实际请求时仍按 payload/contract evidence 返回 `unknown`，明确的早期 P1 gap 才是 `not_attempted`。缺交易所本身并不抹掉已取得且 P1 可用的行情事实。

### 结论与限制

对本次限定的当前门、历史 cutoff/重建、缺交易所处理和原因语义，静态路径与 P4 任务卡的关键分离原则一致；未发现新的阻塞性差异。此结论仅为读取当前指定哈希源码后的静态审查，不验证运行时、P1/P3 的既有合同测试或真实供应商行为。未运行测试/服务、未发网络请求、未改源码；P4a 是否整体通过仍以组长对实际冻结测试与验收报告的配对结果为准。

## P4a 冻结服务与新增测试的 P1/历史/未知状态合同核对（2026-10-27）

本节按新委托复核当前服务与新增测试；仅静态读取文件，未执行测试。

### 实际文件哈希

| 文件 | SHA-256 |
|---|---|
| `webui/services/review_orchestration_service.py` | `2AC439D17D37CF5AB1B1CA6D875926E1DC379F2041AA487CF08A5B8D8797F478` |
| `tests/test_review_orchestration_service.py` | `62A5784164D6F345E235A6BBA6951993C75B895377D8BC0C147B0E76318C1A26` |
| `tests/test_daily_forecast_api_contract.py` | `3207880119760B7E97AC60E8A9AC61E6490CCF26B10A9AEFECBAE7641EB310D0` |
| `docs/implementation/INTEGRATION_P4_TASK_CARD_20261027.md` | `1CE0FEF221D9794F444F9E6D3A88E9CD8AEF52964808E70A077A8882740C5260` |

以上均为本次审查时读取到的完整 SHA-256。

### 一致项

1. **当前 P1 gate 失败关闭：**服务 `review_orchestration_service.py:347-361` 只在 `mode=current && analysis_allowed is not True` 时设置当前资格阻断，并将 `quant_evidence` 保持为 null；后续不进入 P3 分支，保留 P1 reasons 并加 `current_review_p1_qualification_not_satisfied`。测试 `test_review_orchestration_service.py:223-243` 检查 factor/P3/repository 调用数为 0；API 测试 `test_daily_forecast_api_contract.py:189-222` 检查 503、`gate_blocked`、`not_attempted` 及原始原因保留。与任务卡第 21、24 节的当前资格门一致。
2. **历史截断顺序：**服务 `review_orchestration_service.py:271-330` 对全部输入行做日期结构/别名一致性验证，先拒绝 invalid/ambiguous 行；随后筛 `date <= anchor_date`，并要求切片末行等于 anchor；再调用 P1 builder 重算 hash/count/last_bar。测试 `test_review_orchestration_service.py:271-311` 覆盖 future rows 排除、哈希/count 重建、坏日期和缺失锚点拒绝。该顺序符合任务卡第 22 节，不会把未来K线带入模型合同，也不会先静默丢弃非法行。
3. **`provisional` 与 adjustment 不被猜补：**服务历史重建只在 payload 顶层键缺失时从原 P1 contract 恢复 `provisional`、`price_adjustment` 及 adjustment evidence（`review_orchestration_service.py:311-329`）；显式 None/unknown 不被替换为 false/qfq。P1 builder 将 `provisional=None` 记为 `bar_completion_unknown`、true 记为 `records_provisional`，将未知 adjustment 记为 `price_adjustment_unknown`（`analysis/quant_contracts.py:174-182,414-420`）。P3 要求 `provisional is False` 且 adjustment 已知（`analysis/daily_forecast_service.py:244-268`）。现有 API 测试覆盖 `provisional=True` 与 `price_adjustment=unknown`（`test_daily_forecast_api_contract.py:261-285`），其期望都是模型不可用且保留 input_ref 原值/原因；没有看到实现把这些值强行规范成已完成/前复权。
4. **因子事实与预测适用性分离：**若数据可用且 P1 当前准入通过，服务先算 P2 因子（`review_orchestration_service.py:347-350`）；其后若 P3 因 provisional/adjustment 等验证失败，响应仍保留 `quant_evidence`，预测 unavailable。这与任务卡第 21、24 节“预测门不隐藏有效行情事实”一致。当前测试验证 unavailable/reason，但尚未明确断言这类分支 `quant_evidence` 必须保留。

### 一项明确不一致：缺 exchange 的预测响应形状

- 服务 `review_orchestration_service.py:362-403` 在 exchange 缺失时正确保持 `exchange_identity_status=unknown`、`identity_validation=unknown`，加 `identity_unconfirmed`，生成三期限 null/unconfirmed 的本地 unavailable 字典，且不调用 P3，也不持久化（`persistence` 仍是 `not_attempted`）。
- 但两份测试要求 `daily_forecast is None`：单测 `test_review_orchestration_service.py:314-327` 第 326 行；真实 P3/repository 测 `:330-364` 第 360 行。当前代码此分支令 `snapshot` 为 dict，随后直接在 `:484` 返回 `daily_forecast=snapshot`，所以静态预期不一致；不能在未运行测试时声称该测试通过。
- **最小修正建议：**按任务卡第 24、26、31 节所要求的“结构化 unavailable + identity unknown + target date null + 明确原因”保留服务返回字典，并将两处测试改为检查 `daily_forecast.data_status == unavailable`、`forecast_id is None`、`reason_codes` 含 `identity_unconfirmed`、三个 horizon 的 target/point 均 null，且 repository 无写入。这样既不猜交易所，也不丢失明确不可用解释。如果 API 合同最终决定无合法身份时必须令 `daily_forecast=None`，则应反向调整服务只返回顶层 identity/reason；两者必须冻结为唯一合同再验收。

### 未覆盖点与结论边界

- `provisional=True` 和 adjustment unknown 已有 API 用例；`provisional=None`/payload 缺失该字段的 P1 输出（`bar_completion_unknown`）、历史重建保留顶层显式 None 与 P1 contract 原值的组合，未见独立断言。建议至少增加一个纯合成用例确认 null 不会被转成 false，P3 不产出可用预测，而 P1 可用事实是否展示按任务卡分离保持。
- 当前 P1 gate 测试把 `available=False` 与 `analysis_allowed=False` 同时设置，未单独构造“数据结构 available、但仅资格 gate 失败”的路径。实现条件检查是直接的，但独立用例能防止 fetch/data unavailable 分支掩盖资格阻断行为。
- 本次审查不是验收；测试文件哈希只证明审查时内容身份。未运行 pytest、Robyn 或供应商访问，也未修改源码/测试。唯一具体合同不一致为缺 exchange `daily_forecast` 形状；最小修正如上，交由测试唯一写者/负责人决定并在冻结后验收。


## P4a O01/O04：current 强制刷新、provider 请求证据与 P1 contract 复用（2026-10-27）

本节为最新委托的只读复核；未改源码/测试，未执行测试或服务。

### 审查文件 SHA-256

| 文件 | SHA-256 |
|---|---|
| `webui/services/review_orchestration_service.py` | `2AC439D17D37CF5AB1B1CA6D875926E1DC379F2041AA487CF08A5B8D8797F478` |
| `webui/core.py` | `B395CDDAA8CEEB11B30674A4A9E69F2D4BB7A678C0E6A1ED20B3BA017769B97C` |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` |
| `tests/test_review_orchestration_service.py` | `F2B9C340B1DD9888D3CF37B72695059AED7A58E9E9D624B4D380939C2B876139` |
| `tests/test_daily_forecast_api_contract.py` | `038D2C09ADE311EA639BACCA86108C2C6A57E3B004C8222617FAB03710975975` |
| `docs/implementation/INTEGRATION_P4_TASK_CARD_20261027.md` | `1CE0FEF221D9794F444F9E6D3A88E9CD8AEF52964808E70A077A8882740C5260` |

### 结论与证据

1. **current 的 fetcher 调用参数符合 O01。**`review_orchestration_service.py:174-188` 由 `_fetch` 在 `mode == "current"` 时传入 `force_refresh=True`、`purpose="current_review"`；`run_review` 在 `:218-229` 将 `fetcher_invoked=True` 作为 wrapper 已调用的记录。P4 卡 `INTEGRATION_P4_TASK_CARD_20261027.md:21` 要求 current 每次走现有 fetcher 并强制刷新，避免缓存/模型绕过在线检查。API wiring 由 `core.py:4321-4339` 将 `STOCK_KLINE_SERVICE.get_payload` 注入服务，Robyn current API 由 `robyn_app.py:2149` 起的 route 调用 core daily forecast 流程。
2. **wrapper invocation 与 provider 请求状态是分开的，但状态证据偏保守。**`_provider_request_state` 位于 `review_orchestration_service.py:107-122`：已知 P1/preflight gap 映射为 `not_attempted`；`range_coverage.latest_refreshed is True` 才映射 `attempted`；其余为 `unknown`。这避免把服务 wrapper 被调用误报为上游请求。K线 adapter 在 `kline_service.py:1397` 起的 current path 会强制刷新；真实 range callback 与成功返回/写入观测在 `:680-732` 附近处理。成功刷新最新预期 bar 是“provider-derived refresh 成功”的正证据，但它不是独立的 transport-level 请求尝试记录。若 provider callback 被调用后超时、报错、返回空/无效行，`latest_refreshed` 为 false，orchestrator 只能给 `unknown`，因此有意低报实际 attempt；若“已请求”语义指远端收到请求，单凭本地 callback invocation 仍不能证明远端 receipt。
3. **P2/P3 使用同一份 P1 contract。**current 路径解析一次 P1 contract；P2 在 `review_orchestration_service.py:347-350` 收到该 contract，P3 的 input snapshot 在 `:408-420` 复用同一 contract。历史路径只在截止切片后重建一次 contract（`:311-334`），随后 P2/P3 共用该结果。单测 `test_review_orchestration_service.py:151-174` 名为 `test_current_forces_fresh_review_fetch_and_shares_exact_p1_input`，逐项断言 current fetch kwargs、`fetcher_invoked`、provider state，并断言 P2 factor contract、P3 `input_contract` 与 payload contract 相等。该断言验证语义相等（`==`），没有要求 Python 对象身份相同；就 P1 contract/API 语义而言已足够。历史分支的 P2/P3 contract 配对缺少同等级的直接断言，尽管实现路径是共享同一变量。

### 测试覆盖与最小改进

- current orchestration 用例覆盖 `force_refresh=True`、`purpose=current_review`、wrapper 调用与成功 provider-state `attempted`，并覆盖 P2/P3 contract 相等；current P1 阻断用例 `test_review_orchestration_service.py:223-243` 覆盖 `not_attempted` 及跳过 P2/P3。API contract 用例 `test_daily_forecast_api_contract.py:129-146` 检查 route 到 core/service 的 fetcher 参数，`:189-222` 检查阻断响应。
- 现有合成成功 payload 将 `latest_refreshed=True`，所以证明的是编排器的状态映射，不证明真实 provider transport 层实际发出请求。建议在独立后续验收补充三类合成分支：preflight block → `not_attempted`；callback 已调但失败/空结果 → `attempted`（若字段命名仅表示调用尝试）或保留更细的 `attempted_failed`；成功刷新 → `attempted/succeeded`。最小实现是在 adapter/provider callback 边界显式输出 attempt evidence/state，并让 orchestration 优先读取该字段，`latest_refreshed` 保留为成功刷新证据；若语义要求远端收到则需 transport 层观测。不得把它与现有 `fetcher_invoked` 合并。
- 若 O04 要求测试证明历史 P2 与 P3 一定消费相同 P1 contract，建议在历史用例分别捕获两者的 contract 并断言相等/hash 相同。若验收要求字面同对象，再断言 `is`；当前 P1 “输入合同一致”语义并不要求对象 identity。

### 限制

静态审查未执行测试，也未发起真实供应商请求；不能据此确认运行时 provider 是否收到 current 请求、供应商时间戳/市场覆盖是否正确。当前看到的主要缺口是失败 callback 的 attempt 证据未单独表示，以及历史 P2/P3 配对测试断言缺失；所见 current 路径参数与 contract 复用实现符合 P4 卡要求。

## 主管确认的 P2 异常边界风险（待修复后增量复核）

主管已确认 `factor_calculator` 异常当前未被服务捕获，可能从 orchestration 路径逸出为无结构 HTTP 500，丢失本次行情与统一错误 envelope。Worker1 正按唯一写权限进行最小修复；本审查者不改源码或测试。

此风险记录对应本报告 O01/O04 复核时冻结的原始 service SHA-256 `2AC439D17D37CF5AB1B1CA6D875926E1DC379F2041AA487CF08A5B8D8797F478`。O01/O04 关于 current fetch 参数、provider 状态证据和 P1 contract 复用的结论仍严格限定于该哈希，不因后续 service 改动而追溯改变。待 Worker1 提供新 service hash 后，只对异常注入路径做 delta review：确认异常被转换为既定结构化失败响应、不会误报预测可用/落盘，并核对对应测试断言；不运行测试。

## `factor_calculation_failed` 新冻结服务异常分支 delta review（2026-10-27）

按主管委托，仅针对新冻结 service 版本的 factor 计算异常路径做静态增量复核；O01/O04 既有结论继续对应此前 service 哈希 `2AC439D17D37CF5AB1B1CA6D875926E1DC379F2041AA487CF08A5B8D8797F478`，不因本次变更回溯改写。

### 本次复核哈希

| 文件 | SHA-256 |
|---|---|
| `webui/services/review_orchestration_service.py` | `59EE790F7843A47F4E082AF2E260AD8DE0383FAFC74D71175498BF71F3CD9EA7` |
| `tests/test_review_orchestration_service.py` | `F2B9C340B1DD9888D3CF37B72695059AED7A58E9E9D624B4D380939C2B876139` |
| `tests/test_daily_forecast_api_contract.py` | `AEC20E2737224B62BCA3241571E903A910DE3238B609A73A24CA4DFE1C819CF8` |

### 分支核对

- **P1/input/gap 保留：通过静态核对。**P1 contract 先在 `review_orchestration_service.py:250-256` 得到；factor 异常不会覆盖 contract，最终 `input_ref` 仍由 `:491` 的 `_contract_summary(contract)` 输出。`_contract_summary` 在 `:161-174` 保留 `input_hash`、记录数、data_status、analysis_allowed、completeness、reason_codes、provisional 等字段。`gap_status` 在 `:500` 仍从 payload 或 P1 contract 取值。新增真实 POST 用例 `test_daily_forecast_api_contract.py:343-390` 断言 `data_status=available`、input hash/reasons 与原 P1 一致、`gap_status=complete`。
- **量化因子与模型输出 fail closed：通过。**factor 调用在 `:350-354` 被 `except Exception:` 捕获，只设置内部 `factor_calculation_failed=True`，不保留异常对象/字符串；`quant_evidence` 初始为 null 且仅在成功赋值（`:348-354`）。异常后 `:366-368` 设置 `validation_status=unavailable` 并加入稳定原因 `factor_calculation_failed`；此分支在 P3 的 `elif` 链前截断，`snapshot` 仍为 null、`persistence` 保持 `not_attempted`（初始化于 `:355-356`），因此不产生预测或持久化。gate 在 `:454-457` 优先为 `factor_calculation_failed`；成功条件 `:475-480` 因 snapshot 为 null 而为 false。
- **API 错误映射与异常文本：通过静态核对。**真实 handler `robyn_app.py:2154-2168` 对结构化失败返回 503，`error.code` 来自 gate_state、reason_codes 来自固定列表；没有把 factor exception 或 message 放入响应。新增用例注入 `RuntimeError("synthetic_factor_failure")`（API 测试 `:358-360`），并断言 503、稳定 error/gate code、行情与 P1 信息保留、`quant_evidence`/forecast 为 null、P3 和 repository 调用列表为空（`:380-393`）。因服务 catch 使用不绑定异常变量且响应仅取固定 gate/reasons，异常文本不会进入该响应。
- **回归边界：**fetcher 仍在 P1/factor 前调用；本次异常分支保留已取到的行情事实（`data_status=available`），不会将其错误改为行情不可用，也不会误报整体 success。

### 测试断言缺口与结论

未发现新冻结 service 的该异常分支与委托合同不一致；先前确认的无结构 500 风险在当前服务分支已由本地捕获并转成结构化 unavailable/503。现有真实 handler 测试已注入带哨兵文本的异常，但未显式断言序列化响应中不含 `synthetic_factor_failure`；静态代码路径显示不泄漏，建议在后续唯一测试写者增补一个负向字符串断言，作为防止未来回归的精确验收。未运行测试，故本结论为静态 delta review，不代表测试已通过或运行时已验收；未改源码/测试，仅更新本审查报告。

## P4a API structured failure：异常文本与敏感路径只读审查（2026-10-27）

仅审查当前冻结源码/测试中 POST structured failure 的 fetch failure、P3 unavailable/generation failure、persistence failure、factor failure；不改源码/测试、不运行测试。

### 审查哈希

| 文件 | SHA-256 |
|---|---|
| `webui/services/review_orchestration_service.py` | `59EE790F7843A47F4E082AF2E260AD8DE0383FAFC74D71175498BF71F3CD9EA7` |
| `webui/robyn_app.py` | `9BDC7DF6FC9258E155FECF18E52F7FD5366A9C4E62DA9540BBDE770684D170AC` |
| `analysis/daily_forecast_service.py` | 本轮未改；本审查引用其 `predict`/unavailable reason 构造路径 |
| `tests/test_review_orchestration_service.py` | `F2B9C340B1DD9888D3CF37B72695059AED7A58E9E9D624B4D380939C2B876139` |
| `tests/test_daily_forecast_api_contract.py` | `AEC20E2737224B62BCA3241571E903A910DE3238B609A73A24CA4DFE1C819CF8` |

### 各分支发现

| 分支 | 源码路径与当前响应行为 | 异常文本/路径风险 | 当前负向测试 |
|---|---|---|---|
| Fetch failure | `_fetch` 捕获 fetcher 异常并返回 `(None, exc)`（`review_orchestration_service.py:174-188`）；`_reason_text` 优先读 `error_code/state`，否则 `str(error)[:240]`（`:190-201`）。payload 为 None 时该文本进入 `data.reason_codes`（`:230-247`）；payload 存在但带 `fetch_error` 时也进入 `reasons`（`:257-262`）。Robyn `daily_forecast_create` 将结果的 gate 和全部 reason_codes 放进 503 JSON（`robyn_app.py:2154-2168`）。 | **有明确泄漏面。**若 fetcher 抛出 `OSError("C:\\private\\...\\token...")` 或返回此类字符串/未受信任的 `error_code/state`，原文最多 240 字符会从 `data.reason_codes` 回显；不是只回稳定错误类别。截断长度不构成脱敏。 | `test_daily_forecast_api_contract.py:244-260` 用安全哨兵 `synthetic_source_timeout` 并要求其完整出现在 response reason_codes；没有注入路径/密钥哨兵并断言不回显。该测试反而固定了“error string 可直接成为 reason code”的行为。 |
| P3 unavailable result | P3 返回 `data_status=unavailable` 后，orchestration 将其 snapshot.reason_codes 合并进 API `error.reason_codes`（`review_orchestration_service.py:443-445, 463-468, 490-500`）；API route 返回完整 result 于 `data`（`robyn_app.py:2161-2168`）。P3 `DailyForecastService.predict` 的 unavailable reason 在 `analysis/daily_forecast_service.py:651-669, 689-705, 776-807` 由内部解析/计算 reason 构成。 | 当前内置 P3 实现主要生成固定校验/数值原因；未见文件路径或异常 message 直接插入 API error。需留意 `snapshot.reason_codes` 是逐字符串透传，若未来 P3 插入任意上游异常文本会再次暴露。 | `test_daily_forecast_api_contract.py:290-340` 以 `synthetic_p3_unavailable` 验证正常 reason code 和 503；没有恶意/路径 reason 的负向断言。无 P3 `predict` 抛出带路径文本异常的 API 用例。 |
| P3 predict throws | `review_orchestration_service.py:431-442` 捕获 `Exception as exc`，只加入 `forecast_generation_failed:{type(exc).__name__}`，不使用 `str(exc)`；后续 snapshot 保持 null，API 只输出 gate/reasons。 | **当前异常消息/路径不回显。**类名会暴露异常类型这一低敏元数据，但不是异常文本或路径。 | 未检索到针对抛异常路径的 API 负向用例（`rg forecast_generation_failed` 在两个审查测试文件未命中）；建议注入带唯一绝对路径哨兵的异常并断言 response 不含哨兵、error code 稳定。 |
| Persistence failure | `review_orchestration_service.py:446-452` 捕获 repository exception，仅记录 `persistence_failed`、固定 `forecast_persistence_failed`；不使用 `str(exc)`。route 不暴露 exception，只回 `gate_state/reason_codes`。 | **当前异常消息/路径不回显。** | `test_daily_forecast_api_contract.py:416-477` 注入 `OSError("synthetic_write_failure")`，检查结构化 503/persistence status/未覆盖旧快照与恢复重试；未对 response text 做 `synthetic_write_failure` 不存在的负向断言。 |
| Factor failure | `review_orchestration_service.py:350-354, 366-368, 454-457` 以不绑定异常变量的 catch 转为固定 `factor_calculation_failed`；返回 `quant_evidence=null`、forecast null、persistence not_attempted。API `:2161-2168` 仅回固定 gate/reasons。 | **当前异常消息/路径不回显。** | `test_daily_forecast_api_contract.py:343-393` 注入 `RuntimeError("synthetic_factor_failure")` 并断言 503、P1 input/gap、P2/P3/repo 调用边界；未明确断言哨兵不出现在序列化 body。 |

### 最小建议

1. **Fetch failure 先修复公共错误字段的信任边界：**`error_code/state` 只有经明确 allowlist/稳定 code 映射后才能进入公开 reason_codes；其他异常 message/string 一律映射为固定 `kline_fetch_failed`（或固定的受控类别）。完整诊断若需保留，只进入有权限的服务端日志并用 request_id 关联；不要把 arbitrary exception text 截断后作为 reason code。若现有测试依赖 `synthetic_source_timeout`，将其作为受信任的显式 code fixture，而非泛化为接收任意文本。
2. 在现有 fetch/P3/persist/factor API 分支各补一个唯一的 Windows/Unix 路径或 secret sentinel，序列化 response 后断言该 sentinel 不出现；同时新增 P3 `predict` 抛异常的测试。对 P3 直接返回的 reason_codes，可断言当前生产 reason 均匹配稳定 code 契约，避免未来把任意 provider message 当 code。

### 结论与范围

确认一个实际敏感信息风险：**fetch failure 原始 `str(error)` 可能进入 API response**；其余 P3 exception、repository exception、factor exception 在当前编排实现中均转换为稳定原因/异常类型名，静态路径未见异常 message 或文件路径回显。P3 unavailable reason_codes 本身被透传，当前内置实现看起来是内部 reason，但需以稳定 code 契约约束。结论只基于上表冻结哈希的静态读取；未运行测试/服务。仅追加本报告。

## P1 `gap_status` 旁路风险边界澄清（增量）

当前默认 `StockKlineService` 供应商数据流中，未证实供应商原始异常文本进入 P1 `gap_status`：range fetch 异常被内部归类并体现在 observation/provider state；Sina 抓取异常文本留在 payload `detail`，P1 reason 生成路径不读取该字段；API 当前 `gap_status` 由内部 `RangeAssessment`/range coverage 状态产生。因此此前的审查结论应表述为：**默认供应商路径未发现实际异常文本旁路，不构成已触发漏洞。**

未来若接入自定义 fetcher 并直接把未经约束的错误 message 写入 payload `gap_status`，P1 builder 目前会接受该自由字符串并生成 `existing_gap_status:<value>`（`analysis/quant_contracts.py:368-376`）；orchestration 随后会透传 P1 reason_codes。此为需要防范的未来输入边界，不是当前已证实生产旁路。最小建议仍为将 P1 `gap_status` 限制到内部枚举/稳定状态码。另保留一项测试缺口：为 malformed fetcher tuple 增补 `kline_fetcher_return_contract_invalid` safe-code 直测。

仅更新本审查报告；未改源码/测试、未运行测试。

## Acceptance/runner 文档与当前磁盘哈希及执行阻塞记录核对（2026-10-27）

本次仅静态核对文档所记哈希与当前磁盘 SHA-256，及固定 runner 被拒绝的记录；未改验收/runner/source/tests，未运行测试。Acceptance report 本身 SHA-256 为 `818DD5A7CCF3F991BC00B49CCDE7967F5E8AC675BB091DDB5CAE7AAD70D8A2A5`；runner plan 本身 SHA-256 为 `59B80A04B52BFAFB554A8345B7316E90097E5935F5AC16441D6EF0EF0EA0212B`，与委托所给一致。

### 哈希比较

两份文档记录的实现/测试/guard 哈希均与当前磁盘一致：`review_orchestration_service.py` `787C938F...D5A70D6`、`kline_service.py` `6B2DB308...E85C17B`、`quant_contracts.py` `2E993552...D020E76C`、`daily_forecast_service.py` `89224520...CC7D6F2F`、`core.py` `B395CDDA...7769B97C`、`robyn_app.py` `9BDC7DF6...D170AC`、service tests `34191359...0C6D0A23`、API tests `92351139...FE6F2195`、acceptance guard `20D4DD26...7C30007`。固定 runner plan 与 acceptance report 的互相引用哈希也匹配。

**文档内实施/审查报告哈希与当前磁盘不匹配：**

| 文档中记录 | 文档记录 SHA（缩写） | 当前磁盘 SHA（缩写） |
|---|---|---|
| P4A_IMPLEMENTATION_WORKER1 | `494EB622…9DA0A582` | `050C27D5…1390785C` |
| P4_REVIEW_WORKER2 | `7FA23F16…DCEB158` | `F2A1EBFB…A39E49C` |
| P4_REVIEW_WORKER3 | `CFF67186…94EF0F59` | `44483251…F8D608D` |
| P4_CASE_REVIEW_WORKER4 | `2331D64D…1FDFB7A` | `F4579BB7…F1094B30` |

这些差异仅涉及报告文件，不能由本次只读信息判定是快照之后追加导致还是记录错误；尤其 Worker2 报告在验收快照哈希形成后按主管新委托追加了后续审查，故其当前 hash 变化有已知的后快照原因。实现源码和两份测试文件仍与冻结哈希吻合。最小文档治理建议是由 acceptance/runner 唯一写者决定：保留快照语义并标清这些是当时哈希，或在新版本/附录中同步最新 report hashes；本审查者不改它们。

### 被拒 runner 记录是否充分

- Acceptance report `:35-39, :43-48, :63-65` 清楚记录固定命令被执行策略拒绝、pytest 未启动/没有 pytest 输出与退出码、实际用例分母 `N=0`、passed/failed/skipped/耗时/guard summary 为 N/A；明确不是 pytest 失败、不能称为零失败或验收通过。
- Runner plan `:3, :41-43, :74-80` 记载单 runner 启动尝试被拦截、没有进程/pytest 输出、不得换 shell/解释器/通道；`:79` 明确已执行数/分母 0，`:80` 将受支持入口交给有权限 runner 负责人，并维持 P4a 未通过。
- 两份记录语义一致，清楚区分“命令被拒、进程未启动、N=0”与“测试运行后失败”；没有记录另换入口或重试。该执行状态说明充分。

### 结论边界

源码、测试、guard 与两份验收文档互引哈希一致；四个实施/审查报告的文档内快照哈希已陈旧，需由唯一写者决定如何表达快照时点。Runner 拒绝的记录清楚且符合“无进程/N=0/不换入口”的要求。此为静态文档一致性核验，不是动态验收；仅更新本 Worker2 审查报告。

## 新版 acceptance/runner plan 最终哈希一致性复核（2026-10-27）

按组长提供的新哈希完成最终只读复核：acceptance report `302BF83B4FDDB380CFFFF9300DFBB993892EC6703DAB014FD6872021E0163A84` 与 runner plan `52B9BD78DFCC61D86C9BCF4F7DFF2D87E87F60A73743D6192637B828E48AA339` 均与当前磁盘 SHA-256 完全一致。

### 哈希一致性

- 已逐项核对 acceptance/runner plan 中的实现源码、两份测试、guard 及 W1–W4 报告 SHA。当前 service、kline service、P1 contracts、P3 service、core、Robyn、两个测试文件、guard、W1/W2/W3 报告均与新版文档记录一致。
- **仅发现一项文档快照与当前磁盘不一致：**W4 报告在 acceptance 和 runner plan 中记录 `F4579BB71D4587646372C57403A0BBD58AD316610D3845D0E1A684B6F1094B30`，当前 `P4_CASE_REVIEW_WORKER4_20261027.md` SHA 为 `F603BBD596B1FB1862CA14FA152BE58D6DE378095EEA7BA55270B6A3EFCAB648`。这是报告文档哈希不匹配；本只读复核无法确定它是在快照之后追加还是记录未同步。其余源码/测试/guard 哈希没有发现差异。
- 本报告在本次 append 后也会生成新的 SHA；新版 acceptance/runner 计划当前记录的是本报告本次复核之前的版本哈希 `39EF4CA4AC47B2C3FCD0D1FEEB8AE7E2A86E7326A55B9C6F00CB3955C72D4B9C`。这是预期的后快照审查附录，需由唯一文档写者决定是否在后续快照中同步。

### Runner 拒绝状态

Acceptance `:35-48, :63-65` 和 runner plan `:3, :42-43, :79-80` 均明确：固定命令被执行策略拒绝、pytest 进程未启动、用例数/样本分母 `N=0`、运行统计与 guard summary 为 N/A；未换 shell/解释器或其他入口绕行，也未重试。两文档状态一致，仍写明 P4a 未验收/P4b 不开放。该记录清楚区分“启动被拒且没有测试进程”与“测试执行后零失败”。

### 结论

最终 acceptance/runner 文档自身哈希和工程源码/测试/guard 哈希一致；唯一当前差异是 W4 审查报告文件 SHA（记录 F457…，磁盘 F603…）。Runner 拒绝、N=0、未启动和无绕行说明充分。此结论为静态文档核验，不代表动态测试通过。仅更新本 Worker2 报告；未修改组长文档、源码或测试，未运行测试。
