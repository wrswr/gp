# P2 公式、窗口、时间与缺失语义只读审查

日期：2026-10-27（Asia/Shanghai）  
角色：Worker 2  
审查范围：先审 `INTEGRATION_P2_TASK_CARD_20261027.md` 的可实施口径，再检查可见的消费者基线；等待工人1唯一源码与报告后复核其实现。只读；未改源码、未运行测试、未调用行情/模型/网络、未启动 P3—P9。

## 当前状态

任务卡已读。实现源码在本次观察时尚未出现：`analysis/factors/__init__.py`、`registry.py`、`daily.py` 及 `P2_IMPLEMENTATION_WORKER1_20261027.md` 均不存在；台账 `INTEGRATION_PROGRESS_20261027.md` 仍标 P2=`TASK_CARD`，未见 P2 baseline_ready/处理版冻结记录。因此目前可以完成任务卡审计，但不能声称已完成工人1公式/窗口/消费者代码复核。现有 `analysis/panel/features.py` SHA256=`FCFEAA9ACF53AC5FC4F10B88787CEADDE9AFDEAE1F3FF8EFAEA8DFEE1D3B8A96`、`analysis/decision_framework.py` SHA256=`3194D9A53C37D8A629727DEDE866EB68BA20182778145128664C4F243A38AD02`；按台账及时间戳它们是实现前基线，不评价为P2处理代码。

## 任务卡公式与窗口核对

六项公式和最低记录数在数学上互相一致，没有发现明显 off-by-one：

| 因子 | 公式/所需观测 | 审查结论 |
|---|---|---|
| `return_3d` | `C[t]/C[t-3]-1`，4根收盘 | 三个观测间隔，窗口含t；一致 |
| `return_5d` | `C[t]/C[t-5]-1`，6根收盘 | 一致 |
| `return_20d` | `C[t]/C[t-20]-1`，21根收盘 | 一致 |
| `ma20_deviation` | `C[t]/mean(C[t-19..t])-1`，20根收盘 | 数学闭区间与最低数一致；实现不得把Python右开切片误写成19根 |
| `atr14_ratio` | `mean(TR[t-13..t])/C[t]`，14个TR及前收，15根K线 | 一致；首个TR还依赖`t-14`收盘。简单平均，不可换Wilder平滑 |
| `log_volatility20` | t-19..t的20个log return，样本标准差ddof=1，21根收盘 | 一致；不年化 |

全部窗口含当前所选最后一根bar；因子不能读取t之后数据。缺失/异常行不可通过过滤后拼接跨越该观测。量额为非依赖字段；缺失或零值不能改写六个价格因子的可用性。任务卡已明确数值单位为小数比例，因此禁止乘100；ATR为比率、非百分数。

## 实施前需固定的三个接口细节

以下是任务卡的落地歧义，不改变冻结公式或扩展门槛，建议工人1在实现报告中给出确定解释：

1. **“可信 P1 input_hash”的判定条件未枚举。** 需区分合同身份/哈希完整性与 `analysis_allowed`：历史展示目的可能合同有效但 `analysis_allowed=false`，不能因此把合同的行内容hash误说成无效；反之，版本、频率/证券身份不匹配、hash缺失/格式错误或合同明示结构不可信时不能引用。给 `input_ref_status` 一个稳定枚举/原因集合，并校验合同code/frequency与当前records请求一致。P2仍固定 `eligible_for_model=false`，不得由此推断模型适用。
2. **每因子的 `required/actual` 计数承载方式未明确。** `min_records`可给公式最低总数，但行内缺值、坏行落在窗口内外时，“actual”应是该特定因子当前依赖窗口中满足必要字段的有效观测数；不宜仅复用全表`valid_record_count`。建议输出每项 `required_records`、`actual_records` 或同等清楚的字段，并分别保留 `insufficient_history` 与 `invalid_dependency_row` 等稳定原因。不得改因子公式。
3. **日线日期键的可接受格式与朴素时间处理未明确。** 卡要求“可解释”日期、拒绝非法日期，但没有列出ISO日期、P1常见`YYYY-MM-DD 00:00:00`、含时区datetime等具体格式及其规范键。建议限定、记录接受格式；A股日线日期应保留交易日粒度，不能把朴素时间解释成供应商实际可得/接收时刻。遇到同一行时间别名冲突或跨时区规范后重复的行为也应明确为结构错误，不排序/去重。

卡中其它关键点足够清楚：实际记录顺序必须升序且重复/乱序不静默清理；结构时间错误整组不可用；价格字段错误只污染依赖窗口，不能丢行拼窗；ATR窗口内需H/L/C符合K线关系且`t-14`前收有效；输入合同声明非1d时拒绝整组；未给合同可产生`reconstructed_numeric_evidence`但引用状态unverified、模型资格恒false；`provisional`与真实P1 `data_as_of`/`received_at`只能透传，不能倒造。

## 消费者基线待后续对照

P2卡要求 `panel.extract_features` 只新增 `daily_factor_evidence`，复用实际日线及P1合同，不改旧字段/旧评分；`build_decision_assessment` 只校验并透传，不自行重算，不影响score/risk/recommendation。当前源码尚无 `daily_factor_evidence`（`analysis/panel/features.py:91`、`analysis/decision_framework.py:129` 是旧实现入口）。待工人1提交源码后，需要逐字段核对非日线拒绝、DataFrame复制/不变性、合同透传、畸形证据错误说明及旧字段兼容；不得把P2证据说成已通过core编排或客户已见。

## 验收边界

本报告不是实现验收或预测效果结论。成熟预测标签和预测成功率不在本次静态审查中。等待工人1唯一源码与实现报告冻结后，继续只读核对公式、日期边界、依赖窗口缺失、复权/合同引用与两个消费者；本角色不写源码、不修改用例、不运行组长runner。

## 任务卡 v1.1 澄清复核（2026-10-27）

已读取新增 `§8 实现前语义澄清 v1.1`；任务卡 SHA256=`390A3D8EA4BBC9CDC09ED737E593D59773192DB6845C296682B1CD79351C9EA7`。

**之前记录的三处落地歧义现已由 §8 明确，工人1应以 v1.1 为准：**

- 日期键明确支持真实 date/datetime、ISO 日期/时间字符串；日线按 Asia/Shanghai 取日期，aware 转上海后取 date，naive 只按字面日历日期，不伪造接收时区；不猜 Unix 数字或 RangeIndex，未来截止由调用方切片。
- `provisional=true` 时仍可输出临时数值证据并保留 provisional 原因；不回退 t、不称 completed，`eligible_for_model=false` 恒成立；缺少字段为 unknown。
- 每因子 `observation_counts` 明确包含 required/actual/valid，按原始尾窗口数数、不删坏行补数；全组结构错误仍保留总记录分母。
- P1 hash引用规则已明确为声明引用：schema/version、1d、64位hex及record_count/last_bar_at一致；不宣称已独立核实上游来源。契约明确unavailable或analysis_allowed=false时保留阻断状态/原因；数值仅作证据，不授予模型资格。

**D07 修正核对：** 在 t=21 时，MA20 的收盘窗口确为 idx2..21，因此 idx1 close 坏值不阻断 MA20；return20 需要 idx1..21 收盘，log_volatility20 的首个收益也依赖 idx1 收盘，二者应不可用。ATR与短周期收益按各自窗口独立判断。此修正与冻结公式一致，不能沿用工人4审查稿中旧的 `t=21、idx1坏close阻断MA20` 示例。当前可见 `P2_CASE_REVIEW_WORKER4_20261027.md` 仍包含旧示例，建议组长以任务卡v1.1作为冻结规范更新/标注该案例，避免用例与卡冲突；这不要求修改门槛或公式。

当前复核时工人1三份因子源码及实现报告仍未出现，因此实现代码审查继续待处理；本补充只确认任务卡语义与窗口算术，不声称P2实现通过。本轮未改源码、未运行测试或触碰组长runner。

## 网络恢复后当前源码静态复核（2026-10-27；非冻结稿）

任务卡 SHA256 与主管给定值一致：`8849FBDF54E84A42CB31ABAE3B8ABC3F371F13E27FD542E534B2FF79F7C9A1AA`。本次可见源码快照哈希：

- `analysis/factors/__init__.py`: `71341F2AA48A73EC9B8D94E25F74DDCBEE5E6FDB4B9A45C887A8D8328F45248C`
- `analysis/factors/registry.py`: `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43`
- `analysis/factors/daily.py`: `05FDB3C02420218908570104B130D17D316A94EF467D76EF17FF6DD8D2FF12D7`
- `analysis/panel/features.py`: `3E7FD79044AE7A196A220EA329CD4765EAF6D849F40E36E8D389BEBCBBD37A8F`
- `analysis/decision_framework.py`: `8A8E24F811EBA0275AFB8DE8D3964B7317135D956155B15665442556D34F417A`

尚未出现 `P2_IMPLEMENTATION_WORKER1_20261027.md`，且源码正收口；这些hash仅为审查观察点，不等同写者冻结hash。

### 当前公式、窗口与时间核对

- `registry.py:12-54` 注册六个因子，key、version、单位、窗口、最低记录数、必要字段、MA/ATR平滑和logvol `ddof=1` 与任务卡冻结公式一致。
- `daily.py:328-354` 收益窗口为lag+1且切片含尾bar；MA20取尾20个close；`daily.py:359-389` ATR用14个TR和此前一根close，尾价为分母，SMA；`daily.py:390-402` logvol从21个close构造20个log returns并除以n-1，不年化。未见移窗到t之后、自动选最后非空行或对记录排序/去重。
- `daily.py:31-46,95-98,273-298` 日期按卡v1.1转Asia/Shanghai日键，检查非法/重复/非升序；panel只在有真实`DatetimeIndex`且无日期列时转Python datetime（`panel/features.py:49-64`）。
- `daily.py:201-204,238-239` provisional状态被保留并给原因，模型资格固定false；数值仍作为临时证据计算，没有回退t。缺provisional保持null并标unknown。
- `daily.py:129-164` 每因子required/actual/valid使用尾窗记录数，没有通过删坏行补足。ATR的15条依赖中首条只需此前收盘，后14条需H/L/C；与14TR+前收合同相符。
- 收盘异常按各因子尾依赖窗口检查（`daily.py:318-402`），不相关的更早行不会全局污染；结构日期/顺序异常则全组失败（`daily.py:273-315`），符合任务卡。
- `panel/features.py:17-66,132-174` 复制DataFrame、拒绝非日线频率且只新增证据；`decision_framework.py:130-153,373` 对证据作结构透传，未发现该字段进入旧score/risk/recommendation计算的证据。

### 需写者处理或明确知悉的当前风险

1. **P1 `record_count` 以数值相等代替整数类型验证。** `daily.py:220-221,293-295` 对`bool`排除，但`3.0 == 3`成立，因此浮点`record_count=3.0`会通过契约行数一致检查并被声明为`declared_p1_reference`。任务卡要求P1 record_count与本次实际list记录数一致，通常是整数计数；建议要求非布尔整数（如JSON integer）后再接受引用。该问题不改变因子数值，只影响引用状态可信标记。
2. **日期别名中一个无效次字段会被静默忽略。** `_date_aliases_conflict`（`daily.py:95-98`）先把各别名解析失败的key过滤掉，再比较集合；例如同一行`date='2026-01-02'`及`timestamp='not-a-date'`只会采用date且不标别名冲突。若同一行重复提供的日期别名应共同描述同一条观测，建议只要存在别名但不可解析就标结构原因；若任务卡允许严格优先级忽略次字段，应在实现报告注明。任务卡v1.1未直接规定这种“无效次别名”语义，故列为待裁决/补充说明，不判断为已违反冻结公式。
3. **Observation-count含义一致性：** `observation_counts.atr14_ratio.valid`（`daily.py:145-156`）按角色计数：首行前收有效算一条，后14行有效TR算一条。该口径可接受，但overall `reason_codes`中的`invalid_ohlc_in_tr_window`较宽泛；若出现前收缺失，计数能定位有效记录数，建议保持此计数而不改公式。

### v1.1与§8.1

§8的日期/时区、provisional、observation_counts与声明式P1引用规则已落实到当前稿；§8.1的computed_input_sha256/input_hash_scope旧定义保留从静态片段看与任务卡一致。该复核没有声称独立核实P1原始来源hash，也没有把因子证据赋予分析/模型资格。`analysis_allowed=false`或data_status unavailable会作为contract reason/status保留，同时任务卡要求允许数值证据但不放行；当前按代码路径只记入overall reasons及附属字段，需组长验收确认面向消费者的状态展示足够明确。

本节是静态复核，不是测试结论。待工人1发出源码冻结通知与最终报告后，应按冻结hash重新确认以上行号/问题是否仍存在；未冻结前不把本节快照当验收基线。无代码修改、无测试。

## 冻结源码复核（Worker 1 声明冻结后；2026-10-27）

Worker 1 实施报告SHA256与指定值匹配：`D566158ADABB8B8689E75F40B11532FA25C2F481EAF93779C388C7D6EB7FE6A6`。当前五个业务文件SHA256也与该报告冻结表一致：

- `analysis/factors/__init__.py`: `71341F2AA48A73EC9B8D94E25F74DDCBEE5E6FDB4B9A45C887A8D8328F45248C`
- `analysis/factors/registry.py`: `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43`
- `analysis/factors/daily.py`: `11D913673834854058B8CBD23D4C35077EFB644DB7904D42941D91E9EB465C6D`
- `analysis/panel/features.py`: `12F5B51D0ECCEED4978DA4809EC32129E0880D3EB9681929E98FF26FB9A53E57`
- `analysis/decision_framework.py`: `E07F8BCB657D9D6EA910A400B67777229FA534CC8F7691B10788F57C41720205`

### 公式/时间/缺失/消费者结论

静态复核确认此前公式结论成立：returns用`k+1`收盘，MA20用尾20收盘；ATR用14个TR及前收、简单平均；logvol使用21收盘生成20个log returns、样本标准差ddof=1且不年化。所有窗口含当前输入尾行，没有查看未来行。公式实现位于`daily.py:328-402`，registry定义于`registry.py:11-55`。

缺失语义也符合冻结卡：未排序/去重/删除行；日期结构错误阻断整组；必需OHLC错误按各因子尾依赖窗生效；ATR只检查TR依赖的H/L/C；量额不加入六项依赖。`observation_counts`按原始实际尾窗报required/actual/valid（`daily.py:129-164`），缺值不靠压缩记录补窗。P1 unavailable/analysis_allowed false、provisional/unknown及原因会留在证据元数据中，数值资格与模型资格分开，`eligible_for_model`恒false（`daily.py:185-204,238-245,418-425`）。Panel深拷贝输入，且只给真实DatetimeIndex补日期（`panel/features.py:17-66`）；decision层校验版本、键/值掩码/计数等再透传，不把因子加入旧分数或风险（`decision_framework.py:130-183,373`）。§8.1的旧指纹定义未改，实施报告声称与之前冻结值比较。

### 审查发现 / 关闭条件

1. **P1引用的`record_count`类型接受过宽：建议修正后再判引用闭环。** `daily.py:220-221`与`:293-295`只排除了bool并使用相等比较。JSON/Python浮点`3.0 == 3`，所以合同的`record_count=3.0`仍可能被作为一致并写出`input_ref_status="declared_p1_reference"`。v1.1把该字段定义为记录数且要求与本批实际list记录数一致；建议只接受非布尔整数（并不改变本批分母），否则hash=null、状态unverified、附稳定类型/一致性reason。这是本报告认为的实质输入引用完整性缺口；不影响因子数值正确性，但建议进入P2处理版关闭后再过门。
2. **无效次级日期别名没有被认定为conflict：建议明确或收口。** `daily.py:95-98`先把所有无法解析的别名从keys过滤，再检查剩余集合；同一行若`date`有效而`timestamp`存在但非法，会继续以优先级字段计算，且无结构原因。Worker1实施报告笼统写“冲突日期别名导致结构无效”；当前实现只覆盖多个可解析且日键不同的情况，不覆盖存在但非法的次别名。建议该情况也标结构无效，或由主管明确date优先级允许忽略次字段并修正报告措辞。需避免输入身份字段出现互相矛盾时被静默忽略。
3. `_window_observation_counts`的ATR有效计数与公式角色相符：首条观测只供应`C[t-14]`，后14条供应TR所需H/L/C；数值计算使用同一依赖窗。当前没有发现观察到的计数会通过删坏行增加。

除上述两项外，六个数值公式、时间窗、per-factor mask、provisional只作临时证据、引用仅声明不背书上游真实性、panel适配与decision旁路的静态逻辑未见其他公式/窗口/时间阻塞。任务卡§8.1明确的input_hash_scope口径维持不变。

### 验收状态和边界

本报告只做静态审查。没有运行任何测试，不能确认数值oracle、D01-D14、panel/decision before/after对照或runner隔离结果。Worker 1也明确P2尚待组长验收；故本审查不是P2 ACCEPTED结论。建议组长把以上两项纳入首次固定用例/审查闭环：浮点record_count必须unverified；date有效+次alias非法应按裁决行为给明确结果。未改变测试门槛。

## 两项定向修复复核（2026-10-27）

仅按主管给定的两项最小修复要求复核当前隔离副本；未改源码、未运行测试。

- **`record_count` 类型：已关闭（静态）。** 当前 `analysis/factors/daily.py` 在合同校验处要求 `int` 且排除 `bool`，声明 `declared_p1_reference` 处也再次要求非布尔整数并与本批行数相等。因此 `3.0` 不会通过引用声明。源码 SHA-256 为 `900623CBD2B45385B56C67E5F22CD3D8B162151C4C9FE85D879C571D174DC305`，与 Worker 1 最新实施报告冻结表一致。
- **非法次级日期别名：仍未关闭。** `_date_aliases_conflict` 将每个别名解析后只保留非空日期键；所以若优先日期字段有效，而另一个已存在的次级字段为非空非法值，该字段会被静默忽略。当前结构校验只可能添加 `conflicting_date_aliases`，未找到 `invalid_date_alias`。依主管裁决，缺失次级别名应允许；存在且非空但无法解析的次级别名应给 `invalid_date_alias`；两个均有效但规范日期不一致时可继续给独立的冲突原因。此项需要新的隔离补丁及重算冻结哈希后再复核，不能由本报告当作通过。

**复核范围/限制：** 以上是源码静态检查；不证明运行时路径或验收通过。Worker 1 最新报告记录的 `daily.py` 哈希与当前文件相符；当前尚未看到针对非法次级别名的实现，也未启动或改变任何采集、评分或测试进程。

## 最新两项冻结补丁复核（2026-10-27）

按最新交接只复核 `record_count` 与日期别名，不运行测试或修改实现。

- **`record_count`：静态通过。** `daily.py` 当前拒绝 bool、非 int（包括 3.0）和与本批行数不等的合同值；声明 P1 引用时再次校验非布尔整数及相等性。
- **非法非空日期别名：主路径静态通过。** `_has_invalid_nonempty_date_alias` 对已存在的非空、无法解析字段返回 true，并在行结构校验时加入 `invalid_date_alias`。缺失字段、`None` 和空白字符串被跳过，符合主管裁决。当前 `_date_aliases_conflict` 对正常的多个有效且日期不同的别名仍识别为 `conflicting_date_aliases`。
- **保留一个混合输入边界。** `_date_aliases_conflict` 遇到第一个非法非空别名即 `return False`，因此若同一行还存在两个有效但彼此冲突的别名，它不会另报 `conflicting_date_aliases`；该行会有 `invalid_date_alias`，所以仍被结构阻断，但“非法原因”和“有效别名冲突原因”不能同时完整呈现。若验收要求原因独立可并存，应在新补丁中忽略不可解析项继续收集其余有效日期键，而非遇非法值提前返回。该边界不否定两项主修复，但应在报告中注明或由负责人确定是否纳入此最小补丁。

当前 `analysis/factors/daily.py` SHA-256 为 `83CA695BF3CE2D0A2B26248A384372B5D706B153ABC37F70E246D89570320A0E`，与 Worker 1 最新实施报告的冻结值一致；实施报告 SHA-256 为 `8C3BD82BE4E594C5FB19AE547CFDC4237E68A8E400ABF53C1D10A447A1FD061F`。本结论是静态复核，不是测试/验收结果。
