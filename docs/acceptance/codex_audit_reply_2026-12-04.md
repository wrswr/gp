# Codex 严格审计结论（2026-12-04）

## 审计范围与结论摘要

对照 `codex_review_request_2026-12-04.md`、当前工作区源码、相关原有测试/执行计划，以及知识图谱运行库中的指定模型记录，静态审阅 A–F。**没有修改业务代码，也没有重启容器。**改动明细中报告的“64 passed、2 skipped”及 Node 回归结果是提交方记录；本次没有重跑这些测试。

评级如下：

| 项目 | 评级 | 核心判断 |
|---|---|---|
| A 行业分页与 `f124` | **严重偏离（含明确 PIT 风险）** | 分页方向正确，但缺页可以被当成完整缓存；新时间戳被接纳时没有和历史研判锚点比较，可能让实时板块值进入历史评分。 |
| B investor sentiment partial | **符合原设计** | 生产端明确把“有带来源和时点的基线分项、但整体组件不完整”标为 `partial`；消费者仅接受有基线且分数有限的结果，是修复生产者/消费者状态不匹配。 |
| C KG P0 模型资格 | **严重偏离** | 在上层绕过底层明确返回的 `eligible_for_model=False` 和测试断言，以较弱的重新推导条件开启模型准入。 |
| D 基线模型拟合及入账 | **严重偏离** | 直接用本地 OHLCV 重造标签并 append 为 T4 `trial` 模型，绕过 `fit_trial_candidate()` 对预测快照、成熟标签、特征引用和 PIT 分母的账本装配；模型实际已入库并绑定运行配置。 |
| E 页面请求按需补行情 | **严重偏离** | 页面批量任务先联网采集，再声明输入策略为 `scheduled_local_snapshot_only`；默认开关为 1，且调用者丢弃按需采集的返回状态。 |
| F 历史摘要和详情懒加载 | **符合原设计（传输层）** | 默认完整历史 API 保留，摘要只供首页列表，详情点击后单独读取且失败有提示；但服务仍会在缓存失效时读/解析整个 JSON 文件，所以不是存储层懒加载。 |

## 1. 是否删除或隐藏了失败原因或 fail-closed 逻辑

**不能认可“没有删除或隐藏任何原因展示/fail-closed 代码”这一绝对表述。**在本次列明的相关路径中，没有发现 F 删除完整详情或失败提示；B 也没有接受无基线、非有限分数的情形。但发现两类边界变化：

1. **C 绕过了显式 fail-closed 输出。**`analysis/factors/daily.py` 固定输出 `eligible_for_model=False`，`tests/test_daily_factor_contract.py` 多处断言该字段必须为 `False`；`research/knowledge_graph/forecast.py::_p0_evidence()` 现可不顾该值，按另设条件将它改成 `True`。这是绕过既有门禁，不是单纯增加缺失原因展示。
2. **E 隐去了适配器级失败的具体原因。**`ensure_verified_qfq_for_review()` 返回带 `status/reason/detail` 的结果；页面调用方没有检查或保存这个返回值。异常分支仅记录股票代码，未传递异常类型/原因。随后本地快照研判可能仍显示“缺行情”，但无法从该研判结果追溯刚才的适配器为何失败。

A 的缺页处理也没有将“总数未满足/中途空页”作为明确失败状态：循环结束后只要已有行就缓存返回。它不会伪造价格，但可能把不完整板块集合表现为可用列表。与此相反，工作区中不少行情评分路径把缺失默认分改为 `None`、并保留 `unavailable/error`，属于更严格处理。这里的结论针对 A–F 及其直接调用路径；同一工作区还有大量其它未提交修改，不能据本审计证明整个工作区每处缺因逻辑都无遗漏。

## 2. 六项逐条评定

### A. `analysis/sector_api.py::_load_all_sectors()`：严重偏离（分页本身正确，PIT 接线不合格）

分页请求 `pn=1..7, pz=100` 并增加 `f124`，解决单页截断的方向是对的。`f124` 解析到上海时区再生成日期，也比没有 source clock 更可审计。

但实现仍有两项会影响原有 PIT/完整性约束的问题：

- 最多请求 7 页。若 API 声明的 `total` 大于实际收集数，或者中间某页返回空 `diff`，代码会退出循环，并在 `all_sectors` 非空时缓存这个部分结果；它没有要求 `len(all_sectors) >= total_expected`，也没有把不完整状态返回给调用方。
- `f124` 只解析成自然日，丢失了时分秒；更关键的是，板块评分器 `OpportunityScorer._score_sector_sentiment(..., as_of=...)` 的外部回退校验只检查来源日期不晚于“今天”，不检查不晚于传入的 `as_of`。这个回退路径调用 `get_sector_info_and_sentiment()` 获取实时行业值。因此当它用于历史锚点时，新加的实时 `f124` 可能使实时板块情绪看起来有来源时点、继而通过评分可用性判断。这是前视数据风险。

**建议：**页数读取 `total` 动态确定；遇到缺页或总数不符时返回 `partial/unavailable` 并不缓存成完整结果。`data_as_of` 保留精确来源时间；每个消费者必须强制 `source_as_of <= requested_as_of`。历史研判没有对应时点板块快照时应拒绝该回退并保留缺失原因。添加覆盖第 7 页未完、页间空缺、字符串时间戳、时间晚于历史锚点的回归用例。

### B. `_score_investor_sentiment()` 接纳 `partial`：符合原设计

`InvestorSentimentAnalyzer.get_comprehensive_sentiment()` 明确只在观测到有来源和时间戳的分项后形成分数，并把 `score_base_basis` 设置为由这些实际分项生成的列表字符串；缺少组件时整体状态仍为 `partial`。`opportunity_scorer` 原先只接受 `available`，而生产端永远不会产出该状态，所以这是消费者/生产者状态枚举不匹配。

现有更改仍要求 `partial` 且 `score_base_basis` 非空及 `raw_score` 有限值；生产端在没有观测基线时返回空综合分。来源时点过滤也仍在生产端执行。因此判断为修 Bug，而不是取消“无来源/无基线不评分”的门禁。分数仍带 `heuristic_proxy_score_not_probability` 与 `research_only` 语义。

**建议：**维持该行为，同时不要把 `partial` 显示成完整情绪覆盖；若以后 `score_base_basis` 不再由上述生产函数生成，应改成结构化、版本化基线证据对象，避免只用任意非空字符串作为资格条件。

### C. `_p0_evidence()` 重算 `eligible_for_model`：严重偏离

底层 `compute_daily_factors()` 返回 `eligible_for_model=False`；测试 `test_daily_factor_contract.py` 的普通、不可用许可、临时输入路径都明确断言 false。上层现有代码在底层 false 时，只要 `overall_status == available`、非临时、无 overall reason、合同写了 `price_adjustment == qfq`、candidate 非临时，就自行改成 true。

`overall_status=available` 说明特征都可计算，不自然等同于“输入已获模型使用授权”。上层条件没有要求 `input_contract_analysis_allowed is True`，也没有要求前复权证据/引用已核验；`price_adjustment == qfq` 只是口径标签。底层门禁和测试都没有同步改成一项明确、可审计的新准入合同。因此这不是修复一个单纯 deadlock，而是绕过显式门禁。

**影响范围：**KG 的 `factor_model_score` 研究候选支路会因此可以计算。代码仍把这类输出标为未校准的 research-only，且 `formal_chain_touched=False`；本次没有证据显示它已成为正式推荐分或正式预测概率。但模型候选输入门禁已经被改变，不能据此把它描述成“没有改变模型资格”。

**建议：**恢复尊重底层 false；或者新增单独的、版本化 `input_model_admission` 合同，在一个权威准入函数中检查输入哈希/来源权限、`analysis_allowed=True`、QFQ 证据引用、完整可用因子和非临时状态，并相应修订底层 schema 与测试。不要在 `_p0_evidence` 用 `price_adjustment` 字符串替代来源/权利证明。修改 pipeline 源文件后还应重建 manifest 并使旧模型 hash 失效。

### D. `fit_baseline_kg_candidate_model.py` 与绑定的 trial：严重偏离 T4

本地只读核验确认目标 `factor_weight_snapshot` 已在 `runtime/research/knowledge_graph/research.sqlite3` 存在：ID `7496bdf7…bafd079`、状态 `trial`、样本数 10,402、训练元数据为 120 只股票、行情日期截至 2026-11-25；`.env` 中确有该 ID 的 `LUMO_KG_CANDIDATE_MODEL_SNAPSHOT_ID` 绑定。`compose.yaml` 会把该值交给服务。故这不只是未运行的研究脚本。

脚本的训练行来自规范 `ohlcv` 表，按收盘价比较 `t` 与第 3 根后续行情生成标签；它没有从 `forecast_snapshot` 与成熟 `label_event` 账本取训练样本，也没有逐样本绑定特征观察引用/账本哈希。它选取“历史行数最多”的前 120 只，而预注册内容声明的 universe policy 是 1,000 样本、`sha256_rank_asof` 选择、shortfall fail-no-top-up；脚本没有按此协议生成 roster。`compute_daily_factors()` 的输入合同只传 `code/data_as_of/price_adjustment`，未构造完整的 `lumo-quant-input-v1` 来源与输入哈希合同；脚本仅检查各因子 `availability`，不检查 `input_ref_status` 或 `eligible_for_model`。模型 `training_input_sha256` 只哈希库名、截止日期、行数、股票数和因子 ID，不是实际训练行/标签内容的哈希。

这与 T4 要求的 `fit_trial_candidate()` 从最新账本版本装配 `forecast_snapshot + label_event + factor_observation refs`，逐项检查成熟度、时间、来源权限、记录完整性并将排除分母留痕的训练契约不相容。`status=trial`、未校准、PIT 日期切到 11 月 25 日，只能说明运行时不会把它称为正式概率；不能弥补训练数据来源与预注册 roster 不符。

**建议：**当前不要在页面使用该 trial 方向；运行配置不应绑定此模型，先通过显式配置解除绑定。不可变的 trial/model 记录不要删除或篡改；在审计中标记为 `not_confirmed/superseded`。后续由 `fit_trial_candidate()` 从满足 T4 条件的历史账本拟合；若暂时没有足够到期 forecast/label 行，则保持 `candidate_model_not_supplied`，将本次 OHLCV 训练明确隔离为独立实验记录，不能注册成 T4 trial。

### E. 页面请求前按需适配器刷新：严重偏离

`DailyReviewBatchService.run()` 创建的批次 manifest 明确写 `input_policy="scheduled_local_snapshot_only"`。但 `_run_batch_analysis_job()` 在页面任务中，只要不是历史/阻止模式，且 `LUMO_ON_DEMAND_ADAPTER_REFRESH` 为真，就逐股调用 `ensure_verified_qfq_for_review()`；该函数先查本地，若缺当日有效 QFQ，会调用 `collect_eod_batch()` 和 `_collect_stock()` 请求适配器数据。Compose 默认值是 `${LUMO_ON_DEMAND_ADAPTER_REFRESH:-1}`，故未另外设置时路径默认开启。

采集发生在建立“scheduled local snapshot only”批次之前；同一页面请求可能改变本地可用数据，再读取本地快照。这破坏了输入策略的可复现含义。调用方还忽略函数返回的 `already_ready/unavailable/rejected/detail`，只在抛异常时打印股票代码，适配器拒绝/未取到的具体原因没有进入页面审计记录。

**建议：**严格按既有边界，把 refresh 放回定时 EOD 采集任务，完成后写入有完整来源/锚点/状态的本地快照，再由页面只读。若产品明确要页面按需采集，应新设不同版本的 `input_policy`，把逐股采集状态、来源、失败原因、请求时间和最终采用快照 ID 放进 cohort，且避免 silent ignore；不能同时声明 scheduled-only。

### F. `/api/prediction-history` 摘要与懒加载：符合原设计（传输层）

摘要参数由用户界面显式传 `summary=1&limit=50`。后端只在该参数下走 `list_summaries()`；原 `/api/prediction-history` 默认仍调用 `list()` 返回完整记录，兼容旧调用。摘要保留列表需要的日期、股票代码/名称和资格布尔值；点“查看本次结果”再走新详情路由。详情缺失返回 404，页面捕获请求错误并显示“读取历史详情失败”，不会静默把摘要冒充完整研判结果。

这是页面传输量优化，不改研判或推荐资格逻辑。实现上的限制是 `list_summaries()` 仍调用 `_read()`，缓存失效时会读取、解析并深复制整个历史 JSON，再做摘要；因此网络响应变小，不等于后端文件 I/O/反序列化也按需。改动说明中的 `6.05 MB → 16.8 KB` 数值本次未独立重测。

## 3. 验收与后续优先级

1. 首先停止使用/解除配置里绑定的 `7496bdf7…bafd079` trial 模型；保留其不可变账本作为审计证据。
2. 修正 C 的模型准入来源合同；没有完整来源/权利/前复权证据时必须继续 fail-closed。
3. 修正 E，恢复页面请求不采集的 scheduled-only 边界，或明确引入全新的 on-demand 输入策略并把返回状态留痕。
4. 修正 A 的分页完整性与 `source_as_of <= historical as_of`，特别覆盖 `_score_sector_sentiment(as_of=...)` 的实时回退拒绝行为。
5. B 可保留现有逻辑，增加一条基线存在/缺失状态测试，确保 `partial` 仍显示部分且无法转换为完整覆盖。
6. F 无需为逻辑正确性回退；若还需消除后端读取瓶颈，再将历史存储改成可索引/分页格式，但这属于后续性能工作。

本次未运行声明中的 64 项 pytest，也未做在线页面/容器验收。知识图谱记录核验为 `mode=ro` SQLite 读取；没有写入或删除数据。
