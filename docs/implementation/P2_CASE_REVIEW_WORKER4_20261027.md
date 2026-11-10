# P2 D01—D14 验收用例审查（Worker 4）

日期：2026-10-27（Asia/Shanghai）  
范围：按 `docs/implementation/INTEGRATION_P2_TASK_CARD_20261027.md` 静态审查D01—D14规格和测试准备边界；未写源码/测试、未运行测试。

## 当前可审查状态

任务卡明确测试文件归组长独占（§2、§6）。本次查看时，`tests/test_daily_factor_contract.py` 不存在，`analysis/factors/` 目录也不存在；所以没有现成测试/业务草稿可逐条对照。这是文件状态记录，不将未出现的测试当失败或通过。本报告给出组长编写冻结测试时可直接采用的独立样本、期望和覆盖点；源码写者只可在卡片准许且收到before_ready之后开始实现。

## D01 独立数值 oracle

建议固定21根升序日线，索引 `i=0..20`，交易日键用固定、合法、逐日递增的日期序列；定义 `C[i]=100+i`、`O[i]=C[i]`、`H[i]=C[i]+1`、`L[i]=C[i]-1`。volume/amount设为任意有限非负值，因六项不使用它们。最新bar `t=20`。Oracle由测试直接按任务卡公式及标准库 `math` 计算，不调用被测模块、注册表、panel或同一生产helper。

| 因子 | 独立期望 | 理由 |
|---|---:|---|
| `return_3d` | `120/117 - 1 = 1/39 ≈ 0.02564102564102564` | `C[t-3]=117`。 |
| `return_5d` | `120/115 - 1 = 1/23 ≈ 0.04347826086956522` | `C[t-5]=115`。 |
| `return_20d` | `120/100 - 1 = 0.2` | `C[t-20]=100`。 |
| `ma20_deviation` | `120/mean(101..120)-1 = 120/110.5-1 = 19/221 ≈ 0.08597285067873303` | 窗口含t，共20个收盘。 |
| `atr14_ratio` | `2/120 = 1/60 ≈ 0.01666666666666667` | 14个TR皆为2；ATR按简单算术均值。 |
| `log_volatility20` | `sqrt(sum((r[i]-mean(r))²)/19)`，`r[i]=log((100+i)/(99+i))`，`i=1..20` | 手工构造log收益序列后按ddof=1；不年化。oracle循环仅使用原始close和`math.log`/`math.fsum`，不使用`compute_daily_factors`或其公式helper。 |

建议使用绝对容差，例如 `1e-12`，并断言输出是小数比例而非乘100的百分数。C01若只检查key存在，不能替代本oracle。

## D01—D14 具体覆盖条件

| 用例 | 建议固定输入与独立预期 | 通过条件/注意事项 |
|---|---|---|
| D01 | 使用上面21行样本，逐项计算六个oracle。 | 六个key均有值；数值在预先声明容差内；`unit`/registry说明为比例。reference路径不得调用被测函数，不能只检查字段存在。 |
| D02 | 分别对各项构造 `min_records-1` 和 `min_records` 长度数据：return3 3/4、return5 5/6、return20 20/21、MA20 19/20、ATR14 14/15、logvol20 20/21。 | 前者对应因子 unavailable、值null、reason含实际/最低数；后者可用。因子是逐项warmup，不能把所有因子用一个全局21行门槛一起关闭。return窗口需要k+1个close；ATR 15行含一个前收盘。 |
| D03 | log波动率用非恒定log return，检查sample ddof=1；ATR另造15行：close/open全为100，TR[1..14]中13项=2，最后一项=9（最后一个高=108、低=99），故简单平均ATR=`(13*2+9)/14=35/14=2.5`，比率=`0.025`。 | log vol的variance分母为n−1=19而非20，且结果不乘sqrt(252)或其他年化因子；ATR期望明确为2.5而非Wilder递推。恒定TR样本无法区分SMA与Wilder，不足以验公式。 |
| D04 | 对21行基线取固定 `as_of=t20`；再准备一行`t21`未来价格。两个被测输入均在调用前切成相同t0..t20数据；另单独断言全量t0..t21会以t21为t，结果可随窗口移动。 | 只比较相同as_of切片时六项相同；不能要求把新尾bar加入后的“当前值”保持不变。接口无独立as_of参数，因此不可期待纯函数自动忽略records中的尾部未来行，除非实际输入合同明确给出切片语义。 |
| D05 | 分别将一个必需字段设为 `True`、NaN、+Inf、-Inf、0、负值；一行含多个异常，另行保持全部必要字段正确。 | 布尔不作为数字；非有限/非正OHLC给稳定字段原因；无效依赖不得产出数值；一行多原因仍只算一条失败记录。若单因子窗口不依赖该坏字段，依D07验证其他可用因子仍可计算。 |
| D06 | 独立三个结构样本：同时间键完全重复、同键但close冲突、日期/时间键倒序；再用非法日历日期如 `2026-02-30`。 | 不静默去重/排序/跳过后重拼窗口；完整records分母保留；列表结构问题原因稳定。任务卡说“结构时间错误整组不可用”，需测试六项均null/false，reason可定位。 |
| D07 | 以t=20、21行close=`100..120`为基础。在idx0将H设非法但保留close，idx0不属于最新任何因子窗口所需H/L，因此6项仍能按窗口可用；另在idx0将close缺失，则`t=20`时ret20/logvol需不可用，MA20、短收益和ATR可用（MA用idx1..20，ATR依赖close6..20及H/L7..20）。以t=21、idx1 close缺失，则return20/logvol不可用；MA20用idx2..21，return5/3用各自尾窗，ATR使用close7..21及H/L8..21，因此这些可保持可用。 | 逐项按任务卡依赖区间形成availability mask；不因一条早期无关坏行全局污染，也不丢坏行后拼数。最新一行close损坏时不得倒退选择前一有效bar作新的t。每项记录`observation_counts[key]={required,actual,valid}`：坏值存在时actual不得因剔除坏行而少计，valid反映窗口有效依赖数。 |
| D08 | 两份相同OHLC记录：一份完全不含volume/amount键，一份两列全0；可再单测一列null、一列非有限。 | 六项availability和值与基线相同；不制造VWAP、金额/成交量代理、0填补或新因子；可选缺失原因单独保留，valid记录数不被扣。 |
| D09 | 对输入records深拷贝；以list[dict]计算后比较原值；合同包含有限数字和null，再`json.dumps(...,allow_nan=False)`。 | 函数不就地排序、删除、改写行/日期；结果可严格JSON序列化。若测试要覆盖DatetimeIndex，应放panel适配测试；纯函数不要求pandas必需依赖。 |
| D10 | 注册表每一entry与冻结key逐项核对；分别无input_contract、合法v1且带hash、合法contract但无hash、错误version/错误frequency、错误64hex、record_count不符、last_bar_at不符、`available=false`或`analysis_allowed=false`。 | key集合严格为6项且版本/formula/window/min_records/unit/fields/ddof或smoothing/missing策略可对账。只有P1 schema v1、frequency=1d、64位hex hash且记录数/尾日期一致时为`declared_p1_reference`并引用原hash；不声称独立来源hash核验。缺/错/不一致时`input_hash=null,input_ref_status=unverified`且reason清楚；合同即使声明失败，仍可产生数值证据但保留状态/原因，不放行分析；`eligible_for_model=false`。 |
| D11 | 输入5m records及`input_contract.frequency=5m`；日线但`provisional=true`；日线provisional缺失/unknown。 | 非1d合同整组六项不可用。`provisional=true`时六项仍按同一个当前t公式计算数值（不退到昨日作t），完整标记临时证据和`provisional_input`，不称completed，`eligible_for_model=false`；缺标记时保留null/unknown，不推断已收盘。 |
| D12 | 相同OHLC与contract传入panel；取一份真正before `extract_features` 输出/冻结输入，再取after。 | `daily_factor_evidence.values`逐键等于纯入口；所有旧输出字段值必须深等于before，比较前只删除新键`daily_factor_evidence`，不可忽略嵌套变化或删除其他键。输入DataFrame副本/原对象内容不变；非日线输入应新增不可用证据、不改旧字段。 |
| D13 | 对无证据、合法证据、schema/version错误、缺factor key/availability/reason、overall畸形等各自固定一个`score_data`输入；每种输入分别运行真实before与after。 | 每对运行使用完全相同的`score_data`对象内容（含同一份证据时两边都含同一份），只在比较输出时剔除唯一新增输出键`daily_factor_evidence`；其余完整输出必须全等。缺证据为`not_provided`，错误证据稳定说明invalid而非重算；任何情况`score/risk/recommendation`不变。保持旧computed_input_sha256针对完整score_data的定义，不从hash输入排除新增证据、不改旧input_hash_scope；不得拿无证据与有证据的两个不同score_data要求指纹相等。 |
| D14 | 同一records重复算；仅改变request/receipt/cache/source label/额外metadata；同一可信input hash合同与完全缺合同分别执行。 | 相同记录与合同结果逐字段确定；纯metadata不改values/自算记录指纹。存在可信P1 hash时只引用该hash，不从metadata拼造新来源身份；没有可信合同则输入引用仍null/unverified，若另有records_hash须明确它只指当前本地records内容。改变一个有效close改变值与records身份。 |

## 测试规格边界与需确认点

1. **D04截止定义：** 函数接口没有`as_of`参数；验收明确按相同切片比较，不能错误声称它自动清除调用方传入的未来数据。
2. **D07窗口掩码：** 修正此前审查报告中一处示例错误：t=21的MA20窗口是idx2..21，所以idx1坏close不阻断MA20；该close只会使return20/logvol窗口缺值。ATR窗口实际使用TR idx8..21和前收盘idx7，故也不依赖idx1。此结论按冻结公式计算，不能照搬旧版报告描述。
3. **D11 provisional：** §8已冻结=true时仍输出当前t上临时数值、标记`provisional_input`并保持model eligibility false；测试按此断言。缺失则unknown，不推断完成。
4. **时间/引用与计数：** §8已冻结Shanghai日线日期、aware先转上海、naive按字面日期、分钟无时区不假装UTC；截止由调用者切片。因子逐项必须结构化给`required/actual/valid`。P1引用需严格校验版本、1d、64hex及记录数/尾日期一致，但该声明仍不是来源真实性证明；显式不可用/analysis=false保留状态，不赋模型资格。
4. **panel/decision before对照：** 需要组长冻结真实旧输出/输入fixture和摘要；只比较after两个消费者之间一致，无法证明旧字段兼容。按卡要求只剔除新增键，其它所有旧字段都比较。Decision的每个before/after pair输入必须相同；证据存在与否是不同输入case，分别配对，不跨case比较fingerprint。
6. **实现和测试当前缺席：** 本次及收到§8.1后只读复核时，指定 `analysis/factors/` 和 `tests/test_daily_factor_contract.py` 均不存在。没有测试断言可判为“已覆盖”；应等唯一写者/组长按任务流程产生并冻结后再做实物复审。

### D13 按任务卡§8.1追加裁决

旧decision `computed_input_sha256` 仍按完整 `score_data` 计算；不剔除`daily_factor_evidence`，不改`input_hash_scope`。D13兼容比较必须拿同一输入内容（包含同一份证据时两版本都带这份证据）分别跑before/after，仅剔除after新增输出键再比较全体旧字段。无证据输入、合法证据输入、畸形证据输入是不同case，各case内部配对；不跨case要求hash相等。任何证据状态均不得改变旧`score/risk/recommendation`。报告此前D13描述中的“完整字典比较”按此口径解释。

以上是按任务卡v1.1及§8.1更新后的测试规格建议，不是工程验收。未运行任何命令执行测试/编译或模型计算；不报告通过率、失败率或预测效果。

## 第三阶段：对已出现的 D01—D14 测试文件静态复审

复核时间：2026-10-27。当前任务卡 SHA256：`8849FBDF54E84A42CB31ABAE3B8ABC3F371F13E27FD542E534B2FF79F7C9A1AA`（与本轮通知的hash一致）；测试 SHA256：`0ADAED35EBCC2F947DE390165A2495CC73E667E32D4CC52117A15B4E2589F8E9`。测试文件及业务实现仅只读。以下“覆盖”表示静态断言覆盖，不代表测试执行通过。

| 用例 | 现有覆盖 | 静态审查与最小补充建议 |
|---|---|---|
| D01 | 有强覆盖。测试 `_oracle`（50—67）仅以普通Python序列、`math.log`、`statistics.fmean/stdev` 单独实现公式；D01（89—97）逐项 `pytest.approx` 检6值和available。 | 与任务卡独立oracle要求相符；非线性25行数据能避免某些错误公式巧合。建议加一个固定可手算的期望注释/常量，当前oracle函数值独立但逐次从同一输入计算，不是冻结的数值fixture。 |
| D02 | 有覆盖。对每项min−1和min分别断 availability/null/non-null（99—112）。 | 边界条数正确：3/4、5/6、20/21、19/20、14/15、20/21。尚未断言§8结构计数在边界的`required/actual/valid`及reason码`insufficient_records`，建议补，以防报错结构只返回null。 |
| D03 | 部分覆盖。非线性序列oracle的ATR/logvol与D01相同；D03（114—120）再次检查两个数值。 | 数值oracle可区分样本标准差/总体标准差、年化与不年化，且序列TR非恒定；但D03没有独立的定值基准或显式单位断言。建议加固定TR序列使简单均值与Wilder结果明显不同的手算值（旧报告建议的13个2加一个9，ATR=2.5、ratio=0.025），并明确assert不年化单位。 |
| D04 | 基本符合。25行切片与30行扩展（122—131），重切后各factor对同切片结果相等，扩展序列对它自身的oracle核对。 | 按任务卡只比较同一as_of切片，表述正确；这里实际追加行日期仍是Jan26—30而request/as_of无独立字段，测试是在调用方切片语义下，不证明函数识别“未来”。可在注释明说追加尾行仅用于证明调用方切片后的同结果。 |
| D05 | 部分覆盖。含 close bool/NaN/+Inf/0、high -Inf，每项按close或ATR依赖检查availability/null/reason（133—148）。 | 缺 `-Inf` close、负OHLC、open/high/low bool、非正low/high等变体；reason只检查非空，未核对稳定原因与field可定位。按范围最小建议补close -Inf/负值和单字段坏值原因码。多错误一行的次数去重可由D09/计数项补。 |
| D06 | 部分覆盖。完全重复（行152）、唯一行倒序（154）和非法日期（157）各独立变体；均检查分母保留、所有值null、所有因子reason非空（158—165）。 | 漏了“同一时间键但close冲突”这一类（完全重复不能覆盖conflict duplicate）。建议增加冲突重复样本；明确重复/乱序原因码及记录总数不缩水。非法时间输入完整。 |
| D07 | 核心窗口覆盖正确，且已按v1.1更正。t=21、idx1 close None；MA20可用，return20/logvol不可用，return3、ATR仍可用（168—184）。 | MA窗口 `idx2..21`、return20/logvol close窗口 `idx1..21`、ATR 的TR `idx8..21`及前收idx7，断言与公式一致。计数断言`valid<=actual<=len`太弱；测试仅精确断MA valid=20、return20 valid=20，未断`required/actual`，也未检`return5`实际=6且valid=6、ATR actual=15/valid=15、log actual=21/valid=20、MA actual=20。建议加这些冻结计数，保证不是通过丢坏行拼历史。 |
| D08 | 有覆盖。volume/amount完全省略与全零各一份，检查六因子值/availability与基线一致（186—195）。 | 符合“量额不入因子”，但可加`None`/NaN可选值样本并断因子reason/overall不误杀；不是D08通过的必要阻断项，因为任务卡主要门槛已测。 |
| D09 | 有覆盖。25行输入deepcopy、`json.dumps(allow_nan=False)`（197—203）。 | 符合纯函数输入不修改及严格JSON。无需扩展。 |
| D10 | 部分覆盖。合法P1 contract带版本/1d/64hex/行数/尾日期（205—219）；只额外测试行数不符。 | §8要求错误schema、非1d、错误hash格式、last_bar_at不符均不引用，并且显式`available=false`/`analysis_allowed=false`原因保留、数值仍可作说明、不得放行模型。当前缺这些反例和字段断言；建议将五类分别固定输入，并检查`input_hash=null/input_ref_status=unverified/eligible_for_model=false`及原因，合法case确认不冒称source真实性。 |
| D11 | 部分且关键裁决未被验证。5m合同（221—231）断全false/null；provisional case只断marker和reason非空、eligible false（232—242）。 | §8明确 `provisional=true` 应照当前t保留六个数值，不回退昨日；当前没有检查任何因子availability/value，与冻结语义不符。建议对25条非线性有效日线附`frequency=1d, provisional=true`，断六值等于oracle、六项可用、provisional true、各项/整体含稳定`provisional_input`原因、`eligible_for_model=false`；不把临时数值当模型资格。 |
| D12 | 部分覆盖。Panel调用（245—258）移除唯一新输出键后与导入before模块完整字典比较、比较纯oracle、比较DF未变。 | `current.daily_factor_evidence.values == _oracle(rows)` 而非与 `compute_daily_factors(rows)` 实际纯入口结果对比；这虽是独立公式oracle，不完全覆盖卡片要求的“panel新增证据值与纯入口相同”。建议加一份 `compute_daily_factors(rows)`，比较完整evidence或至少values/availability/input_ref。另目前DataFrame未传`input_contract`，不能验证panel原样转交contract。 |
| D13 | 有合法透传及legacy字段全等配对；缺失、畸形case只断非空（260—274）。 | 合法case before/after使用相同`score_data`，移除唯一新增输出键再比较，符合§8.1；输入含证据两边相同，旧指纹按完整score_data自然核验在相等输出中。为锁定裁决，可显式断`computed_input_sha256`全等、`score/risk/recommendation`全等。缺/畸形case没有配对before/after，也没有断明确`not_provided`/invalid状态；应对每一输入各自before/after比较，同输入内剔除唯一新增键后全等，不跨case要求hash相等。 |
| D14 | 基本覆盖。精确重复计算全对象相等；metadata增加received_at后输入引用hash、行数、values稳定（277—291）。 | metadata变化样例少且不比`records_hash`/last_bar_at/observation_counts/reason稳定性；但当前断言已覆盖“不用metadata制造values和输入hash”。建议再改cache/source label及received时间，断records内容指纹不变；改有效close时断P1引用状态不被伪称重算、records_hash和值实际变化。 |

### 优先级明确的修正点

1. **D11必须补 provisional 数值不回退的正向断言**；这是§8.1实施前已经冻结、当前未测的关键行为。
2. **D13为缺失/畸形输入增加配对before/after**，并断缺失not_provided、畸形invalid；每一对同一score_data，输出只剔除新增键后全等，不跨不同输入比较fingerprint。现有合法case符合§8.1口径。
3. **D10扩展引用拒绝场景**：wrong schema/frequency/hash/last_bar和显式失效P1输入合同；只检查合法与record_count mismatch不足以覆盖v1.1条件。
4. **D06增加冲突重复；D07强化结构计数。** 当前D07窗口选择符合最新纠错，不再使用旧错误例子；但计数上界断言没验证required/actual分母。
5. **D12直接同纯入口比较证据**，必要时同时把同一个input_contract传给Panel路径与直接纯函数路径。

其他值得组长评估但不改门槛的完善：D01提供冻结手算常量；D02断结构计数和warmup reason；D03单独固定SMA/非年化值；D05稳定错误码；D14更广metadata与records_hash检查。

本次只读审查，无测试执行；上述各项是对源码断言结构的检查，不能据此声称通过/失败。未修改测试、业务代码或任务卡。

## 第四阶段：工人1冻结源码后的最终 D01—D14 对照

工人1交付报告 hash 与通知一致：`P2_IMPLEMENTATION_WORKER1_20261027.md` SHA256 `D566158ADABB8B8689E75F40B11532FA25C2F481EAF93779C388C7D6EB7FE6A6`。本次重新只读核对文件hash：任务卡 `8849FBDF54E84A42CB31ABAE3B8ABC3F371F13E27FD542E534B2FF79F7C9A1AA`；测试 `tests/test_daily_factor_contract.py` `0ADAED35EBCC2F947DE390165A2495CC73E667E32D4CC52117A15B4E2589F8E9`；纯计算 `analysis/factors/daily.py` `11D913673834854058B8CBD23D4C35077EFB644DB7904D42941D91E9EB465C6D`；注册表 `analysis/factors/registry.py` `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43`；panel `analysis/panel/features.py` `12F5B51D0ECCEED4978DA4809EC32129E0880D3EB9681929E98FF26FB9A53E57`；decision `analysis/decision_framework.py` `E07F8BCB657D9D6EA910A400B67777229FA534CC8F7691B10788F57C41720205`。与实施报告表列实现文件hash相符。

### 最终对照结果

- **D01—D04：规格主干有断言。** D01独立 `_oracle` 不调用生产公式（测试50—67、89—97）；D02逐factor边界有availability/null检查（99—112）；D03用非恒定TR和非恒定log收益与独立statistics参考核数值（114—120）；D04在调用前切片比较相同as-of数据（122—131）。建议D02增加§8的`observation_counts`边界字段，D03增加SMA vs Wilder的明确固定值/单位断言。
- **D05—D09：多数有，但D05/D06/D07断言不全。** D05当前5种坏值与reason非空在133—148，少`-Inf close`及负OHLC/原因码固定值；D06 150—165验证完全重复、不同日期倒序、非法日期并保留全分母，但无同日期冲突内容重复；D07 168—184的t=21窗口正确（MA idx2..21不受idx1 close None影响；return20/logvol受影响；return3/ATR仍可用），但计数只强断MA和return20的valid，其余required/actual/valid多为宽泛上下界。D08—D09对量额缺省/零、严格JSON和不修改输入有实质检查（186—203）。
- **D10：主路径有，负例仍少。** 测试205—219对一份匹配合同和record_count错各断hash/status；冻结实现`daily.py` 296—320同时验证schema、frequency、64hex、count、last_bar_at。建议补wrong schema/frequency/hash/尾日及`available=false`/`analysis_allowed=false`等负例，确认结构合规P1引用不被描述成source真实性核验，失败合同仍保留因子数值但不放行model。
- **D11：存在可静态定位的测试/实现断言不匹配。** 实现`daily.py:220—223`把`provisional_input`加入`overall_reasons`；它没有给六个逐factor `reason_codes`加该原因，且对完整有效的25行输入各factor原因应为空。测试`test_daily_factor_contract.py:232—242`却要求 `all(provisional["reason_codes"][key])` 为真，和当前实现接口不符，静态预期会失败。§8要求保留临时证据及`provisional_input`原因；应请主管/组长裁决/统一该原因应在`overall_reason_codes`还是逐因子原因；更明确、与实现分层相符的验收是断`overall_reason_codes`含`provisional_input`，另断六个数值仍与当前t oracle相同、可用掩码不因仅provisional关闭、`eligible_for_model=false`。本审查不改门槛/测试。
- **D12：兼容对照完整，纯入口等价未直接核对。** 测试245—258只用独立`_oracle`精确字典对比Panel的`values`，再以before模块字典对比剔除唯一新增输出字段，且检查DataFrame不变。任务卡还要求Panel evidence与`compute_daily_factors`入口一致；请加直接纯函数结果对照，且使用相同输入contract（当前`inputs`不含contract），否则未验证该传递分支。另 `_oracle`返回直接除法结果，而生产return用`expm1(log(x)-log(y))`（`daily.py`约360起）；当前Panel断言字典精确`==`而非approx，数值数学等价不保证bitwise相同。建议改为对各numeric values使用冻结容差，再独立比较availability/reason/count。
- **D13：合法证据case符合§8.1；缺失/畸形case配对不足。** 260—274对相同合法`score_data`跑before/after，剔除唯一新增输出键，旧输出全等；这符合8.1，保留完整`score_data` fingerprint定义。missing/malformed目前只调用处理版并断新增字段truthy，未断`not_provided`/`invalid`，也没有对同一missing/malformed输入配对before/after。建议分别固定三种输入，各自比较before/after（只剔除唯一新增输出键）并断明确status；不要跨不同输入要求fingerprint相等。完整输出相等覆盖了score/risk/recommendation，但可加直断以使安全门意图清晰。
- **D14：基本重复确定性和metadata隔离有断言。** 277—291比较两次完整结果并以receipt metadata验证input_hash/values/record_count稳定；建议补cache/source label变体、records_hash与changed-close边界。当前够覆盖基本“不从receipt元数据造来源hash”，但未覆盖任务卡所称纯metadata范围全部字段。

### 提交给组长/主管的最小待处理项

1. **D11接口口径冲突先裁决：** `provisional_input`要求在何处断言。实现现将它放`overall_reason_codes`，测试误要求逐factor原因非空；且D11尚未核数值按当前t输出这一核心行为。
2. **D12改为纯入口直接等价+容差比较**，避免以独立oracle精确浮点相等替代适配路径等价。
3. **D13给missing/malformed增加同输入的before/after配对与明确状态断言**，保持§8.1完整指纹口径。
4. **D10补齐P1引用的错误schema、frequency、hash格式、尾日期、不可用状态反例**；D06加冲突重复。
5. **D07断完整observation_counts**：该t=21样本预期 MA `(required=20,actual=20,valid=20)`，return20 `(21,21,20)`，logvol `(21,21,20)`，return3 `(4,4,4)`，return5 `(6,6,6)`，ATR `(15,15,15)`；以上需由组长参考冻结依赖定义再最终固化。

最终静态结论：没有发现D07窗口示例继续残留旧错误；D01独立数值oracle与计算接口边界基本齐全，D12、D13和P1引用负例仍未完全达到逐条验收覆盖。发现D11一处断言与冻结实现现状不匹配。未运行测试，以上不能算测试失败/通过结论；请唯一测试负责人按其流程运行并回报实际证据。未改任何非本Worker报告文件。

## 第五阶段：复核组长更新的最终测试版本（D59181…）

最新只读hash：`tests/test_daily_factor_contract.py` SHA256 `D59181AA7985522F2C52AFF00942F86489271F9671D94EC7CB6A91AF882112D6`；任务卡 SHA256 `33AC2123E412E63057FB8395DE28BF06D733363783E253175E223CCDBF9EE913`。此阶段以D591版本为准，覆盖上一阶段B5DA版本之后的变更。未运行测试。

### 已闭环或改善

- **D06 合法冲突别名补上：** 测试150—175现在含完全重复、冲突重复、乱序、主日期非法、两个合法别名指向不同日期、非空非法次级`timestamp`等输入。它验证结构异常使六项null且记录分母不缩小；相比B5DA覆盖更完整。只含`date`而不含次级别名的各基础样例也继续验证缺失别名不报错。
- **D07 精确计数已闭环：** t=21、idx1 close缺失样例在178—197断言六因子的完整required/actual/valid三元组，符合冻结窗口。
- **D10 P1引用负例已改善：** 219—247覆盖行数不符、浮点行数、schema、frequency、hash格式、last_bar_at和不可用/analysis=false；后者检查状态/原因被保留。浮点record_count已明确回派工人1；当前纯实现行240—242要求真实int并拒bool，不会因`25.0 == 25`误认有效。通过仅接受declared P1引用，不声称重新核验供应商真实性。
- **D11 正向临时值与当前t已补：** 250—264断六因子都可用、值与普通同t计算一致、末日期不回退、model资格关闭。D13缺失和错误schema样例（316—323）现分别使用相同payload配对before/after、断not_provided/invalid和旧输出相等；合法case仍遵§8.1。
- **D12 适配器对照改善：** 280—298同时传P1输入合同；新增证据完整等于直接纯入口`_result(rows,input_contract=contract)`，并与独立oracle比较值、与before panel比较除新增键外全等、检查DataFrame未改。

### 尚有的静态不匹配 / 最小建议

1. **日期别名 §8.2 的非法次级别名仍未被当前实现检测。** 测试D06第166—168行把合法主键`date=2026-01-09`配上非空非法次级`timestamp="not-a-date"`，期望结构无效、所有因子null（循环断言174—175）。`analysis/factors/daily.py:110—113` 的 `_date_aliases_conflict` 仅保留能解析的别名key再检查不同值；非法次级被滤掉，主日期仍有效，因此静态上该行不会产生别名错误，测试预期与实现不一致。冻结要求是“非空非法次级别名属于结构时间无效”；请一线工人1按唯一写者流程处理，测试门槛不降。缺失别名则继续无错，两个合法异值仍冲突。
2. **D11 `provisional_input` 断言位置仍与实现不一致。** 新测试第255—258行要求 `provisional_input` 出现在每项`reason_codes[key]`；当前`daily.py:221—224`仍只将其加入`overall_reasons`，正常有效行的逐因子原因列表不包含它。数值、不回退及model eligibility的测试已补，但此reason断言仍会静态冲突。请主管/组长按冻结契约裁决并由唯一源码写者/测试负责人统一reason粒度；不宜删除provisional状态本身。
3. **D12 独立oracle仍使用精确浮点字典相等。** 第296行`values == _oracle(rows)`是精确比较；oracle用直接除法，生产return路径用`math.expm1(math.log(x)-math.log(y))`。即便公式和数学结果一致，浮点舍入路径不同不保证bitwise相等。D12另已有完整evidence与同接口纯函数对照（第295行），所以最小方案是保留该路径等价精确比较，独立oracle改为按预定容差逐因子比较，不削弱正确性。

### 此版本静态闭环判定

D01—D10、D12—D14的主要验收目标已较上轮显著补齐；D12 oracle浮点应改容差。D11 provisional值路径覆盖了，但reason码范围仍未闭环。D06新补的非法次级日期输入揭示源码解析器差异，需修正后才与§8.2一致。仅可按静态证据报告这些差异；未运行测试，不称测试失败或通过。报告其它历史阶段对测试覆盖不足的说明若与D591新增断言不一致，以本阶段逐条更新为准。

## 第六阶段：按主管裁决复核 provisional 与 D12 oracle

复核对象为组长最新测试文件 SHA256 `82EF03E233291F0DCCC546FC9C2385AF2D1BDF0259CD8B8C25B0ACA043C9D7A0`，因子源码当前 SHA256 `900623CBD2B45385B56C67E5F22CD3D8B162151C4C9FE85D879C571D174DC305`。两处指定断言已按裁决更新：

- **provisional 原因：已符合裁决。** D11（测试250—264）现在检查 `provisional_input` 在`overall_reason_codes`，并验证所有六项可用、数值与同一当前t的普通计算容差相等、last_bar_at相同和`eligible_for_model=false`。不再要求六项逐一重复原因码。当前实现仍在`daily.py:221—224`向整体原因添加此码，双方一致。
- **D12 数值 oracle：已符合裁决。** 适配器输出与同输入合同的纯入口仍做完整精确相等（测试295），独立数学oracle现在逐项按`rel=1e-12, abs=1e-12`近似比较（测试296—299）；这与数值计算分工一致。

前一阶段发现的日期次级别名缺口尚未随本次测试hash对应的源码hash修复：`daily.py:110—113`仍只检查可解析日期别名。D06新测试167—168已提供合法主日期加非空非法次级`timestamp`用例并要求结构无效；静态上该输入仍可能被忽略。按本次“只复核两处”的范围不作进一步全套分析；此处仅保留尚待工人1完成的前置源码修正标记。

以上均为只读静态核对，无测试执行或源码/测试修改。只要非法次级别名源码修正还未提交，不能把该日期别名验收点记为闭环。

## 第七阶段：组长请求的定点复核结果

按最新指示只复核D11 provisional原因位置和D12数值oracle容差，不重复全套审查。最新测试 hash仍为 `82EF03E233291F0DCCC546FC9C2385AF2D1BDF0259CD8B8C25B0ACA043C9D7A0`；源码本次稳定读取到 `analysis/factors/daily.py` SHA256 `83CA695BF3CE2D0A2B26248A384372B5D706B153ABC37F70E246D89570320A0E`。

- **D11：已闭环。** 测试250—264只要求`provisional_input`在`overall_reason_codes`，验证值仍为当前t计算、六因子可用、last_bar不回退，且`eligible_for_model=false`。与裁决和实现`daily.py:221—224`一致。
- **D12：已闭环。** 同一适配输入下，Panel evidence与纯入口结果精确相同（测试295）；随后独立oracle逐项采用`rel=1e-12, abs=1e-12`比较（296—299）。符合裁决。
- **D06此前待修项现已闭环到静态源码。** 当前实现新加`_has_invalid_nonempty_date_alias`，遇到非空且无法解析的日期别名生成`invalid_date_alias`（`daily.py:125—134`及结构检查行318—322）；因此非空非法次级别名不会被有效主别名掩盖。缺失别名继续跳过，两个合法别名不同仍由`_date_aliases_conflict`判冲突。测试对应样本在D06第166—168行。

上述是静态闭环，未运行任何测试；工程通过与否仍由唯一runner提供证据。此前阶段报告hash记录保持历史，不代表旧源码状态仍是当前状态。

## 第八阶段：D10身份/资格、D13旧引用与baseline skip语义快核

测试版本：`tests/test_daily_factor_contract.py` SHA256 `FA6F7F806F72622EFAF46D5B1010758F04AB3642B4405AB3232F46389BA7BF39`。仅静态读D10、D12/D13 before分支和任务卡相关边界。

- **D10 输入身份与分析资格已分开断言。** 测试222—247先构造结构合法的P1来源引用，另在同一引用上设置`data_status=unavailable`和`analysis_allowed=false`；断言引用hash仍为原声明值、`input_ref_status=declared_p1_reference`，同时保留不可用/不准分析原因并确保`eligible_for_model=false`，因子值仍等于数值证据结果。满足“可引用声明身份不代表分析或模型准入”。
- **D13 对比的是指定的旧输入身份字段。** 测试317—334的合法证据同一`score_data` before/after比较；第331行比较剔除新增输出字段后的旧输出，第332行断`current["input_ref"]["input_sha256"] == before[...]`，另断score/risk/recommendation不变。这个字段名与decision响应合同一致；保留8.1的完整`score_data` fingerprint计算逻辑，未要求跨不同输入哈希相等。
- **Baseline skip不应计通过；旧回归是否被漏掉要按runner范围区分。** D12/D13在`P2_BASELINE_MODE=1`时会先断`current == before`，随后对新增P2字段执行`pytest.skip`。pytest最终把该case记为SKIPPED而非PASSED；它不是新增因子的基线通过证据，也不应纳入通过数。该处比较的是baseline当前导入模块与从before路径加载的模块之间全结果相等，不是旧输出golden fixture；所以不能单靠此断言证明独立的既有回归结果。但它没有自动跳过同次runner另行列出的`tests/test_panel_features.py`和`tests/test_decision_score_completion_contract.py`：只要runner确实选择并报告这两文件，其旧行为回归仍会执行。若runner只跑本文件，则这些既有回归没有被它验证。不得因baseline skip降低处理版门槛：无baseline mode时D12/D13的新字段、适配结果、旧字段全等、input_ref路径断言仍执行；skip仅用于不具备新P2字段的before版本，且状态须明确单列。

本次仅作上述定点核查，没有运行测试。工作记录hash以本报告最新文件hash为准。
