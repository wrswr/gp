# P2 共用日线因子兼容审查（Worker 3）

日期：2026-10-27（Asia/Shanghai）  
范围：只读核对 P2 任务卡指定的 panel / decision_framework 适配入口、旧字段与评分边界、新证据链和真实调用边界。未修改业务代码；未运行测试、服务、模型或外部请求。P3—P9 未启动。

## 结论

任务卡指定的两个入口都是真实存在的：`analysis/panel/features.py:91 extract_features(inputs, sections)` 和 `analysis/decision_framework.py:129 build_decision_assessment(score_data, market_pulse)`。前者被 `analysis/panel/__init__.py:36 build_panel` 调用；后者由 `webui/core.py:5151,5155,5303,5307` 对批量分析通过/失败结果调用。

当前 panel 和 decision 是两条不同调用链。panel 在 StockAnalysisSuite 内部拿 OHLCV DataFrame 计算 personas/indicators；core 的 decision assessment 直接拿 scorer 的 score_data。当前未看到 core 把 panel features 或 `daily_factor_evidence` 送入 decision。因此 P2 可以完成纯函数、panel 本地适配和 decision 的可选透传，但不可宣称 core/快速研判已经接通；这属于任务卡明确留给 P4 的边界。

实现稿尚未出现：本次检查时 `analysis/factors/` 目录及 `__init__.py`、`registry.py`、`daily.py` 均不存在，不能进行处理版兼容复核。

## 真实入口和数据形状

- `analysis/panel/features.py:91-117`：`extract_features` 接受 `inputs/sections` 字典，旧技术特征从 `inputs['ohlcv']` 调 `_technical_features`；函数同时生成其它基础面、资金面、model resonance 等旧字段。`features.py:26-36` 的 `_last` 会 dropna 后取最后值，只能继续服务旧特征；新六项因子应按 P2 合同单独读取原始顺序记录，不能复用该“末个非空值”语义。
- `analysis/stock_analysis_suite.py:1068-1075`：实际 `_collect_inputs` 将 `_load_ohlcv` 的 DataFrame 放入 `out['ohlcv']`，并单独放 `df.attrs['market_data']`。`_load_ohlcv:1534-1607` 走日线 current_review OHLCV 入口，要求时间字段并在此处按 timestamps 排序。当前这层没有显式设置 `out['input_contract']`；P2 panel adapter 实际缺少 P1 input contract 时应按任务卡输出 `input_ref_status='unverified'`、`eligible_for_model=false`。`stock_analysis_suite.py:748-759` 的 `_collect_panel` 调用 `analysis.panel.build_panel(inputs, sections)`。
- `analysis/panel/__init__.py:32-50`：`build_panel` 调 `extract_features`，再把同一 `features` 交给 `evaluate_all`、风格分类和 indicators；返回值只有 data_status、时间/note、style、consensus、great_divide、schools、analysts、indicators，没有原始 `features` 或新 `daily_factor_evidence` 字段。因此仅在 `extract_features` 加 key 可供 panel 内部消费，但不会自动出现在当前 `build_panel` 响应。任务卡所有权不含 `analysis/panel/__init__.py`，本报告不建议越权改文件；若预期 P2 面向用户呈现证据，应由主管澄清后另定允许文件/阶段。
- `analysis/panel/engine.py:33-68,71-91,100-137,140-141` 和 `analysis/panel/indicators.py:41-180`：现有 persona、共识、分歧、schools、16项 indicators 使用显式旧字段。只把 `daily_factor_evidence` 作为新顶层 features key 附加，旧规则未直接读取该键；应保持这一点，不把它写入旧技术字段、indicator 或 signals。
- `analysis/decision_framework.py:129-147`：真实 decision 函数先对 `score_data` 全体字段做 snapshot/fingerprint，再从 `scores/details` 构建 info/technical groups。`decision_framework.py:31-50,86-108,203-218,219-266` 明确固定 weights 和 score/risk 计算；P2 新证据只能作为另行输出字段，不应改 scores/details、组权重、`final`、风险信号或推荐门。函数当前返回 `input_ref/evidence/score/components/coverage_pct/risk/...`（268-315）。
- core 调用位置：基础批次 `webui/core.py:5148-5155` 对 passed 和 failure.full_result 调 decision；扩展批次 `5300-5307` 同样处理。未见任何代码先调用 `extract_features` 或从 StockAnalysisSuite panel 取 `daily_factor_evidence` 再传入 `score_data`。

## 旧字段/评分不变性风险

1. **decision 的旧 input hash 定义已由主管裁决澄清。** `decision_framework.py:132-141` 将 `_snapshot_value(score_data)` 的完整结果 JSON 化后计算 `computed_input_sha256`。按任务卡 §8.1，保留这个完整 `score_data` fingerprint 和旧 `input_hash_scope` 定义；不得排除 `daily_factor_evidence` 或改旧 hash scope。D13 before/after 应向两个版本传入同一份 `score_data`（包括完全相同的一份 evidence），只剔除唯一新增输出键后全等。无证据输入与含证据输入是不同 payload，其旧 `input_ref.input_sha256` 自然可以不同；该值仍是旧定义的 score payload fingerprint，不是 raw OHLCV hash。P2 不得让新 evidence 改变 score/risk/recommendation。此项已澄清，不再要求修改旧 fingerprint 口径。
2. **不能把 DataFrame.attrs 的 market_data 自动叫 input_contract。** 实际 `_collect_inputs` 只复制 `market_data`（`stock_analysis_suite.py:1072-1074`），没有通过 P1 contract；除非真实结构明示并验证，否则不得从 attrs 里猜 `input_hash`、复权可信度或时间线已核验。
3. **panel evidence 可计算与可见是两件事。** 当前 `build_panel` 不返还 feature dict；若 P2 本卡只要求新增 `extract_features` 内的 key，工程契约可以在函数边界通过，但 UI/业务消费者仍看不到这一字段。未接 P4，不应声称当前 decision/core 客户响应已包含该证据。

## 建议的最小接法

- 在任务卡允许的 `analysis/factors` 目录实现纯计算和注册表；panel 的 `extract_features` 从现有 `inputs['ohlcv']` 复制出有序记录供纯函数计算，传入 `inputs.get('input_contract')`（缺失则明确 unverified），只添加 `f['daily_factor_evidence']`，不要重写旧特征。
- 在 `build_decision_assessment` 只读 `score_data['daily_factor_evidence']`：缺失给显式 `not_provided`；校验 schema/factor version 与六项结构后原样附带结构化 evidence，并保留缺失/非法状态。不得重算或改变既有评分/风险/推荐输出。注意先解决旧 `input_ref.input_sha256` scope 冲突。
- P2 验收应分别验证 `extract_features` 新字段与六项纯函数结果相同、旧 panel 结果不变；decision 对含/不含/畸形 evidence 的新字段行为明确，且旧评分与旧字段逐字段相等。当前 panel response 暴露和 core→decision 数据注入留在明确授权范围内的后续阶段。

## 检查指纹与完成状态

- `analysis/panel/features.py` SHA256：`FCFEAA9ACF53AC5FC4F10B88787CEADDE9AFDEAE1F3FF8EFAEA8DFEE1D3B8A96`
- `analysis/panel/__init__.py` SHA256：`CE97E1D4C1B09567EFC1CEC5F8EF672B2F5BE2183A87FC1DD4490DF669EE60C0`
- `analysis/panel/engine.py` SHA256：`7B09CD12F74105951D6608FFB86C807B5C0A623220AE3D1AEA001B9F8253A038`
- `analysis/decision_framework.py` SHA256：`3194D9A53C37D8A629727DEDE866EB68BA20182778145128664C4F243A38AD02`
- `analysis/stock_analysis_suite.py` SHA256：`E3431A981CD372DFB6AD4471F228DCAAD8DB912884179A9397EA8B5EA0D5CE53`
- `webui/core.py` SHA256：`EF3AEEBAECA4E0EBC6D736D776416A9CF40DBC4A9561E3A8FD1B292AA6A82805`
- 本报告为本轮唯一写入文件。未运行测试/runner，故没有测试分母、命令或耗时；本结论只基于源码静态调用链。未更改旧任务状态，也未开始 P3—P9。

## 按任务卡 §8 v1.1 的后续复核点

实现稿冻结后，Worker 3 将同时核对以下合同是否沿真实 panel/decision 边界保留；这不是对尚未落盘的代码或测试结果作预判：

- 时间键接受 Python date/datetime、ISO日期/时间；pandas Timestamp 由 panel adapter 转换；日线 aware 时间先转上海日期、naive 时间只按字面日期解释；拒绝猜 Unix/RangeIndex；未来截止由调用者切片而不是因子纯函数暗中过滤。
- `provisional=true` 时允许数值作为临时证据，但保留 provisional 标志/原因，不改用昨日值作 t，不标记 completed，`eligible_for_model=false`；provisional 缺失保持 unknown。
- 每因子 `observation_counts` 同时报 required/actual/valid，不能通过删除坏记录补足分母；结构错误仍报告总 record_count；程序化原因码不依赖解析文案。
- P1 引用只有在 schema=`lumo-quant-input-v1`、frequency=`1d`、64位十六进制 input_hash 且 record_count/last_bar_at 与实际记录一致时才标记 `declared_p1_reference`。此状态不宣称独立验证供应商原始 hash；缺失、格式错或不一致则 hash=null、unverified、原因明确；P1 明示 unavailable 或 analysis_allowed=false 时保留阻断证据，但不阻止纯数值证据输出，也不提升模型资格。
- D07 使用卡中修订窗口：t=21 的 MA20 依赖 idx2..21，idx1 close 的坏值不应挡住 MA20；return20/log_volatility20 需要 idx1..21，因 idx1 坏值不可用。

主管已在首轮测试冻结前将上述语义及 §8.1 写入任务卡。当前工人1仍在实现，源码 freeze/hash 通知尚未收到；此更新只记录审查口径，不代表实现验收。

## 第二阶段：当前源码稿静态复核（网络恢复后，2026-10-27）

本次依据任务卡 SHA256 `8849FBDF54E84A42CB31ABAE3B8ABC3F371F13E27FD542E534B2FF79F7C9A1AA` 检查源码；只读读取文件，未运行测试。hash 是本次检查观察值，不替代主管之后的最终 freeze 通知。

### 调用兼容复核

- **panel 适配入口真实且已接入：** `analysis/panel/features.py:132-159` 在保留旧 `_technical_features(inputs.get('ohlcv'))` 后，新增独立 `daily_factor_evidence`；适配器 `:17-51` 深复制 DataFrame，识别 date aliases 或真实 `DatetimeIndex`，不修改输入，调用纯函数 `compute_daily_factors`。显式频率会规范常见日线名，非日线合同由纯函数拒绝。无 P1 contract 时仍计算 numeric evidence，但留为 unverified/不可做模型输入，符合卡中 reconstructed evidence 约定。
- **decision 透传存在并旁路：** `analysis/decision_framework.py:130-154` 对缺失/非对象/错误 schema/version/缺 maps/模型资格不为 false 给出明确状态；完整证据作为快照副本输出。`decision_framework.py:160-169` 保持对完整原 `score_data` 的旧 computed fingerprint 定义；按 §8.1，不需要在含 evidence 与不含 evidence的两个不同输入之间要求 hash 相等。`score/risk` 路径继续只读 scores/details/pulse/short_heat 等旧输入；新 evidence 仅在 `:344` 附加为一个新输出键，不读取它做决策。
- **旧评分/key 不受 panel 新 key 影响：** `analysis/panel/features.py:159` 仅增加新 feature key。`analysis/panel/engine.py:33-68` persona evaluates 使用已注册 rule；`analysis/panel/rules.py:381-400` coverage 按 persona key_metrics 查旧键；`analysis/panel/style.py` 也未见枚举全部 features 的通用消费。当前静态证据支持它不会自然混入既有 persona score/coverage/style。既有 indicators 未添加新指标项。
- **旧 evidence/output 完整性：** decision return dict 在原有结构建好后只追加 `daily_factor_evidence`（decision_framework:296-345）；score、components、coverage、risk、risk_band、risk_factors、status 与旧 fingerprint scope 均未在该新增逻辑中重写。D13 应用相同 `score_data`（连同完全相同 evidence）在 before/after 运行，以剔除这唯一新增输出键后的旧 dict 比较；我未运行该比较。
- **编排边界不变：** core 的实际 `build_decision_assessment` 调用仍是传 scorer 的 passed/full_result（`webui/core.py:5151,5155,5303,5307`）；没有 P2 新接入 core 的证据，符合 P4 留边界。`analysis/panel/__init__.py` 继续仅在 panel result 中返回 analysts/indicators 等，不含 raw features map；但任务卡 P2 要求的是 `extract_features` 新 key，不应越权改 panel response 或声称用户/decision 已收到该字段。

### §8 / §8.1 指定边界

- 时间键：`analysis/factors/daily.py:31-49` 接受 `date/datetime`、ISO 日期/时间；aware datetime 转 Asia/Shanghai 后取日；适配器将 `DatetimeIndex.to_pydatetime()`（panel/features:33-45）。未发现 RangeIndex 被生成时间。
- provisional：daily:180-205 读取 P1 contract 的 provisional/data status/analysis flag；provisional true/unknown 进入机器原因；base 输出显式保存 provisional，`eligible_for_model` 固定 false（225-249）。未用昨日值替代末bar。
- 逐因子计数：daily:129-164 返回 required/actual/valid；结构错误早返回仍保留 record_count/observation_counts（225-310）。ATR count 使用末15条含前收盘条作为记录分母，14条 TR 依赖本身逐条校验。
- 声明引用：daily:206-223、290-300 校验 P1 schema、频率、64hex、record_count、last_bar_at；只标记 `declared_p1_reference`，其他情形保留 unverified 与原因。它没有宣称独立重算 P1 raw hash；analysis/data status unavailable 与 analysis_allowed false 都作为原因保留（197-200）。纯函数仍固定 `eligible_for_model=false`。
- 冻结公式边界：registry 显式登记 `daily-p0-v1` 六公式、单位、window/min_records、required_fields、ddof/smoothing/missing policy；ATR 用 simple mean、log-vol sample std ddof=1。实现窗口的声明式结构与卡中 8.1 的 D07 MA20 / return20 分窗相符（daily.py:318-401）；没有观察到量额参与这六项因子。

### 一项静态待修复意见（不自行改代码）

`analysis/factors/daily.py:95-98` 的 `_date_aliases_conflict` 只将能解析成日期的 aliases 纳入比较；如行同时含有效 `date` 与无效 `timestamp='bad'`，无效 alias 被忽略，后续 `_selected_date` 优先读取有效 date，整行可能被当作结构合法。任务卡要求非法日期键拒绝。建议实现者确认 alias 语义后让“任何存在但无法解释的时间 alias”进入稳定 reason 并拒绝结构组，或明确只选中首个非空 alias 为生效字段并由主管/组长将这一口径写入验收用例。此点需要源码写者响应/验收用例覆盖；Worker 3 未编辑代码，也未将其归类为测试已失败。

### 检查指纹与状态

本次观察到：

- `analysis/factors/__init__.py`：`71341F2AA48A73EC9B8D94E25F74DDCBEE5E6FDB4B9A45C887A8D8328F45248C`
- `analysis/factors/registry.py`：`FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43`
- `analysis/factors/daily.py`：`05FDB3C02420218908570104B130D17D316A94EF467D76EF17FF6DD8D2FF12D7`
- `analysis/panel/features.py`：`3E7FD79044AE7A196A220EA329CD4765EAF6D849F40E36E8D389BEBCBBD37A8F`
- `analysis/decision_framework.py`：`8A8E24F811EBA0275AFB8DE8D3964B7317135D956155B15665442556D34F417A`

静态结论：真实适配入口、旧评分旁路、决策 hash 裁决和 P4/core 边界符合当前源码检查；需响应上述日期 alias 意见，并等待主管最终 freeze hash。未运行测试，不宣称 D12/D13 或 P2 整体验收通过；P3—P9仍未启动。此报告仍是本轮唯一写入文件。

## 最终冻结稿复核（Worker 1 提交 implementation report 后）

工人1交接报告 `P2_IMPLEMENTATION_WORKER1_20261027.md` SHA256 为 `D566158ADABB8B8689E75F40B11532FA25C2F481EAF93779C388C7D6EB7FE6A6`，声明源码已停止编辑。重新读取最终稿文件并核对其报告哈希：

- `analysis/factors/__init__.py`: `71341F2AA48A73EC9B8D94E25F74DDCBEE5E6FDB4B9A45C887A8D8328F45248C`
- `analysis/factors/registry.py`: `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43`
- `analysis/factors/daily.py`: `11D913673834854058B8CBD23D4C35077EFB644DB7904D42941D91E9EB465C6D`
- `analysis/panel/features.py`: `12F5B51D0ECCEED4978DA4809EC32129E0880D3EB9681929E98FF26FB9A53E57`
- `analysis/decision_framework.py`: `E07F8BCB657D9D6EA910A400B67777229FA534CC8F7691B10788F57C41720205`

以上与实现交接表一致。本阶段为**只读源码复核**；不是运行时哈希/行为测试，也不代替组长最终冻结记录。

### 上轮意见闭环状态

- **显式 panel period 与 P1 contract 冲突：已补。** `analysis/panel/features.py:22-44` 同时检查 `inputs.frequency/period` 和 dict contract；冲突时复制 contract、写稳定 `panel_input_frequency_conflicts_with_contract` reason，并以显式 panel frequency 交给纯函数，所以 `5m` 等不会因 P1 contract 写着 `1d` 而被当日线因子计算。非 dict contract 也保留传给 pure function 的 invalid-contract路径（20-21）。
- **decision evidence 完整性校验：已加强。** `analysis/decision_framework.py:130-183` 除六个 required maps 外校验 value/availability一致性、有限数值、reason code列表、required/actual/valid整数计数边界、overall status 及 `eligible_for_model=false`。缺失与畸形分别产生显式状态；完整对象 JSON-normalized 透传。`computed_input_sha256` 仍覆盖完整 `score_data`（160-169），符合任务卡 §8.1；旧 score/risk 路径没有消费新 evidence。
- **P1声明引用和临时证据：保持要求。** `daily.py:197-224,245-269,278-310` 保留 P1原因、provisional/data_as_of/received_at，固定模型资格 false；先检 schema/frequency/hash/record_count/last_bar_at，未知/冲突输入不会被标成已声明引用。

### 仍未闭环：备用日期 alias 无效值

上一轮提出的边界在最终冻结源码中仍存在：`analysis/factors/daily.py:103-113` 的 `_selected_date` 选第一个“存在”的 alias；`_date_aliases_conflict`（110-113）会过滤所有解析失败的 alias（112），只比较可解析日期。因此记录 `{"date":"2026-10-26","timestamp":"bad",...}` 会按有效 `date` 取时钟；`timestamp` 的无效值既不形成别名冲突，也不令 `key is None`，可能继续进入因子计算。这和实现报告声称“非法日期/冲突别名使整组结构无效”及任务卡非法时间键拒绝的意图不一致。建议：新补丁为任一存在且非空的 date alias 无法解析时添加稳定结构错误（或者由主管明确“只选定优先 alias，未选 alias不参与质量”的规则并同步验收卡）。这是唯一我在本次调用兼容复核中仍保留的静态问题；未编辑源码。

### 复核结果范围

最终稿的 panel/decision 入口、显式周期冲突处理、证据结构检查、旧指纹比较定义与旧评分旁路符合当前任务卡静态要求；core/P4 未接入，按授权正确保持未接。备用 invalid alias 尚待工人1/主管闭环。未运行测试，因此不对 D12/D13、兼容回归或 P2 实际验收通过作声明；P3—P9未启动。
