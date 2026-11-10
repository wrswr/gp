# P1 C01—C18 用例具体化审查（Worker 4）

日期：2026-10-27（Asia/Shanghai）  
范围：只读审查任务卡和现有调用路径；未改源码/测试/任务卡，未运行测试。  
审查依据：`docs/implementation/INTEGRATION_P1_TASK_CARD_20261027.md` §3、§5、§6；`docs/research/LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md` §4、§8、§10。实现路径只读核对 `webui/services/kline_service.py`，重点 `get_payload` 1351 起、当前研判门 1412 起、报价叠加 1475—1500 及各返回分支 1500—1718。

## 审查结论

矩阵覆盖方向正确，但 C03、C06、C12、C15、C18 尚缺唯一、可机械判定的规范；C09、C13、C14、C17 的“允许展示/允许分析/是否完整”需要拆开判定。以下给每项固定输入、预期状态、通过条件与建议分母。涉及门槛选择的地方标为“建议主管裁决”，本报告不改冻结门槛。

下列记录样本均表示服务返回的 `records` 行，最低字段形如 `{date,open,high,low,close,volume,amount}`；如果记录用 `timestamps`，解析器应先按同一规范转为合同时间键。示例为验收样本提案，不代表已经执行。

## C01—C18 逐项验收条件

| 用例 | 固定输入 / 变体 | 预期状态与通过条件 | 分母、边界与审查建议 |
|---|---|---|---|
| C01 | 请求 `code=600460`、`period=daily`、`purpose=display_history`；2根日线：`2026-10-23 (O=10,H=11,L=9,C=10.5)`、`2026-10-26 (O=10.5,H=11,L=10,C=10.8)`，volume/amount 为有限非负数；request_at 为带时区 `2026-10-27T09:00:00+08:00`。 | 返回原 payload 加 `input_contract.schema_version=lumo-quant-input-v1`；`record_count=2`、`valid_record_count=2`、`last_bar_at=2026-10-26`；原 payload 深比较不变；按展示用途不获得 current_review 资格。 | 原记录分母=返回 records 的2行；不应拿 `range_coverage.observed_bar_count` 替换记录数。建议把“不得改原 payload”解释为合同函数纯函数不就地改变传入对象。 |
| C02 | 对 C01 完全相同 payload 分别 request_at=`09:00` 和 `15:00`；另建 C=10.81 的变体。 | 两合同的 input_hash 相同，仅 request_at 不同；改有效 close 后 hash 必变。对 request_at 的字段差异应只有 request_at。 | 精确算法固定后测试期望 64 位 SHA256；避免只断言“非空”。若合同中 cache_status、data_status随请求时刻变化，则这类状态不应被暗中混入 input_hash。 |
| C03 | 同一2行输入两种编码：一份日期 `2026-10-26`、价格 `10` / `10.5`，另一份日期等价 ISO datetime `2026-10-26T00:00:00`、整数/浮点等值表示（10.0/10.50）；字段顺序反转。 | 规范后同一日线时间键、价格十进制值、字段序列和 hash；原展示 records 不要求重写。若两种时间表达不能安全证明等价，则应返回不同状态/明确原因，不能默认为等价。 | 需主管裁决规范：日线时间键是否一律取日期；无时区午夜 datetime 是否等价日期；数值用 Decimal 字符串还是定点 JSON number；价格精度/舍入位数；键顺序、Unicode、负零规则。该选择影响稳定hash，是冻结合同必需项。 |
| C04 | C01 的内容分别设置 `source=sina` / `efinance`；`adjustment=qfq` / `unknown`。 | 来源或复权变化必须改 hash；缺复权证据时 adjustment 为 `unknown` 并有 reason，不因 `efinance` 名称自动标成 qfq。 | 固定其它输入，单变量变更；同时检查 source 从 `sina` 到 `sina:stale-cache` 时是源身份变化还是仅 cache_status 变化。建议 hash 输入只用经规范化的provider/source身份、复权身份和行情记录，不纳入装饰性缓存状态。 |
| C05 | 两变体：payload 无 `received_at`；payload 有 `received_at=2026-10-27T09:00:00`（无时区）。 | 两者合同 `received_at=null`，带不同稳定 reason code；绝不可复制 request_at 到 received_at。合法 `2026-10-27T08:59:00+08:00` 原样规范保留。 | 缺失与格式非法可用不同原因；都不能推断为刚收到。对比原字段和合同字段，禁止根据服务“现在”补时戳。 |
| C06 | A：`request_at=2026-10-27T09:00+08:00`，末bar日期 `2026-10-28`；B：末bar日期为 `2026-10-27`；C：15分钟bar时间为 request_at 之后1分钟。 | 未来输入须有明确的机器状态/reason，并且 `analysis_allowed=false`；日线 last_bar_at 保留日期粒度，不能输出伪造的 `15:00 received_at`。同日未完成日K与真正未来交易日不可混为一类。 | **建议主管裁决：** 以 request_at 的哪个时区/交易所时区比较；同日未完成日线是 provisional 还是 future；分钟bar比较是否用 UTC instant；超过时钟但交易日历 unknown 时是否仅报 future_observation，不拒绝事实显示。任务卡要求“未来日期有明确状态”，但 data_status枚举目前仅 unavailable/invalid/available_with_gaps/available，没有专门 future 值，应以 reason code 表示还是增加状态需裁决。 |
| C07 | payload `available=false, records=[]`，source `sina+efinance`；分别带 detail 401-like字样、超时消息和空结果，但没有结构化原始HTTP状态。 | `data_status=unavailable`、analysis_allowed=false、record_count=0；合同不含旧 records/旧研判；只有原 payload 明确结构化给出的授权/错误状态可传，不能从自由文本猜 401/403。 | 失败源尝试数建议另设源级diagnostic分母，不计入行情记录 `record_count`。如果 source错误被合并成字符串，测试只检查稳定 reason 分类，不比较易变message。 |
| C08 | 同一两根旧缓存行情 `available=true`、`cache_status=stale_fallback`、`data_stale=true`、purpose=`display_history`，与一份 fresh `current_review` 分开传入。 | 历史payload可 `data_status=available` 并显示，但 stale 状态与原因保留且 `analysis_allowed=false`；display_history绝不升级为 current_review。current_review旧缓存分支若服务本来返回 `available=false,records=[]`，合同按这份返回如实表达。 | 需将“历史缓存”明确为可读历史行情，不等于历史回测分析资格。不得通过改purpose或重用另一请求的合同来放行。 |
| C09 | A：current_review、data_stale=true；B：permission_state=unknown_or_denied；C：range_coverage.complete=false/latest_refreshed=false；D：gap_status=unknown_expected_timeline。 | 每个输入保留相应门状态与稳定原因；analysis_allowed=false；不能因 records 非空或 availability显示为true而覆盖旧门。不同门原因同时存在时都可审计（reason_codes稳定排序）。 | 任务卡的“原样表述”有歧义：应原样保留原字段值，还是reason code必须逐字映射？建议条件为输入原字段不被改写，并把每个触发阻断映射到固定 reason code；若多门同时失败，不要求哪个作为单一首因。需主管裁决 reason_codes 的集合/优先级而非放宽门。 |
| C10 | 每条分别将 open/high/low/close 设为 `NaN`、`+Inf`、`-Inf`、0、-1、`true`；另将 amount/volume 设为 Inf。 | 必要 OHLC异常行 valid=false；NaN/Inf不得序列化成非标准 JSON，也不进入hash的有效价格输入。布尔不得当整数价格。只影响必需OHLC的错误决定必要输入是否被拒；可选量额错误单列可选缺失/质量原因。 | 一行坏、一行好时 record_count=2，valid_record_count=1；单条坏行的 data_status 应按现有任务卡判 invalid还是available_with_gaps需与C11统一。JSON用 strict序列化拒绝 NaN常量。 |
| C11 | A：`H < max(O,C)`；B：`L > min(O,C)`；C：`H < L`；D：date=`2026-02-30`；E：价格符合边界且等值。 | A—D对应行无效并记录具体字段/时间错误；E有效（等号是合法边界）；有效行情不被丢失。 | 固定逐行分母。例如5条原行，2条有效、3条OHLC/日期无效；所有3条reason都可对到原行。月份日期严格校验，不能只匹配日期字符串格式。 |
| C12 | A：3行有序唯一；B：完全相同的同日行重复；C：同日同键但close不同；D：两根有效bar乱序。 | B/C不能静默去重后声称原输入完整；C必须 invalid或冲突原因；D不得因内部排序后不提示而伪称完整。A为完整基线。hash须由真实规范输入计算，不把冲突任意选择为最后值。 | **建议主管裁决：** record_count定义原始返回总行数；valid_record_count是逐行有效数（重复行也逐行计）；增加 effective_unique_record_count 或 duplicate_count 才能说明分析候选分母。相同内容重复是否可折叠但标重复，与冲突重复是否一律不分析，任务卡未明确。乱序是否使analysis_allowed=false，还是稳定排序、保留order_violation且仅阻止“完整性”，也应裁决。 |
| C13 | A：OHLC有效但无 volume/amount 键；B：`volume=null, amount=null`；C：volume全0且amount全0；D：部分负量/NaN量额。 | A—D有效OHLC仍按必要行情规则评估；missing_fields/optional reason明确；不补填有效零、不制造VWAP/因子。volume/amount质量不合格不得计入必要OHLC无效分子。 | 记录“可选字段缺失数/无效数”建议按原始行统计；volume=0是原值零、不是缺失，但 all-zero 应记录 `zero_volume_all`/`zero_amount_all` 并禁用依赖指标。是否负成交量仅属可选无效还是拒绝对应因子需按现有因子合同，P1不新增因子。 |
| C14 | 完整性证据三变体：缺 `range_coverage`；有 `complete=false`；有可信 `complete=true`、可信时间线来源/版本。行情本身都为2行有效。 | 缺证据时 `completeness=unknown`；不得因 `record_count=expected_count` 自行补完整。data_status描述记录事实，completeness描述时间线覆盖，analysis_allowed按用途/已有门/必要质量独立计算，三者不互相推出。 | 通过条件应分别断言三字段，不可只断言analysis_allowed。**建议主管裁决：** display_history是否可在completeness unknown时analysis_allowed=true（通常只表示进入普通当前研判？）需按purpose和既有Kline门明确；任务卡仅禁止“未知自动升级完整”，并未规定未知是否一律禁止有限分析。 |
| C15 | 按 `get_payload` 真实调用路径覆盖下列有payload的分支：current_review前置阻断（缺trusted timeline、缺range capability、cap不完整、rights blocked，4种）；Sina fresh成功；efinance fresh成功；两源current_review均无可用记录；current_review stale efinance；current_review stale Sina；current_review local历史缓存；display_history stale efinance；display_history stale Sina；display_history local fallback；Sina报错全无缓存；源权限全部阻断；普通双源miss。 | 每个非空payload返回均包含合法结构 `input_contract`；该合同与该分支同payload的code/period/purpose/source/records一致。前置阻断、失败、过期当前review均analysis_allowed=false；历史显示分支可依合同表示可展示，但不获得current_review资格；真实失败不得返回残留结论。 | `get_payload` 1351；前置阻断 1371—1410；fresh Sina 1486—1519；current失败 1538—1547；fresh efinance 1548—1578；stale分支1580—1644；local 1646—1685；失败/权限/空结果1687—1718。验收分母建议是所有可达非None payload出口（参数非法返回 `(None,error)` 单列C16），至少13类、按代码实际可达出口汇总，而非只抽1个成功/失败。任务卡写“所有非空payload出口”应覆盖未来新增return。 |
| C16 | A：旧调用者读取 `available/records/source/purpose/received_at/data_stale/range_coverage`；B：非法code触发 `(None,'Invalid stock code')`。 | A：原字段仍存在、值/类型不因增加合同破坏；新字段可加。B：返回仍是二元tuple且payload为None、error保持原错误协议，不试图给None附合同或改变为HTTP新形状。 | 不只断言“没有异常”：比较旧字段集合及对旧默认fixture的关键值；确认合法旧消费代码可读。HTTP路由直接转交payload（任务卡kline_service.py与robyn_app.py:612），因此合同在服务层已含且无需另改协议。 |
| C17 | A：display_history日线末bar为今天、quote `{price:11,updated_at:09:30}` 且 `applied=true`；B：quote存在但无效价；C：末bar日期不是今天；D：5m盘中记录；E：current_review。 | P1合同描述送入分析的实际记录；A如报价已被 `_apply_quote_to_records` 覆盖，hash须反映最终close=11；quote块/updated_at不能冒充行情K线received_at。B/C不改bar；D/E不得执行日线实时报价叠加，不绕过盘中新鲜度/许可/时间线合同。 | 服务当前在 display_history + 1d 条件下允许 quote overlay（1475—1500），且就地改 records（1280—1301）；P1生成合同的调用时点必须裁决为叠加前还是后。为让hash代表实际返回/展示记录建议在返回payload最终组装时计算，且另保存quote引用，不用 `quote.updated_at` 充当bar接收证据。不要因此改算法。 |
| C18 | A：4条原始records：2条有效、1条坏OHLC、1条坏日期；B：服务返回失败records=[]但有detail；C：同输入严格JSON dump；D：在C基础上reason列表顺序或message改变。 | A：record_count=4、valid_record_count=2、invalid=2可由reason按行对账；B记录数为0且不伪造行情错误数；C可用严格JSON（拒绝NaN/Inf）；D合同reason_codes去重稳定排序，input_hash不因message/错误文本/request_at改变。有效改动必须变hash。 | **关键歧义/建议主管裁决：** “错误日志”是否指每条坏记录、源访问错误、或系统print日志？18项合同只有记录级`missing_fields/reason_codes`，无provider-attempt计数。建议分母拆开：行情行分母=`record_count`；必要OHLC有效率=`valid_record_count / record_count`（record_count=0时报NA而非0%）；源尝试失败分母单独计`provider_attempt_count`/`provider_failure_count`或明确不属于input_contract；错误日志是观测产物不能要求逐日志条数等于坏行数。 |

## 需主管裁决的最小问题

1. 冻结C03 canonical encoding：日线日期/分钟时区，数值规范精度、字段键顺序，以及稳定hash实际纳入的字段。
2. 冻结C06 future/provisional语义：交易所时区、日线当日未收盘、未知日历和未来分钟的状态及其对 analysis_allowed 的影响。
3. 冻结C12与C18分母：重复、冲突、乱序时 `valid_record_count`/唯一有效记录数定义；源尝试错误与坏行情行分别统计。
4. 冻结C14 completeness unknown 与有限用途分析的关系。保持“未知不自动变完整”，不要求未证实的完整性门被放松。
5. 冻结C15全分支清单和C17合同计算时点（quote overlay前/后）。建议覆盖所有可达payload出口，并以返回记录计算hash；保持显示quote和bar接收证据分离。

以上均为验收用例具体化与歧义提示，不是测试结果或实现结论。未运行测试，未形成C01—C18通过/失败统计。

## 第二阶段：按任务卡§3.1—3.3静态对照草稿与验收测试

复核对象：`analysis/quant_contracts.py`、`webui/services/kline_service.py` 中 `get_payload` 包装，以及 `tests/test_quant_input_contract.py`。以下是源码/断言静态审查，不是pytest结果。

### 已与最新裁决吻合的关键点

- **C08：** §3.2第6点明确 `display_history` 的 `analysis_allowed` 不获得当前研判资格。测试 181—197 同时构造 stale display 与 current_review，分别断言 display 的数据可用但分析门关闭、current stale 门关闭；核心要求已覆盖。
- **C13：** §3.1明确可选量额不能扣必要OHLC有效行数。测试 260—269 用 `volume=None, amount=None` 与全零两例，都断言 `valid_record_count==1`；missing 还检查 optional原因、全零不生成VWAP。建议补缺少键而不是显式None的变体，确认 `_pick` 的 absent-path；当前草稿也把可选字段独立计数（`analysis/quant_contracts.py` 380—390）。
- **C05：** §3.3要求 local 文件回退的老 `received_at` 不可提升为可信接收时刻。测试 126—143 构造 `source=local:*`、local_fallback 且含格式合法的旧时间戳，断言合同时间为null；业务草稿 191—201 按本地来源置空，方向正确。但断言的reason文字与草稿不一致，见下方阻塞项。
- **C17：** §3.2第7点冻结“对最终返回payload中实际records（含已叠加OHLC）计算hash，不纳入易变quote时间/展示字段”。测试 362—398 断言收盘价被报价覆盖、重建hash一致、改 quote_updated_at 不改hash、改最终close改变hash，主要内容已覆盖。

### C01—C18覆盖盘点与最小建议

| 用例 | 静态覆盖判断 | 最小修正建议（不改门槛） |
|---|---|---|
| C01 | 有：69—79 检版本、纯函数、code/frequency/purpose；没有直接断言记录数或字段齐全。 | 若组长需要合同最低schema烟测，在此加 `record_count/valid_record_count/last_bar_at/data_status` 的基础断言；P1综合C18已有数量检查。 |
| C02 | 有：81—90 请求时刻不影响hash，价格变动改变hash。 | 通过断言形状合适；建议再断言两次合同除request_at外的确定性字段相等，以捕获未进入hash但不稳定的残余输出。 |
| C03 | 有：92—109 检等价日期/数值、负零、顺序与重复内容参与hash，符合§3.2第1—2点。 | 合法ISO时间的上海日归一、字段顺序无关均有样本。可加重复样本的 `duplicate_count`/`analysis_allowed=false` 到C12，不需扩大本项。 |
| C04 | 有：111—123 检来源/复权影响hash、stale装饰不影响hash、unknown不猜，符合§3.2第3点。 | 可通过。 |
| C05 | 部分：126—143 检缺失/naive时间及local旧假时间置空；local reason断言与当前草稿精确不符。 | 见下面阻塞项。普通缺失和无时区分别有reason关键词断言。 |
| C06 | 有：146—154 检日线日期粒度和未来bar禁止入分析；request_at固定。 | 建议补已明确的同日未完成bar样本：仅在payload `quote.applied=true` 时 `provisional=true`；无形成中证据时 provisional=null并给completion unknown。当前测试只测未来日。 |
| C07 | 有：156—179 两样本检全无行情与布尔source_policy不能猜401/403。 | 可通过；建议确认error message/details不进入reason/hash。§3.3禁止因布尔门再次询问权限源，测试采用注入payload，适合纯函数边界。 |
| C08 | 有且与新裁决一致：181—197 明确 `display_history` stale `data_status=available`、`analysis_allowed=false`；current stale也false。 | 通过。可选加 display_history 新鲜数据仍 `analysis_allowed=false`，因为§3.2是对所有display_history固定关闭，不只是stale时关闭。 |
| C09 | 部分：199—213 检rights与unknown timeline两种阻断；未测已有freshness/coverage/fill/persist/latest gates逐一不满足。 | 至少构造current_review的 records齐全但依次将 `data_stale=true`、`range_coverage.complete=false`、`range_fill_persisted=false`、`range_latest_refreshed=false`、coverage persisted/latest false，逐项断言false；再有一组所有门满足断言true，证明未把门永久封死。 |
| C10 | 部分：215—229 检NaN、+Inf、零价和布尔价，全坏行，严格json。 | 冻结矩阵另要求-Inf和负价；建议补入并加一条OHLC其它字段有效的样本，避免全坏行只验证总状态。 |
| C11 | 部分：231—243 检非法时间和两种OHLC越界；仅断言reason非空。 | 加明确原因码断言（非法日期、H<max(O,C)、L>min(O,C)）；补 `H<L` 与边界相等合法例。任务卡说明确报告，非空整体合同不证明原因可定位。 |
| C12 | 部分：245—258 有冲突重复与乱序混合输入，检查原计数和 completeness不完整；未断言列表诊断数/analysis_allowed关闭，也无完全相同重复行样本。 | 分成 exact duplicate 与 conflicting duplicate；断言 `duplicate_count`、`conflicting_duplicate_count`、`out_of_order_count` 及 `analysis_allowed is False`。同一混合样本同时触发多个原因，不能证明各计数分母单独正确。 |
| C13 | 有：260—269 明确None可选字段和全零不扣valid行、不生成VWAP。 | 加一个删掉volume/amount键的输入，断言 `valid_record_count`不扣、两项 missing原因存在；建议不以整个contract不含字符串“vwap”作为唯一因子未生成证明（语义可接受但较宽松）。 |
| C14 | 部分：272—279 检unknown completeness与available/行数分开。 | 增加 `analysis_allowed is False`（此display_history场景按§3.2第6点必须false）；再分别用可信complete=true/false证据检查 completeness值，覆盖三态。 |
| C15 | 明显不足：282—322 真实get_payload仅调用3种配置：普通display成功、display stale缓存、source_policy false失败。没有当前研判各前置阻断/成功/失败、fresh efinance、current stale双源、本地回退及其假received时间分支。 | 按§3.2第7点建立参数化真实出口清单；每个可达非空payload都断言合同存在且`schema_version`正确，`(None,error)`另由C16测。当前用一个 `allowed=False` 的display_history不足以代表所有阻断出口，也未覆盖所有failed return。 |
| C16 | 部分：324—331 只检非法code `(None,error)` 协议，不检合法旧payload字段兼容。 | 在C15正常返回增加字段集和值断言：`available/records/source/purpose/received_at/data_stale/range_coverage` 保持原字段和值/类型。 |
| C17 | 部分：334—360 权限门阻止5m当前研判quote调用；362—398 检日线quote应用后的OHLC hash。前者 `if payload.get(input_contract)` 条件式断言会在合同完全缺失时跳过。后者日期不是固定值。 | 删除“若合同存在才断言”的条件，要求阻断出口必有合同。日线overlay样本改用固定上海日期+注入/monkeypatch时钟确保服务today与request_at一致；不要 `date.today()`。确认fixture是确定性且不需连接实时quote。 |
| C18 | 部分：401—408 检record_count与列表长度、valid数区间、至少一坏行、严格JSON。 | 固定4行/2有效/2无效，断言 `invalid_record_count==2`，`row_reason_counts`或逐行原因可对账，每行多原因只扣一次。当前2条样本+不等式不能验证§3.1规定的分原因计数与失败行去重。 |

### 当前静态发现的明确矛盾/覆盖缺口

1. **C05 reason码断言不匹配：** `tests/test_quant_input_contract.py:139` 精确要求 `received_at_unavailable_for_local_file`；`analysis/quant_contracts.py:197` 实际产出 `local_fallback_receive_time_unverified`。两者语义近似，但冻结验收精确断言会不通过。建议组长/主管统一一个稳定reason字符串：要么实现改为测试约定，要么由主管裁决后将测试改为冻结的实现前语义；不要同时保留两个同义码来模糊通过。本审查不选边、不改测试。
2. **C15分支分母不足：** 现有服务测试只触达正常、展示缓存、权限拒绝3类配置；任务卡§3.2第7点要求所有可达非空payload出口。至少还缺 current_review 缺timeline/capability/cap completeness/rights阻断、current在线成功、两源当前失败、current stale/local拒绝、display本地回退、Sina错误、普通miss等出口。即使辅助函数存在，也不能以未被真实调用链触达来证明分支附合同。
3. **C17非确定时钟且断言可漏合同：** `tests/test_quant_input_contract.py:367` 用 `date.today()`，原生服务按 `datetime.date.today()` 判断是否叠加（`kline_service.py:1321`）；运行跨日/环境日期变化时输入及分支不固定。其权利阻断测试358—359在 `input_contract` 缺失时跳过关键断言。建议固定时钟、对阻断分支强制索取合同。
4. **C12/C18未落实§3.1所冻结的错误分母：** §3.1要求坏行按行去重，同一坏行多原因不重复扣`valid_record_count`，保留分原因计数；现C18仅断言范围，不检该规则；C12把冲突和乱序混在一例，未逐项检查计数和分析门。

本轮没有运行pytest/测试runner，无通过率、失败率或耗时数据；上述“有/部分/不足”仅指断言静态覆盖判断。第二阶段仅更新本Worker独占报告。
