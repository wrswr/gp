# P1 输入与响应合同：实施任务卡

日期：2026-10-27，Asia/Shanghai。状态：ACTIVE；本轮唯一功能包。  
上位方案：`docs/research/LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md`。  
唯一工作根目录：`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`。本卡相对路径均在此目录内。

## 1. 顺序和范围

用户要求一个功能实现并验收后再做下一个。当前只做P1，P2—P9全部WAITING，不安装Qlib/MAPIE等，不改因子、评分、预测、原授权配置或来源优先级，不启动真实行情、模型、监控或部署。所有已有改动原样保留，不回滚其他任务。

P1目标：在真实 `StockKlineService.get_payload` 返回路径增加版本化 `input_contract`，统一描述时间、来源、字段质量和是否满足后续当前研判输入条件。必须接入真实调用链，不能只增加未被调用的工具函数。

本轮采用一个源码写者；其他人只读审查或维护独占验收文件。各方围绕同一P1工作，不提前开发其他包。

## 2. 已核实的当前行为

- `webui/services/kline_service.py:1351` 的 `get_payload` 返回 `(payload,error)`；现有多个分支包含 `available/records/source/purpose/received_at/data_stale/range_coverage`，格式不完全一致。
- `webui/robyn_app.py:612` 的stock-kline路由直接转交payload；P1应使新增合同随现有payload自然进入真实响应，避免修改路由协议。
- 现有服务存在真实时钟、缓存来源、日线展示报价叠加；当前研判的严格时间线与区间能力门另有历史合同。P1先忠实描述这些状态，不借本次元数据改造拆除既有门。
- 日线历史展示与当前研判用途不同。历史显示available并不能证明当前线上取数成功或数据完整；交易日历unknown也不能自动推断股票退市或休市。
- 标准日线来源适配已存在于 `data_store/ohlcv_fetch.py`，P1不得重复建供应商适配/转换规则。

若审查发现旧门与用户最新需求矛盾，列明确证据和一个最小修正建议，由主管在P1内裁决后处理；不能自行修改别的业务或直接宣布P1全部通过。

## 3. 实现接口与字段

新增建议 `analysis/quant_contracts.py`，纯函数不联网、不访问数据库、不改原payload。建议入口：

```text
build_kline_input_contract(payload, *, request_at) -> dict
```

`request_at`由服务入口注入真实带时区时刻，函数不自行取当前时间。`get_payload`在入口捕获一次，所有非空payload出口都附合同；可采用薄包装原方法方式减少改动。`(None,error)`的既有无效参数协议保留。

最低字段：

| 字段 | 合同 |
|---|---|
| schema_version | 固定 `lumo-quant-input-v1` |
| code / frequency / purpose | 来源于已解析请求，频率规范化；不补猜证券状态 |
| request_at | 本次入口实际时间、带时区 |
| received_at | 只采用可核验原字段；缺失/无时区保留null及原因，不用request_at伪造 |
| last_bar_at | 有效记录的最后时间键；日线保留日期粒度，不伪造15:00接收 |
| data_as_of | 原payload已有明确截止才采用；否则null，保留last_bar_at与原因 |
| source / cache_status / price_adjustment | 保留现有来源信息；无证据的复权为unknown，不能因来源名直接补成qfq |
| input_hash | 规范化code、频率、来源/复权和有序实际行情内容的SHA256；不含request_at、错误消息等易变展示字段 |
| record_count / valid_record_count | 原记录数与满足必要OHLC/时间约束的数量；拒绝或缺失有明细 |
| data_status | unavailable / invalid / available_with_gaps / available，按输入事实判定 |
| analysis_allowed | 用途及现有可用/新鲜度/必要质量条件满足才true；不能把metadata未知自动升级为完整 |
| completeness | 沿用可信完整性证据；无证据为unknown |
| missing_fields / reason_codes | 去重稳定排序的机器可读项；可选字段缺失与必要字段失败分开 |

固定同一输入、不同request_at，除请求时间外，稳定合同/哈希不变；变更有效价格、来源或复权必须改变hash。浮点NaN/Inf不进入可分析输入，禁止依赖json默认输出NaN。布尔值不能冒充数值价格。

必要质量：合法的日期/时间键、有限正OHLC、H>=max(O,C)、L<=min(O,C)、H>=L；重复冲突/乱序不能静默伪装成完整输入。可选volume/amount缺失或无效记录缺失原因，不制造有效零，不为一个可选字段失败封掉正常事实显示。

### 3.1 首次实现前补充的分母定义

`record_count`明确指本次服务payload中records条数，`valid_record_count`指这同一列表满足必要字段条件的条数；不能宣称知道供应商原始总行数。必要失败计数按行去重，一行多种原因只从有效数扣除一次，同时保留分原因计数；重复/顺序问题另外按列表级报告，不通过多次扣减产生负数。供应商适配阶段已经丢弃的行只有原实现提供计数才报告，否则为unknown。

对空列表 `record_count=valid_record_count=0`；缺少records字段/类型不正确必须给原因，不制造成功分母。同一条坏行的所有原因可以列出，但其失败行数仍为1。可选量额缺失不扣必要OHLC有效行数。原错误日志不存在或无法核对时报告未验证，不新增虚构的源错误统计。

### 3.2 工人4初审后的实施前裁决（同一冻结版本，源码尚未开写）

1. 日线键按合法日期规范为YYYY-MM-DD；合法ISO时间表达只在明确表示同一上海日期时归为同一日线键。分钟键保留时间粒度；无时区不得假装已知UTC到达时间。以项目Asia/Shanghai请求日判断未来日期；带时区分钟值按真实时刻比较，无时区分钟值只能作本地时间质量检查并标明时间约定未核实。
2. 数值采用有限十进制值的等值规范表示，10、10.0、字符串10.00可归一；不额外四舍五入改变价格，布尔无效、负零规范为0。输入哈希采用固定字段和键顺序、UTF-8、严格JSON，不依赖字典插入顺序。保留返回记录的序列次序，乱序不经静默排序伪装；重复记录也参与原内容身份。
3. 来源的身份与缓存装饰分开：base provider相同、仅stale-cache标记变化时不改变行情内容hash，缓存状态与分析资格仍独立变化；真实provider或复权身份改变必须改hash。字段别名优先级须在实现报告写明，不能互相冲突时任取一个。
4. 重复/乱序属于列表质量问题：逐行OHLC有效数照实计数，并增加duplicate_count、conflicting_duplicate_count等必要诊断；任意重复、冲突或乱序时当前analysis_allowed=false，不通过内部整理放行。有效行至少1但存在必要坏行时为available_with_gaps且不允许当前分析；全部必要行无效为invalid。
5. 未来日/未来分钟标记必要质量问题、analysis_allowed=false。同日日线不凭时钟或周几推断已经收盘；只有原payload有形成中/报价已叠加证据才标provisional，缺完成证据保留unknown。P1不创造完整日线或证券时间线。
6. completeness未知不代表行情事实不可显示；display_history在本合同中不获得当前研判analysis_allowed。current_review必须原available为true、原新鲜/覆盖等既有门满足、必要记录质量全通过，不能因新增合同绕门。P1不新增“复权unknown一律不可展示”的全局规则；模型适用性另由后续任务合同判定。
7. 合同在get_payload最终返回数据组装后生成，包括原有报价叠加后的实际记录；quote.updated_at不替代bar.received_at。无效参数(None,error)保持不变，所有其他可达非空payload出口都带合同。严格JSON要求针对新增合同及哈希序列，不借P1重写旧显示记录。
8. 以上是初次实现前对C03/C06/C12/C14/C15/C17/C18的具体化，不是降低门槛。各审查者提出的新矛盾由主管继续单项裁决，所有人以本卡最新冻结内容共同实现与验收。

### 3.3 数据语义初审闭环（C05/C07的必要具体化）

- 工人2已证实旧本地文件回退的received_at由服务当前时刻填入。新增合同对 `source=local:*` 或 `cache_status=local_fallback` 必须置received_at=null并给 `received_at_unavailable_for_local_file` 等稳定原因，不因旧字段格式合法而复制成可信接收时间。旧payload字段保留以维护兼容。
- 当前source_policy布尔结果不保留完整拒绝原因。新增合同只能报告可观察的策略阻断与“具体原因未提供”，不能推断为用户未授权、供应商401或官方拒绝；不为查原因再次调用真实供应商/权限门。现有旧文案的进一步页面映射列入P4，P1合同先保证自身语义准确。
- 工人2对hash“不能包含quote overlay”的建议仅适用于quote元数据本身：不纳入易变quote时间或展示字段，但按§3.2仍需纳入实际返回records中已叠加后的OHLC，保证内容改变后身份必变。此项以主管裁决为准。

`analysis_allowed`只说明此输入是否可进入对应流程，不等于模型适用、标签成熟、预测有效或推荐通过。`display_history`不据此获得当前线上研判资格；真实current_review若已有阻断，合同如实返回阻断及原因。P1不伪报任何抓取错误的401/403，只有原始明确状态可传递，否则用unknown。

## 4. 唯一文件所有权

| 人员 | 可写文件 | 当前任务 |
|---|---|---|
| 主管 | 本卡、`INTEGRATION_PROGRESS_20261027.md`、最终验收结论 | 冻结范围、审查diff、裁决缺口；不同时写工人源码 |
| 一线工人1 | `analysis/quant_contracts.py`、`webui/services/kline_service.py`；自己的P1报告 | P1唯一业务源码写者，收到组长基线冻结通知后修改 |
| 一线工人2 | `docs/implementation/P1_REVIEW_WORKER2_20261027.md` | 只读审查时间/来源/缺失语义，给出行号与最小建议 |
| 一线工人3 | `docs/implementation/P1_REVIEW_WORKER3_20261027.md` | 只读审查get_payload调用者、历史/当前/盘中兼容，不恢复旧W3任务 |
| 一线工人4 | `docs/implementation/P1_CASE_REVIEW_WORKER4_20261027.md` | 只读完善下列用例输入与预期，不编写/运行测试，不恢复旧schema任务 |
| 组领导 | `tests/test_quant_input_contract.py`、`lab_tmp/p1_integration_20261027/`、`docs/implementation/P1_ACCEPTANCE_LEADER_20261027.md` | 先冻结基线，再独占测试编写与串行runner；不得改业务源码 |

各人先回复“已收到并开始工作”，写清自己的范围、是否有历史未保存变更。完成后在本会话回复并落独占报告，主管主动读取；不要求各人互相跨线程发消息。工人1完成后冻结源码哈希，组长再运行处理版；失败回给同一写者修正。

## 5. 冻结验收矩阵

| 用例 | 验收点 |
|---|---|
| C01 | 规范日线输入产生版本化合同，原payload不被修改 |
| C02 | 请求时刻变化不改变input_hash，原输入变化改变hash |
| C03 | 日期/数值等价规范表示能稳定对账，规范化规则写明 |
| C04 | 来源/复权变化被hash区分，unknown不补猜 |
| C05 | received_at缺失/无时区不被request_at替换 |
| C06 | 日线日期不伪造成实际收盘接收时间；未来日期输入有明确状态 |
| C07 | 全源失败available=false/records=[]，analysis_allowed=false且不含旧结论 |
| C08 | 历史缓存可展示但不变成当前线上分析资格 |
| C09 | 当前输入已有stale/权限/时间线阻断被原样表述、不绕门 |
| C10 | NaN/Inf/非正价/布尔价不进入有效输入 |
| C11 | OHLC关系错误、非法时间键被明确报告 |
| C12 | 重复冲突与乱序不能伪报完整；不可静默清洗掉总分母 |
| C13 | 可选量额缺失与全零情况不制造VWAP/新因子，不无故封掉必要行情 |
| C14 | completeness无证据为unknown，与data_status/analysis_allowed分别表达 |
| C15 | 正常、缓存和失败的get_payload真实返回分支均带input_contract |
| C16 | 旧调用者读取available/records等字段仍兼容；None,error参数协议不变 |
| C17 | 显示报价叠加/盘中既有合同未因P1修改被绕过或偷偷改算法 |
| C18 | 记录数、有效数、原因项与错误日志对账，JSON严格可序列化 |

组长可按分支细分参数化测试，矩阵18项是验收点而非预报测试收集数。任何新增业务规则先报主管裁决，不能改断言迎合代码。

## 6. 测试与基线冻结

基线在业务源码改动前冻结：记录 `kline_service.py` 及受保护的ohlcv_fetch、core、robyn、decision_framework、intraday模型的SHA256；保存kline_service的before副本。检查当前无其他测试runner，再通知主管baseline_ready。

组长可先写独占合同测试，运行旧实现形成红灯基线；新模块不存在的失败明确计为待实现，不制造全通过旧基线。若框架收集失败，报告“收集失败”，不能当18项功能全部失败。基线、处理版使用相同测试文件哈希、同输入与命令；验收点修订先记录版本，不与原分母混比。

范围：新合同测试 + `tests/test_kline_service.py` 相关回归。由组长先核对其隔离fixture与旧失败，冻结确切命令；不把历史233项及其28个失败混入本次成绩。发现当前修改引起的相关失败必须修复；既有失败需基线证据，不凭猜测归因。

仅组长运行一个串行pytest invocation，使用实际Python解释器，避免误把venv启动器计成第二个测试。所有KRONOS路径指向本工作副本下的 `lab_tmp/p1_integration_20261027/`，数据库只在该临时目录，TUSHARE_TOKEN空。完整guard在收集前禁网络与受保护路径写入，并产出实际统计；不能因日志未出现错误就声称网络调用0或生产访问0。

现有 `tests/conftest.py` 会清理部分KRONOS变量，runner需验证清理后仍限定写入目标；pytest basetemp固定在本lab_tmp下。可复用现有guard但必须检查其输出与边界；guard缺失/失效先修runner，不用无保护测试顶替。保存命令、环境路径摘要（无密钥）、开始/结束/耗时、收集数/通过失败/退出码与文件哈希。

本轮不联网、不调用真实供应商、不跑回测/benchmark、不启动服务、不执行生产迁移。

## 7. 报告和通过门

每份报告写：实际完成/未完成、改动文件与diff/哈希、证据行号、用例和分母、测试命令与耗时（未运行则明确未运行）、失败/阻塞、下一项最小修正建议。测试通过率只指工程用例；成熟预测标签N=0，本轮无预测成功率结论。

P1通过需同时满足：唯一写者交付→工人2/3/4审查意见闭环→组长同冻结用例与回归验收→主管核对真实文件、日志与范围。若发现仍会绕门或伪造时间等问题，继续P1最小修复，不提前P2。

只有主管将台账P1改为ACCEPTED后，才向各方下发P2任务卡。任务已发送、ACK或active均不代表实现完成。
