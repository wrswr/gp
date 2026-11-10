# P2 共用日线因子任务卡

日期2026-10-27。上位方案 LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md §5及P2。P1已由主管实证验收。此卡仅P2，P3—P9禁止提前实施。只有本包实现、审查、测试和主管验收闭环，才进入P3。

## 1. 唯一目标与边界

建立六个P0确定性日线因子的唯一公式/版本/缺失掩码，供panel与后续研究/模型使用。decision_framework只接收并呈现共用证据，不改70/20/10、风险分、现役模型、推荐门和历史回测规则。旧指标保持原值，新增字段不参与旧打分。新证据尚非预测概率或因果解释。

只在隔离working根内写入。不联网、不安装框架、不运行真实模型/服务、无生产写入/迁移。Qlib/MAPIE/Skill属于后包。

## 2. 所有权（同一文件一个写者）

- 工人1唯一业务写者：analysis/factors/__init__.py、registry.py、daily.py；analysis/panel/features.py；analysis/decision_framework.py；自己的P2_IMPLEMENTATION_WORKER1_20261027.md。新增目录若已存在先报告，不覆盖。
- 工人2只读公式、时间、缺失语义，独占自己的P2_REVIEW_WORKER2_20261027.md。
- 工人3只读调用兼容/默认接入，独占自己的P2_REVIEW_WORKER3_20261027.md。
- 工人4只读测试规格审计，独占自己的P2_CASE_REVIEW_WORKER4_20261027.md。
- 组长独占tests/test_daily_factor_contract.py、lab_tmp/p2_integration_20261027及自己的P2_ACCEPTANCE_LEADER_20261027.md；唯一串行测试runner。冻结前保存两项旧业务文件before/hash及受保护P1源码hash，发baseline_ready才准工人1写。
- 主管独占本卡和总台账。需要改范围/公式先提具体差距，不能自行扩展。

## 3. 冻结公式（返回小数比例，无百分数乘100）

版本daily-p0-v1。t为当前最后一根有效已选定日线，不取最后一个非空值替代。全部窗口含t；不能看t之后。输入为升序观测日线，不根据自然日填造交易日。

| key | 公式 | 最低记录 |
|---|---|---|
| return_3d | C[t]/C[t-3]-1 | 4 |
| return_5d | C[t]/C[t-5]-1 | 6 |
| return_20d | C[t]/C[t-20]-1 | 21 |
| ma20_deviation | C[t]/mean(C[t-19:t])-1 | 20 |
| atr14_ratio | mean(TR[t-13:t])/C[t]，TR[i]=max(H[i]-L[i],abs(H[i]-C[i-1]),abs(L[i]-C[i-1])) | 15 |
| log_volatility20 | sample_std(log(C[i]/C[i-1]),i=t-19..t)，ddof=1；不年化 | 21 |

注册表逐项含key/version/formula/window/min_records/unit/required_fields/ddof或smoothing/缺失策略。ATR是简单平均，不是Wilder EWM。零波动可为合法0。volume/amount不进入六项公式，缺失/全零不能伪造VWAP也不能封杀这些价格因子。

## 4. 接口与质量

纯入口 compute_daily_factors(records, *, input_contract=None) 返回严格可JSON化dict；无网络/数据库/时钟读/输入修改。records为list[dict]，日期别名date/timestamp/timestamps/datetime及标准OHLC。DataFrame只在panel适配处转换，不把pandas作为纯计算模块必需依赖；DatetimeIndex仅其本身为真实时间索引且无日期列时允许转日期，不把RangeIndex造为日期。

返回schema_version、factor_version、input_hash（仅有可信P1 input_contract.input_hash时引用，否则null）、input_ref_status、record_count、last_bar_at、values（六项均有key）、availability（逐项bool）、reason_codes（逐项稳定原因list）、overall_status、eligible_for_model（本包不授予，false）。可补独立records_hash作当前计算输入指纹，但不能冒称供应商原始hash。不得给未知复权或时间线赋默认可信值。

数值接受有限可解析数字，拒绝bool/NaN/Inf；必要价格必须正。日期必须可解释且升序，重复/乱序不能静默排序/去重；结构时间错误整组不可用并说明，不能挪动窗口。缺记录时对应值null并给required/actual。价格异常只阻断受影响依赖窗口因子：return_k要求该k+1窗口close均有效；MA/vol要求其完整窗口close；ATR只要求其TR窗口H/L及前收盘并满足H>=L及C落在当根H/L内；无关早期坏行不污染窗口内合法因子。禁止丢坏行后拼出足够历史。

若明确input_contract.frequency不是1d，整组不可用；未给合同可作reconstructed_numeric_evidence计算，input_ref_status=unverified，eligible_for_model=false。若合同声明失败/结构不可信，不得借纯因子赋予当前分析资格。provisional必须保留/标记，不把当日未收盘条当已完成；输入真实data_as_of/received_at仅引用不倒造。因子数值可用于说明，生产模型适用资格仍由后包合同决定。

## 5. 两个消费者

panel.extract_features(inputs,sections)：只新增daily_factor_evidence，复用inputs.ohlcv实际日线；明确输入非日线则返回不可用。inputs.input_contract（若存在）原样给纯函数。不得改变任何已有字段值或旧评分。适配过程复制，不修改输入DataFrame。

decision_framework.build_decision_assessment(score_data,market_pulse)：只消费score_data.daily_factor_evidence（若缺则给明确not_provided），校验schema/version/六项结构再作为daily_factor_evidence输出；不可自己重算另一份因子、不可用新因子改变score/risk/recommendation。旧所有字段必须与before一致。实际core把证据传入研判的统一编排属P4，P2报告不得将未接编排声称客户已看到。

## 6. 冻结验收点

D01六项手工可算固定样本与独立math参考；D02最少条数前后边界；D03明确ddof=1/不年化/ATR简单均值；D04数据尾部截断后结果不受未来追加数据影响（只对相同as_of切片）；D05bool/NaN/Inf/非正价原因；D06重复/乱序/非法日期不静默洗掉；D07各窗口缺失掩码及无关早期坏行；D08量额缺失/0不影响六项；D09严格JSON与输入不修改；D10版本/注册表/单位/输入引用可追溯，缺合同unknown；D11分钟频率拒绝/未收盘标记；D12panel新增证据值与纯入口相同且所有旧字段不变；D13decision透传正确/畸形或缺失可解释且所有旧结果不变；D14重复计算确定性且metadata变化不伪造数据身份。

独立数值oracle不得调用被测公式函数，不能只断言字段存在。旧panel/decision字典比较须只剔除新增字段，不能忽略其他差异。现有tests/test_panel_features.py及tests/test_decision_score_completion_contract.py作相关回归，先审查隔离性，冻结命令，不漫无范围跑全套。

## 7. 验收执行与报告

复用P1已成功的Python311、pytest依赖、Windows元数据shim及guard思路；P2副本guard必须限制P2lab，不能因旧guard写死P1路径而直接放开。保存环境/hash/单runner检查。先冻结test与真实before overlay（新factors模块基线不存在），同一命令/样本/分母成对跑before和处理。新模块缺失的setup errors要如实分类，不算旧有功能回归。测试失败给最小修正，不改通过门槛。

报告必须列实际文件diff/hash、基线/处理节点数与分母、精确命令/耗时/exit/guard计数、合格/未达标/阻塞、工程与预测改善区分。成熟预测N=0，本包不报告未来成功率提升。无需为了本包通过新增真实授权或等待行情。

实施流程：组长before_ready→工人1实现并冻结→工人2/3/4只读审查闭环→组长固定用例和相关回归→主管实证验收。五人收到本包均回复“已收到并开始工作”。

## 8. 实现前语义澄清 v1.1（首轮测试冻结前）

- 时间键：支持真实date/datetime及ISO日期/时间字符串（pandas Timestamp在panel适配处转Python/ISO）。日线按Asia/Shanghai日期键，aware时间先转上海再取date；naive日线时间仅作为其字面日历日期，不推造接收时区。混合重复同日键属重复，非法日期拒绝；不猜Unix数字或RangeIndex时间。未来截止由调用者切片，本包不声称自动过滤未来数据。
- provisional=true：仍可输出数值作为未完成日线上的临时证据，完整保留标记及provisional_input原因；不得改以昨日为t，不称completed，eligible_for_model始终false。缺provisional为null/unknown，不推定已收盘。
- 各因子新增observation_counts[key]={required:最低记录数,actual:当前尾窗口实际存在记录数,valid:该依赖窗口满足必要字段的记录数}，实际数不靠删除坏行补足。全组结构错误仍保留记录总分母。reason稳定代码，计数用结构字段避免解析文案。
- 输入引用：只接受schema_version=lumo-quant-input-v1、frequency=1d、64位hex input_hash及record_count/last_bar_at与本次记录一致的P1声明引用；input_ref_status=declared_p1_reference，不声称已独立复核原始来源hash。若无/错/不一致则input_hash=null，input_ref_status=unverified并明确原因。只有格式合规不是来源真实性证明；本包不赋予模型资格。input_contract明确unavailable/analysis_allowed=false须保留原因/状态，值仍为数值证据，不放行分析。
- 工人4规格D07示例修正：t=21的MA20用idx2..21，所以idx1 close坏不会阻断MA20；此时return20/logvol需21条idx1..21而不可用。测试按冻结公式实际窗口，不能照搬错误示例。

### 8.1 旧decision指纹比较口径

保留旧computed_input_sha256对完整score_data的既有定义，不排除新字段、更不修改旧input_hash_scope。D13的before/after是对同一个score_data（包括同一份附带证据）运行两个版本，剔除唯一新增输出键后全等；不是把无证据请求与新增证据请求两个不同输入强求指纹相等。新增旁路证据不能改变score/risk/recommendation；不同score_payload的指纹按旧定义自然可以变化，仍不是原始行情hash。此澄清在首轮测试冻结前发布。

### 8.2 首次执行前审查澄清

P1声明record_count要求非bool整数，不接受浮点25.0借Python相等语义当有效整数。日期别名：缺失别名不报错；同时提供的非空非法次级别名属于结构时间无效，即使主日期合法也不得静默忽略；两个合法别名日期不同属于冲突。该项执行前冻结，不更改六项公式或旧评分。
