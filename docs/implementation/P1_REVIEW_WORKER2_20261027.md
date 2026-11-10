# P1 只读审查：时间、来源、缺失与授权语义

日期：2026-10-27（Asia/Shanghai）  
审查人：Worker 2  
范围：只读检查 P1 任务卡、可行性方案及当前隔离副本中 `StockKlineService.get_payload`、K 线缓存/时间线与来源权限相关实现。未修改业务源码、冻结协议、生产模型或生产目录；未运行测试、采集、回测或网络请求。仅本报告是本轮写入文件。

## 结论

当前实现已有若干应继续保留的安全语义：`current_review` 在读缓存/行情前要求可信时间线、完整区间能力及 source policy；数据区间无可信预期时间线时保持 `unknown`；历史展示与当前研判分开；日线来源适配记录实际成功供应商及调整合同。

P1 合入前建议闭环两个中等偏高风险：本地文件回退把服务当前时间伪作数据 `received_at`；权限判定被布尔化后，`current_review` 文案将任意门控失败具体说成 W0 未授权，且 `permission_state` 只有 `unknown_or_denied`。其余事项作为实现约束：不得由来源名推断复权，不得把日线 bar 日期伪造为精确收盘/接收时刻，不得把未知完整性升级为完整，也需明确 `record_count` 的计数边界。

## 发现

### F1 — 本地历史回退的 `received_at` 是响应时刻，不是接收/采集时刻

**严重度：中高；建议 P1 修正。**

证据：`webui/services/kline_service.py:171` 的 `load_local_kline` 只返回 `(records, source)`，未返回原始接收时间；但本地回退在 `:1657-1662` 与 `:1667-1684` 两条响应路径调用 `_received_at()` 填充 `received_at`，包括交给 `range_metadata` 的副本。因此这个值只是本次服务处理时刻，无法证明这些本地文件何时从源接收。当前研判的本地回退虽拒绝为分析输入（`:1654-1662`），历史显示分支仍会暴露此时间（`:1664-1684`）。

最小建议：P1 合同仅透传可核验的原始 `received_at`；本地文件无该证据时返回 `null` 并给出稳定原因码（例如 `received_at_unavailable_for_local_file`）。如需展示本次响应时间，使用独立 `request_at`/`served_at` 字段，不能填入 `received_at`。不要用 bar 日期、文件读取时刻或请求时刻替代。此处不是要求增加本地采集逻辑。

### F2 — 权限门的布尔结果不足以支撑准确的阻断原因

**严重度：中高；建议 P1 响应保留原因分类，不能绕过门。**

证据：`data_store/kline_range_contract.py:110-128` 的 `w0_source_policy` 调用 `check_source_rights` 后只返回 `bool(decision.allowed)`；`:146-170` 的 `source_is_allowed` 又把 W0 不允许与注入 `source_policy` 不允许合并为同一个 `False`。`get_payload` 的当前研判预检在 `webui/services/kline_service.py:1431-1437` 因此统一写“W0 未授权”，即使实际拒绝可能来自注入策略；`:1403` 和 `:1704` 也只给 `unknown_or_denied`。与此同时，`source_rights_gate.py:327-330` 区分 `SOURCE_ACCESS_NOT_CONFIRMED`，`:354-382` 区分来源/用途的 `pending` 与 `denied`，说明原门拥有更细原因，但本调用链丢失了它们。

最小建议：在不改变 fail-closed 行为的前提下，P1 输出可核验的阻断类别/原始稳定 reason code；W0 的 `pending_written_evidence` 应保留为“书面权利证据待确认/权限状态未知或待确认”，不能自动改写成“用户未授权/未确认”。只有原始代码明确是 `SOURCE_ACCESS_NOT_CONFIRMED` 时，才呈现为负责人确认缺失。注入策略拒绝、来源/用途 pending、显式 denied、无可用凭据/网络错误必须保持不同语义；不得把任何类别映射成放行，也不得因报告该原因而跳过 W0。

### F3 — 来源与复权必须来自本批次可核验元数据；当前图表返回不能仅凭 source 名证明复权

**严重度：中；作为 P1 防误标约束。**

证据：`webui/services/kline_service.py:452-455` 的 `_range_metadata` 将 `adjustment` 设为可选且默认 `None`；各成功服务响应在 `:1507-1510`、`:1566-1569`、`:1598-1601`、`:1631-1634` 写入来源并明确 `bar_timestamp_convention='unknown'`，但未见该返回位置附带调整合同。图表缓存自身按 source 分开存储，`data_store/kline_cache_repo.py:1-5,16` 也提醒不同来源可能有不同复权口径。独立日线适配器 `data_store/ohlcv_fetch.py:700-715` 会给成功日线抓取记录明确 `adjustment_contract`，但这是另一调用链，不能自动证明 `get_payload` 所持图表数据具有相同合同。

最小建议：P1 只从本次 payload/对应批次且与行集合匹配的合同复制 `source` 与 `price_adjustment`；缺失则 `unknown` 并写原因。不得因为 `source='efinance'`、`sina` 等名称推断 `qfq`/不复权，也不得把另一个服务或历史注册表的合同套给本批缓存。确认调整合同纳入 `input_hash`。

### F4 — `record_count` / `valid_record_count` 的分母需限定到 builder 实际可见输入

**严重度：中；需在 P1 定义里写清计数边界。**

证据：日线规范化函数 `data_store/ohlcv_fetch.py:67-71` 说明会逐行丢弃坏行；`:130-155` 先筛必需时间与 OHLC，再按时间排序并对重复时间戳 `keep='last'`。成功抓取 provenance 的 `row_count` 在 `:714` 取的是规范化后的 `len(df)`，不是供应商原始返回条数。因此某些下游对象并没有被丢弃原始行的分母。

最小建议：P1 builder 若只拿到 `get_payload` 的 `records`，把 `record_count` 定义为“builder 输入行数”，`valid_record_count` 定义为其中通过合同检查的行数；不要称作供应商原始总行数。只有明确随批次传来的可信 raw count 才能报告 upstream 原始分母。若重复/乱序已经在上游被规范化并无冲突清单，合同应把上游可见范围/分母未知写出来，不能声称检查过不存在的原始冲突。

## 已核对且应保持的约束

- `current_review` 在 `webui/services/kline_service.py:1413-1437` 先要求可信已完成 bar 时间线、明确区间能力和 source policy；:1435-1437 的权益阻断发生在源缓存与抓取分支之前。P1 不得让 `analysis_allowed` 绕过这些条件。
- `:1490-1495` 与 `:1552-1557` 要求当前研判来源的区间完整、回填已持久化且最新 bar 已刷新；缓存陈旧分支在 `:1580-1589`、`:1613-1623` 拒绝作为当前分析输入。历史显示可以呈现 stale cache，但合同必须保留 `display_history` 与 `current_review` 的用途差异。
- `_range_metadata` 在 `webui/services/kline_service.py:452-455, 488-535` 没有可信期望时间线时保留 coverage `unknown`；`:520-528` 的缺口字段也不把未知写成空缺清单。`_fill_trusted_bar_gaps` 在 `:620-628` 对无 trusted timeline 明确 `complete=False`。P1 的 `completeness` 应沿用可信完整性证据，否则 unknown；`data_status`、`analysis_allowed` 与 `completeness` 不应合并为单一布尔含义。
- `get_payload` 的入口目前没有 `request_at` 参数或单次入口时间快照（`webui/services/kline_service.py:1351-1367`）。实现需对非空 payload 的全部正常、缓存、失败/阻断返回统一附入口捕获的带时区 `request_at`；无效证券码仍保持 `(None, error)`。`received_at` 是原始接收/采集证据，不能由 `request_at` 补造。
- 记录时间键只能支持 `last_bar_at` 的 bar 粒度；当前成功响应将 provider 时间戳约定标为 unknown（上述 `:1507-1510` 等）。日线日期不可伪装为 `15:00` 或收盘时接收时刻。没有显式可信 `data_as_of` 时保留 null 与原因。
- P1 的稳定 hash 应只覆盖规范化证券/周期、明确来源/复权合同及 builder 实际纳入的有序行情字段；不覆盖 `request_at`、错误文本、展示用模式、quote overlay 或不进入分析输入的可变字段。相同分析输入跨请求时间应稳定；源/复权/有效OHLCV输入变化应改变 hash。NaN/Inf、布尔价格等应在序列化前拒绝或标为无效，不依赖 JSON 默认 NaN。

## 证据边界

本审查是静态只读核对，未执行测试，也未读取真实供应商响应、用户授权配置或市场数据；不能断言任何来源当前法律许可、运行成功、时间戳的供应商约定或数据完整性。报告中的“当前代码”只指上述隔离工作副本的源码。请由 P1 唯一源码写者对照实现逐项闭环，再由组长按冻结验收矩阵验证；本报告不构成 P1 接受结论。

## 复核补充：实现稿观察（2026-10-27）

本次按当前文件再次静态读取；观察到的源码 SHA256：

- `analysis/quant_contracts.py`: `2F4552AE1D25D743A7AD0F82DD140BFEEA3642EDCFFAC2D2DAF130DCD2478E71`
- `webui/services/kline_service.py`: `6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B`

### F1 状态：合同字段闭环；旧顶层字段仍保留历史语义风险

`analysis/quant_contracts.py:191-200` 对 `source` 为 local 或 `cache_status=local_fallback` 强制合同内 `received_at=None` 并写 `local_fallback_receive_time_unverified`，这一点闭环。`kline_service.py:1366-1389` 在入口捕获 request time 并附合同，原有 `(None,error)` 路径不包装。

但为兼容而保留的 payload 顶层 `received_at` 仍在 `kline_service.py:1701,1704,1716,1726` 用 `_received_at()` 填服务当前时间。合同消费者安全；直接读旧顶层字段的调用者仍可能误读。P1 不要求改旧协议，但必须让新消费者以 `input_contract.received_at` 为权威，并避免 UI/下游将 legacy 字段解释成文件接收时刻。

### F2 状态：合同没有补猜；服务遗留文案仍把布尔拒绝说成 W0 未授权

`analysis/quant_contracts.py:451-452` 仅将旧的 `permission_state=unknown_or_denied` 映射成 `source_policy_blocked_reason_unspecified`，没有猜测具体拒绝原因，符合“不补猜”。

未完全闭环：`kline_service.py:1473-1479` 的 `source_is_allowed(...) == False` 会统一返回 `blocked_source_rights` 和“W0 未授权”文案，而 `source_is_allowed` 本身把 W0 gate 与注入策略 callback 的拒绝都压成 bool（`data_store/kline_range_contract.py:146-170`）。合同 reason code虽不伪造细因，`input_contract` 同时保留整个 legacy payload，所以该文案仍对外可见；它可能把 callback 拒绝误报为 W0 拒绝，也不能区分 W0 的 pending/denied/用户确认状态。最小闭环：保留不放行行为，但返回中性 `source_policy_blocked_reason_unspecified`（或已核验的原始稳定代码）；只有原始 gate decision 精确给出相应 code 时才写成负责人未确认/显式拒绝。尤其 W0 pending 不等同于缺少用户授权。

### 新发现 F5 — `analysis_allowed` 可与派生 completeness 矛盾，存在元数据不一致放行

**严重度：高；应在 P1 闭环。**

`analysis/quant_contracts.py:368-382` 只有 `timeline_trusted is True`、`range_coverage.complete is True` 且 `coverage_status == "complete"` 时才把合同 `completeness` 标为 `complete`；其他组合一律 `unknown`（或在可信 timeline 明确 incomplete 时为 `incomplete`）。但 `:430-438` 的 `analysis_allowed` 只检查顶层 `range_coverage.complete is True`、`range_fill_persisted`/`range_latest_refreshed` 与嵌套 persisted/latest 标志，没有要求派生 `completeness == "complete"`、`timeline_is_trusted` 或 `coverage_status == "complete"`。

所以若输入同时给 `range_coverage.complete=true`、四个持久化/最新刷新标志为 true，但 `timeline_trusted=false` 或 `coverage_status="unknown"`，builder会给 `completeness="unknown"`，仍可给 `analysis_allowed=true`（其余可用/新鲜/行质量条件成立时）。这是明确的 fail-open 矛盾，不要求真实 provider 已产生过这种对象即可成立；合同的职责正是拒绝矛盾元数据。

最小建议：`analysis_allowed` 直接要求派生 `completeness == "complete"`，并要求 timeline trust 与 status 的组合一致；否则置 false、加稳定原因码。保留 `data_status`、`completeness`、`analysis_allowed` 三个独立维度。不能用单一顶层 `complete` 覆盖其余未知证据。

### 未知字段的放行边界

- `price_adjustment="unknown"` 在 `:174-183` 被记录为 unknown/reason，但并未进入 `hard_quality_issue` 或 `analysis_allowed` 条件（`:408-438`）。因此 current_review 可能在复权未知时仍返回 `analysis_allowed=true`。若 P1 `analysis_allowed` 是“可进入任何当前研判”的准入标志，应要求调用方/任务登记所需 adjustment basis，并在不可确认时阻断；若这里只表达复用既有服务门，可将其限定命名/文档为“通过现有新鲜度与结构质量门”，不能表示数据与所有分析模型兼容。当前任务卡需由主管明确这个语义，不能由此报告擅自指定某种复权方式。
- `data_as_of` 缺失会正确保留 null 与 `data_as_of_not_provided`（`:351-364`），但也不阻断 `analysis_allowed`。若新鲜度门实际只由 `data_stale=false` 及 latest-refresh 的可信批次证据表达，可接受；否则需把该门所需的可得截止显式登记。不能把 `last_bar_at` 自动等同于 provider information cutoff。
- 分钟 bar 无 timezone convention 时记 `bar_timezone_convention_unknown`（`:282-295`），当前仅用 Shanghai 本地解释检查未来值；该原因不进入 `hard_quality_issue`。若 trusted timeline/精确 provider contract 足以确认该批键映射，应将这项映射证据保留在合同；没有对应证据时，不能仅以本地时区猜测后的顺序验证宣称时间语义已充分可信。

### 其余原审查点的当前状态

- `last_bar_at` 仍按有效行序列最后一个 key 取值（`:347`），乱序计数和 `data_status` 会阻止其进入 `analysis_allowed`（`:319-345,408-438`）；可接受，前提是乱序记录不会被静默删掉。
- required OHLC、有限正数与 OHLC 关系被逐条验证；可选 volume/amount 缺失/负值单独报告，不把其失败作为必要行失效（`:222-304`），符合可选字段不得无故封掉正常行情的合同。
- 行顺序被保留在 `input_hash`；重复、冲突重复、乱序分别计数，时间值与数值作规范化（`:134-148,306-328,455-460`）。分母只代表 builder 收到的 `payload.records`，不代表上游供应商原始条数；F4建议仍适用。
- 复权未知有显式 reason，调整合同仅从 payload 原字段读取（`:174-183,463-480`）；未见从 source 名自动猜 qfq。此前 F3 的主要要求已闭环。

本补充仍是静态只读判断，未运行测试；源码哈希是上述观察时点的快照，若唯一写者之后继续修改，组长应以冻结后的哈希重新核对。本补充不替代组长验收或主管接受结论。

## 最终冻结稿复核（2026-10-27）

已按指定最终哈希复核：`analysis/quant_contracts.py` 当前 SHA256 为 `D4DD6BDE89B6C5F97C874FCCB1F2F93CB6975552336F09A64FAAF4D97B15B698`，与冻结值一致。

**F5 闭环。** `analysis/quant_contracts.py:368-382` 仅在 `timeline_trusted=true`、`complete=true`、`coverage_status="complete"` 三项一致时派生 `completeness="complete"`；`430-438` 的 current-review `analysis_allowed` 现要求 `request_iso is not None` 且 `completeness == "complete"`，并保留原有 fresh/persisted/latest-refresh 门。因此先前指出的“completeness unknown 但 analysis_allowed true”矛盾组合现会 fail-closed；无效或无时区的 request time 也不会放行。此项按静态逻辑复核，未运行用例。

**关于未知元数据的范围澄清。** 任务卡明确规定 P1 合同描述现有输入/门的证据，不代表所有模型适用；复权未知、`data_as_of` 未提供、分钟时间约定 unknown 可作为如实描述与 reason code，不要求 P1 全局阻断。此前“若准入需要则要求调用方/任务登记”只适用于各自消费者的后续适用合同，不构成本轮 P1 阻塞项；后续 P2/P3/P8 分别承担对应任务/期限合同。P1 仍须保持 unknown 为 unknown，不推断、不伪造。

本次只读核验及报告更新；无源码修改、无测试、未启动 P2。

## C09 单点复核：既有 gap 状态保留（2026-10-27）

最终 `analysis/quant_contracts.py` SHA256 与指定冻结值一致：`2E993552F7587EEE1EAB80150ED45E2C5492147C281DEDC3574F2783D020E76C`。

**结论：C09 范围闭环，未发现本补丁扩大放行或分母变化。** `:368-376` 优先读取 payload 的 `gap_status`，仅当缺失/空值时回退读取 `range_coverage.gap_status`；`:371-376` 原样去空格并保留为 `existing_gap_status`，`:375-376` 以 `existing_gap_status:<原值>` 加入原因码；`:505` 将独立字段返回。完整性仍独立按 trusted timeline、complete 布尔值与 `coverage_status` 一致性判定（`:378-392`附近的派生逻辑）；`analysis_allowed` 仍要求 `request_iso` 非空且派生 `completeness == "complete"`，以及原 freshness/persisted/latest-refresh 和输入质量门（`:439-448`）。`existing_gap_status` 本身未被用来提高准入，也未更改 `record_count=len(payload.records)`、`valid_record_count` 或其分母定义（`:206-211,304,493-495`）。

权限语义未见推断：合同仍只把 `permission_state=unknown_or_denied` 记为 `source_policy_blocked_reason_unspecified`（`:462-463`）；没有把 gap status 转成 HTTP 401/403、用户授权缺失或某一具体 rights decision。该补丁仅补回已有 payload/range coverage 的 gap 事实与对应原因码，不改变 source policy gate。

本条为指定哈希的静态只读核对；未运行测试，也未触碰组长独占 runner、源码或准入规则。
