# P3 三日预测时间与成熟标签规格复核（Worker 2）

日期：2026-10-27（Asia/Shanghai）  
范围：仅基于 `docs/research/LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md` 及现有本地接口/代码作实施前静态核对。未改源码，未运行测试，未调用真实行情/模型/服务；P4–P9 未启动。

## 结论

P3 可以先实现一个明确的、失败关闭的快照与标签合同：收盘预测的目标期限是锚点之后第 1/2/3 个**经核验的市场交易日**，标签只在对应目标日收盘行和来源完整性证据均成熟后生成。目标日未能由有来源、有覆盖范围的对应市场日历确认时，保留 horizon 数字并返回 `target_trade_date=null, target_resolution=unconfirmed`；不得用工作日、相邻K线或现有行情最后行补造日期，也不得将日期未知的标签标为 `mature`。

现有代码能复用输入引用、附加式留档和一部分成熟水位校验，但当前日历表及行情覆盖元数据不足以独立证明“目标市场交易日已确认”或“目标日目标证券日线已最终完成”。因此本地日历只能提供候选日期，除非上游为该具体市场/年份提供可核验来源、版本、有效覆盖范围和 as-of；日线数据也须有来源级完成水位。没有证据时仍可保存预测/目标期限，但日期或标签状态必须是 `unconfirmed` / `pending`，不能假定成熟。

## 可复用能力及边界

1. **P1/P2 输入身份与收盘/临时状态。** `analysis/factors/daily.py:208-291, 315-346` 接收 `frequency/data_as_of/received_at/provisional/data_status/analysis_allowed/reason_codes/schema_version/input_hash/record_count/last_bar_at`，将P1契约、行数/尾行日期对账结果作为 `input_ref_status`，并输出 `records_hash` 和稳定原因码。P3可将该完整引用及哈希、provider、adjustment、unit_version、batch_id 一并固化为锚点引用；收盘模型的首期门槛应要求日线契约、引用对账有效、`provisional=false`、状态可用且分析获准。`provisional=true`、缺失/未知、不可用/无效、哈希/行数/last_bar不匹配均不能冒充首期 completed close 输入。
2. **P1引用不是上游真实性证明。** `daily.py`将符合合同的引用标为 `declared_p1_reference`，它证明的是声明字段与当前记录行的结构/哈希对账；它本身不验证供应商授权、供应商是否已最终发布目标收盘K、复权版本是否正确或历史数据是否点时可得。P3应保留原provider、来源契约版本、调整口径与截止时间，不把该状态文案升级成独立行情验真结论。
3. **交易日候选集。** `data_store/calendar_repo.py:1-42` 是上海口径仓储，表结构 `data_store/schema.py:75-78` 只有 `cal_date/is_open`；`open_days()`返回日期字符串，未携带交易所/市场选择、来源、版本、发布时间/`as_of`、完整覆盖范围或冲突状态。`data_store/ohlcv_fetch.py:768-795, 869-882` 可基于本地日历的日期覆盖检查行情区间，但其布尔 `calendar_complete` 不能替代目标日期解析所需的日历 provenance。故当前实现可帮助查询候选开市日，不能单独给目标日 `confirmed`。
4. **不可变留档和成熟结果校验。** `data_store/decision_snapshot_repo.py:135-195` 已有不可覆盖run清单、JSONL追加、文件锁、记录哈希和重复/冲突保护；`:197-220` 的 `append_outcome`可复用期限结果记录形状，并要求成熟结果提供`target_at`与`source_complete_through`，ISO时间须带时区且水位不得早于目标时间。该检查只验证字段与时间先后，不核实交易日历、证券目标日K线存在性、OHLC复权一致性或来源水位是否真实权威。还需由P3校验这些证据后再调用，不应只因repo接受记录就宣称标签成熟。
5. **盘中样例不可直接充当日线期限解析器。** `data_store/bar_timeline_adapter.py:1-8, 26-89` 明确要求交易日历、证券级停复牌历史及已完成分钟K权威水位，否则为`unknown`；`webui/services/intraday_forecast_journal.py`以分钟目标/分钟K水位处理盘中预测。可借鉴fail-closed和来源水位模式，但其分钟 horizon 与P3的交易日 horizon 不等价，不能复用分钟步数作为1/2/3个交易日偏移。
6. **前端现状不是已确认的P3标签服务。** feasibility report §6.1/§8.1明确要求新增统一服务入口；`webui/templates/stock_analysis_home.html:3093-3142` 当前 `renderThreeDayScenario`取历史日线做情景/历史区间展示，没有可复用的日线预测快照、目标日期确认和成熟标签API。它只能作为旧展示/对账对象，不能作为P3的模型结果或标签成熟来源。

## P3最小合同（规格建议，不是已实现API）

```text
DailyForecastSnapshot
  schema_version, forecast_id, request_id, code, exchange
  origin_mode: prospective | retrospective_reconstruction
  generated_at, analysis_as_of
  anchor:
    trade_date, close, price_adjustment
    input_ref: period=1d, provider, source_contract_version,
      data_as_of, received_at, last_bar_at, provisional,
      data_status, analysis_allowed, input_hash, record_count,
      p1_reference_status, input_batch_id
  target_calendar_ref:
    market_or_exchange, source, version, as_of, covered_from, covered_through
  horizons[1..3]:
    horizon_trading_days, target_trade_date|null,
    target_resolution: confirmed | unconfirmed, target_reason
    point_return|null, point_price|null
    label_state: pending | mature | unavailable | revised
    label_ref|null
```

- 收盘目标定义按冻结规格为 `y_h = C[t+h] / C[t] - 1`，`h∈{1,2,3}`；`t+h` 是经指定且验证的市场日历上锚点之后第 h 个开市日，不能用自然日偏移，也不能简单按该股票“下一条现存K线”计数。输出 `target_trade_date` 是日期标签；若要向已有成熟水位合同提供 `target_at`，须用有依据的交易时区/收盘时刻或来源给出的实际目标bar时间，不得把本地推定时间伪装成供应商完成水位。
- 首期 `origin_mode=close_daily` 只能从输入契约确认 `provisional=false` 的已完成日线锚点生成。盘中未完成日线如未来纳入，必须使用独立的目标版本/`origin_mode` 和截止合同；不能与收盘起点混在同一 horizon 标识中。
- 目标日期无法确认时仍返回 `horizon_trading_days=h`，但日期为空、解析状态未确认；不得用工作日近似值或返回旧目标日期。
- 初始化标签为 `pending`。只有对应证券、确认的目标交易日上存在实际日线收盘，价格基准与锚点一致，且来源完整性证据确认该目标bar已完成（`source_complete_through >= target_at`并带来源/水位依据）后，才允许 `mature`。数据缺失、证券停牌/目标bar不可得、复权/单位冲突或水位不明应分别留原因并保持pending或标unavailable，不能向后滚动目标日来填补。标签修订追加新版本/替代关系，原预测及既有标签不可覆写。
- 对历史重建，将预测输入截止与今日生成时间分开，并记 `retrospective_reconstruction`；不能把今天补抓到的旧行情称为当时prospective快照。

## 目前未知、不能由本地代码推断

- `trade_calendar` 当前数据由谁/何时/按哪个市场版本维护、是否覆盖所需年份、是否有临时休市修订；源码只定义读写结构，没有这些证明字段。不能仅凭“上海交易日历”注释认定任何具体日期已核验。
- 当前日线 provider 是否给出可留存的最终bar水位、修订时间/版本、停牌目标日语义及复权版本身份；`ohlcv_fetch`的`coverage_status/data_as_of/received_at`是范围覆盖/观察元数据，不能自动等同于每只证券目标收盘bar最终完成证据。
- P1/P2输入的 `provisional=false` 由何上游规则赋值及其数据源依据，当前静态检查只能见到字段传递/结构门槛，不能核验供应商是否真实遵守。
- 目标日若遇到停牌、退市、公司行动或provider后续修订，具体label outcome/不可比处理尚须合同明确；不得推定沿用收盘价、补行或调整收益。

## 依据文件行号

- 预测锚点、目标公式与收盘/临时分流：`docs/research/LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md:80-100, 139-147`。
- API/期限标签和不可变状态目标：同报告 `:187-220`。
- 日历字段及上海口径：`data_store/calendar_repo.py:1-42`、`data_store/schema.py:75-78`。
- 行情区间日历覆盖：`data_store/ohlcv_fetch.py:768-795, 869-882`。
- P1/P2 input引用与 provisional 传递：`analysis/factors/daily.py:208-291, 315-346`。
- 追加式快照/成熟水位校验：`data_store/decision_snapshot_repo.py:135-220`。
- 盘中时间轴/分钟水位缺证关闭：`data_store/bar_timeline_adapter.py:1-8, 26-99`；现有前端历史情景：`webui/templates/stock_analysis_home.html:3093-3142`。

状态：仅规格核对完成；不是P3实现、测试、验收或效果结论。

## 正式 P3 任务卡：P3a 时间/输入/目标合同复核（2026-10-27）

依据 `docs/implementation/INTEGRATION_P3_TASK_CARD_20261027.md`。先区分 P1 实际枚举与 P3 卡要求，随后对当前可见 `analysis/daily_forecast_service.py` 快照做只读对照。该服务文件 SHA-256（本次观察）为 `90A071C0A61694F766D38E613AF69EBBF92B285F60C7581716ACF6C8187C0B12`；未找到与此哈希绑定的 `P3_IMPLEMENTATION_WORKER1_20261027.md`/正式冻结声明，因此下列代码发现仅针对该哈希快照，不能替代任务卡要求的冻结闭环。未运行测试。

### P1 实际输入字段与状态枚举

来源：`analysis/quant_contracts.py:333-344, 378-391, 414-453, 478-515`；字段定义见 `docs/implementation/INTEGRATION_P1_TASK_CARD_20261027.md:35-55`。

| P1 字段 | 当前实际值/语义 |
|---|---|
| `schema_version` | 固定 `lumo-quant-input-v1` |
| `frequency` | 规范化为 `1d/5m/15m/30m/60m`；未知值为 `unknown` |
| `purpose` | `current_review` 或 `display_history` 才有准入分支；缺省是 `display_history`，其他用途不授分析准入 |
| `data_status` | `unavailable / invalid / available_with_gaps / available` |
| `completeness` | `complete / incomplete / unknown`；需可信时间线及一致的 complete 标志和 coverage 状态，否则 `unknown` |
| `analysis_allowed`, `display_allowed` | Boolean。`display_history` 的 `analysis_allowed` 固定 false；`current_review` 只有旧门、当前水位/新鲜度、覆盖及持久化条件都满足才 true |
| `provisional` | `true / false / null`；缺失时为 null，quote overlay 且未声明时提升为 true。true/null分别记录临时/完成未知原因 |
| `source`, `price_adjustment`, `cache_status` | 原值/unknown 字符串，非封闭枚举；P1不按来源名推断复权 |
| 时间字段 | 日线 `last_bar_at`、显式 `data_as_of` 均可为日期粒度；缺显式 `data_as_of` 是 null，不伪造15:00或接收时间 |
| `input_hash`, `record_count`, `valid_record_count` | SHA-256及本次返回payload记录/有效行计数；`record_count`可为 null（records分母未知） |

P2 因子输出另有 `input_ref_status=declared_p1_reference/unverified` 与 `overall_status=available/partial/unavailable/invalid`（`analysis/factors/daily.py:268-291, 348-355, 449-467`）；这不是 P1 input-contract 的状态枚举，不能把 P2 因子 `eligible_for_model=false` 误作 P1 行情合同字段或预测服务状态。

### 当前 P3a 快照对照：待修/待裁决的时间输入点

1. **P1 `record_count` 仍可接受等值浮点。** `analysis/daily_forecast_service.py:101-105` 只排除 bool 并做 `!= len(rows)`，没有 `isinstance(..., int)` 检查；Python 中 `3.0 == 3`，因此违反 P3 卡“整数 record_count”。需非布尔整数且精确匹配，否则 fail closed。
2. **缺少显式 anchor 截止合同。** 输入验证只以 `bars[-1]` 自定锚点 (`:107-132, 190-191`)；没有验证任务卡输入的 `anchor_date`，也未拒绝记录晚于调用方锚点。`last_bar_at` 缺失时被允许通过（`:128-131`），而任务卡要求与锚点一致。应要求 anchor_date、末bar及明确截止互相一致；禁止静默截断未来记录。
3. **完成输入门的 `analysis_allowed` 仅适用于 current_review。** 当前统一要求 `analysis_allowed is True` (`:87-92`) 且不读取 `origin_mode`。P3卡允许 `retrospective_reconstruction` 在分析准入为 false 时按结构、完成日线及显式来源/复权审查后生成，但须保留 retrospective 标签/原拒绝原因；现有服务会把合法历史回放一律拒绝，也会固定输出 `origin=daily_close` (`:279`)。`display_history` 的当前资格不能冒充 prospective；两种origin需要明确分支。
4. **P1 source/adjustment可比性未门控。** 输入引用保留 provider 和复权字段 (`:282-289`)，但不要求 `price_adjustment` 显式且非 `unknown`，也不验证其值与输入/目标价格口径一致；服务因此可能用未知复权口径生成跨期收盘收益。P1 `exchange`不在input-contract字段表中，当前服务也不读取 `input_snapshot.exchange`；P3卡需要 code/exchange，但代码-交易所身份来源/校验尚未定义。不得按代码猜交易所。
5. **日历“确认”布尔值可绕过冻结日历合同。** 当前接口增加了任务卡没有的 `target_dates` 和 `calendar_confirmed` 参数 (`:161-170`)。`calendar_confirmed=True`只要求三个日期非空、给任意非空dict (`:217-223`)，不校验卡规定的 exchange/source/version、带时区且不晚于generated_at的as_of、covered_from/through、open_dates合法唯一升序、覆盖到第三目标日或目标日确为锚后第1/2/3个开市日。直接给任意日期即可得到`calendar_confirmed`状态 (`:239-260`)。P3卡的调用输入是 `calendar_ref`，服务应从该证据中解析目标；缺证据时目标日期null并标unconfirmed，而不是接受外部确认布尔值。
6. **生成时钟和 `analysis_as_of`语义不符。** `generated_at`可省略，随后服务读系统时钟 (`:167,224-237`)，与纯服务“调用方注入时间、禁止读钟”冲突；亦未拒绝 `generated_at < anchor_date`。返回 `analysis_as_of = data_as_of or last_bar_at` (`:279-281`)，会在截止缺失时把 bar 日期替代分析截止。P1日线 `data_as_of`本身可为空且日期粒度；缺失时应保留unknown/null，不能将其当作带时区接收/完成时间。
7. **拒绝状态形状有歧义。** P3卡第3节规定合同/日期无效应返回`unavailable`且三个point为null；当前服务多数入口直接`raise ValueError`，没有可供调用方读取的严格JSON不可用响应。请明确将何种错误作为输入拒绝异常（若保留）与何种请求返回 unavailable，确保不回退旧预测。
8. **日期粒度边界。** P3卡要求 `target_at`只为目标日期，不虚构15:00；现服务以ISO date字符串规范目标值 (`:203-211,240-247`) 符合粒度边界。但只有在第5项日历证据验证后才能标`calendar_confirmed`。现有`trade_calendar`只有上海日历的`cal_date/is_open`，没有来源版本/覆盖水位，不能直接作为完整日历证据。

### P3最小时间接口建议（按卡，不增加新模型/来源）

- 当前与回放共用一个快照schema，但`origin_mode`必须明确为`prospective`或`retrospective_reconstruction`。Prospective要求P1 `purpose=current_review`、`analysis_allowed=true`及P1完整准入门；回放允许`purpose=display_history`/`analysis_allowed=false`但必须保留该事实，且不能获得prospective资格。
- 服务接收调用方冻结的`anchor_date/records/input_contract/origin_mode`；要求P1 schema/frequency、非布尔整数record_count、记录结构、唯一严格升序、`last_bar_at=anchor_date=records[-1].date`、没有晚于anchor的行、`provisional=false`、有效完整状态、显式provider/复权声明。显式`analysis_as_of`缺失则输出null/unknown，不从生成时间或bar日期补造。
- `generated_at`和request_id必须由调用方提供；generated_at须带时区且不早于锚点的日期/时刻证据。若P1只有日期粒度anchor，不人为制造精确bar完成时刻。
- 只用`calendar_ref`合同求解锚后第1/2/3个开市日；要求卡列的市场/交易所、来源、版本、aware as_of、完整覆盖范围和开市日列表通过校验。确认失败时保存horizon=1/2/3、null目标日、unconfirmed reason；不用周末近似或下一条个股K补日。
- P3a初始`label_state=pending`是合适的，不在服务阶段造成熟标签。将来P3b须按卡用目标日匹配证券、同一复权口径的实际收盘及明确来源完成证据，日期粒度`source_complete_through_date >= target_date`；未知水位、目标bar缺失/停牌、口径冲突均不得顺延/前收盘填补。

当前服务快照静态复核到此；测试与接口通过状态未知。此报告未改服务、测试或其他共享文件。

## P3a 最新冻结哈希复核：准入与 P1 审计字段（2026-10-27）

最新冻结服务 `analysis/daily_forecast_service.py` SHA-256：`70CD5108EF33C8FFC37D72ED0D95A4B6643FBFFEB36E73E31A7592F64AEB56F3`。仅复核主管本轮指定的当前/历史准入门与 `input_ref` 四字段。

- **prospective 门：静态通过。** `:213-225` 限定 `origin_mode=prospective`；P3 输入只接受 P1 `data_status=available`、`provisional is False`；prospective 额外要求 `analysis_allowed is True`、`purpose=current_review`、`completeness=complete`。P1 自身可能产生 `unavailable/invalid/available_with_gaps/available`，P3 此处只接受 `available`，符合P3首期准入要求。
- **retrospective 门：静态通过。** `:213-225,320-327` 要求显式 `retrospective_reconstruction`，仍校验 available、非 provisional、数据结构/hash/source/adjustment；不强制 `analysis_allowed=true`，并保留原准入原因和 scope；成功快照按输入模式带 `retrospective_reconstruction`。未将display_history历史输入升级成prospective。
- **四个 P1 字段：成功与 unavailable 两路均保留。** 成功路径 `:354-357` 和不可用路径 `:557-562` 都输出 `data_status`、`reason_codes`、`purpose`、`analysis_scope`。文本字段仅复制字符串；reason list仅在全为字符串时复制，否则为null；没有构造推测值。缺失/非字典合同不可保留上游不存在的字段，属正常情况。

本轮指定的准入和字段保留检查未发现阻塞差异。此为源码静态复核，不是P3a测试或组长验收结论；未更改实现、仓储或测试。
