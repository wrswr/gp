# P1 调用兼容审查（Worker 3）

日期：2026-10-27（Asia/Shanghai）  
范围：只读审查 `StockKlineService.get_payload` 返回分支、Robyn/core/盘中调用者、历史展示与当前研判用途、报价叠加和现有阻断。未修改业务代码；未运行测试、服务、模型、网络请求或生产任务。

## 结论

推荐由 `get_payload` 的公共入口统一包装每个非空 payload，捕获一次带时区的入口 `request_at`，并调用 `build_kline_input_contract(payload, request_at=...)`。这样所有返回分支都能带合同；Robyn 路由和现有调用者无需改变 tuple/API 形状。保留无效证券码的 `(None, 'Invalid stock code')`。合同只补充字段，不覆盖 `available`、`records`、来源、错误文本、range coverage、报价字段或现有阻断结果。

关键语义：`available` 是展示/记录可用标志，不等于 `analysis_allowed`。历史缓存可以 `available=True` 且 `data_stale=True`；`current_review` 的阻断响应则为 `available=False, records=[]`。盘中研判当前特意读取 5 分钟 `display_history`，再在调用层应用自己的在线报价、新鲜度、时间口径和闭合K线门槛；不可把新增合同误用为这些门槛的替代。

## `get_payload` 返回分支盘点

`webui/services/kline_service.py:1351-1718` 当前返回 `(payload, error)`：

| 行号 | 路径/既有行为 | 接入兼容要求 |
|---|---|---|
| 1360-1365 | 校验用途、解析代码；证券码无效返回 `(None, error)` | 保持 `None,error`，不为 None 合成 payload |
| 1371-1410 | `blocked_current_review` 统一返回不完整/未知 coverage、空 records、`available=False` | 合同应描述该阻断；不得将其改成可分析或覆盖已有 `gap_status` |
| 1412-1438 | 当前研判在读取缓存或发请求前因可信时间线、区间能力、能力声明或 W0 授权阻断 | 这些是早期安全门；合同构造不得触发获取，也不得绕过门 |
| 1456-1473、1486-1519 | Sina 正常/非 stale 返回；历史日线可叠加报价；`available=True`，附 patterns、operation、range metadata | 原字段原样保留；合同反映 payload 实际 records 与报价标志 |
| 1475-1484 | 报价叠加仅限 `display_history` 的日线且需 quote source policy | 保持用途/频率限制；合同不能令 current_review 使用 overlay |
| 1521-1547 | efinance 选择；current_review 两源均无记录时返回空记录/不可用 | 失败 payload 也必须附合同，状态维持 unavailable/阻断 |
| 1549-1578 | efinance 非 stale 返回可用记录、patterns、operation 与 range metadata | 字段增量兼容 |
| 1580-1611 | efinance stale cache：current_review 返回 `available=False, records=[]`；历史用途返回 `available=True` 的 stale records | 不得因 `available=True` 赋予历史缓存当前研判资格 |
| 1613-1644 | Sina stale cache：相同的当前阻断/历史展示分流 | 同上 |
| 1646-1685 | local fallback：current_review 返回空记录、不可用；历史用途可展示 stale 本地 records | 区分历史可见与当前可用；不要把本地回退当在线成功 |
| 1687-1698 | Sina 抛错且无回退时，返回空/不可用并含 detail | 错误与来源现状保留；不得猜 401/403 |
| 1700-1707 | 所有来源均因权限策略拒绝时，空/不可用并标记 permission state | 保留权限结果与“未读取/未请求”的语义 |
| 1709-1718 | 其他空结果返回空/不可用 | 仍需合同，原因按可观察字段表达，不能编造来源错误 |

`_range_metadata` 的合并结果由各分支生成（如 1518、1545、1577、1590、1623、1684、1697、1706、1717）；合同可读取这些信息，但不可回写/篡改它们。

## 调用者与用途

- `webui/robyn_app.py:612-621`：`/api/stock-kline/:stock_code` 调 `_get_stock_kline_payload`，响应是 `{"success":true,"data":payload}`。在服务 payload 内新增 `input_contract` 会自然到达客户端；无需更改 HTTP envelope 或路由字段。
- `webui/core.py:4311-4318`：`_get_stock_kline_payload` 是薄转发，保留 `(payload,error)`。Robyn `get_stock_kline` 使用它。不要改变该返回协议。
- `webui/core.py:331-335`：`_trading_plan_kline` 直接取 daily 默认 `display_history` 并把完整 payload交给 `TradingPlanService`。调用者可能消费 `available/records/source`；新增字段不得改变原字段含义。
- `webui/robyn_app.py:1762-1765`：量化雷达 `_quant_kline_fetcher` 直接读取 `records`，忽略 error/合同。对它加合同应只是附加元数据，不改变其返回 `list`。
- `webui/templates/stock_analysis_home.html:4265-4269,4542-4559,4604-4617`：下载报告、逻辑支撑、三日情景都通过 stock-kline HTTP route，以 `available` 选择 `records`。这些属于日线展示/历史研究，不能由 `analysis_allowed=True` 推断实时研判成功，也不应因合同增加而减少原展示记录。
- `webui/core.py:4321-4339`：盘中入口先经 `_online_quote_for_analysis`（在线报价权限检查及有效报价；见 3618-3653），再调用 `_get_stock_kline_payload(... period='5m', limit=500, force_refresh=True, purpose='display_history')`。它在 4337 检查 error、payload 与 `data_stale`，随后筛掉晚于当前时刻的记录（4340-4351）。因此不要为了让合同准入为 true 而将调用 purpose 改成 `current_review`：当前 K 线服务的该用途要求可信已完成时间线、声明支持分页补齐的 Sina/efinance provider 和 W0 授权（1412-1438），无配置会在请求前 fail-closed，改变盘中图表/分析既有取数行为。
- `webui/core.py:4353-4379`：盘中规则分析取 `bar_timestamp_convention`；只有 convention 为 `end` 且 review 未处于 stale/outside/data_insufficient/unavailable 才请求概率估计。Convention 未知会保留规则面板但将模型状态置为 `unknown_timestamp_convention`；不得把未知改为 end。
- `webui/core.py:4394-4420` 及 `webui/templates/stock_analysis_home.html:2658`：下游分别保留 `latest_bar_at/data_as_of/kline_source/received_at/bar_timestamp_convention/price_adjustment/quote_updated_at` 展示。合同应与这些已展示审计信息一致，不能以 `request_at` 填补 `received_at` 或把最近bar时间称为收取时间。

源码范围内 `get_payload(` 的直接调用共 3 个：`webui/core.py:332`、`webui/core.py:4315`、`webui/robyn_app.py:1764`，加服务定义 1351。Robyn 的 stock-kline route 经 core wrapper；未发现需要改 route 才能返回合同的调用点。

## 报价叠加

`kline_service.py:1280-1330` 的 `_apply_quote_to_records` / `_overlay_realtime` 会把当前实时报价应用到当日记录并返回 quote metadata。`get_payload:1475-1484` 明确限定在 `purpose='display_history'` 且规范频率为 `1d`，并检查 quote source policy；current_review 与 5m 不使用。该叠加可能改变最后一条日线 OHLCV（展示中的形成中日K），所以 input contract 应针对返回 payload 的真实 bars 计算 hash，并明确 purpose/source/adjustment/quote 状态；不得把这个历史展示合同作为训练/当前研判的冻结输入引用。不要为了 P1 改动叠加顺序、报价 provider 或日线可见效果。

## 建议的最小接法

仅由 P1 源码写者实现：在公共 `get_payload` 入口捕获一次 aware `request_at`，将现有主体作为私有实现调用，随后仅在 `payload is not None` 时复制顶层 dict 并附 `input_contract`。返回 error 仍按原值返回；原 payload 对象/records 不原地修改。合同入口从返回 payload 读取已解析 `code/period/purpose/source/cache metadata/records`，不要重新解析请求或自行发网络/数据库请求。若用该包装方案，应保留当前签名、关键字参数和 `self` 行为；内部私有方法仅限该服务类，core/Robyn 不需要适配。

`analysis_allowed` 至少要求同时满足对应用途的现有门槛；对 `display_history`，只表达展示记录是否满足合同定义的基本数据条件，且不能表示当前线上研判获准；可以在合同中增加清晰的用途范围字段/原因。对 `current_review`，若服务返回的是早期阻断 payload，必须为 false 并带现有阻断 reason。模型适用、时间戳 convention、标签成熟和预测验收仍是各自后续门。

## 必须保持的旧接口行为

1. `get_payload` 返回二元组，错误参数仍可返回 `(None, error)`；其他原有分支仍返回 payload 与既有 error 值。
2. `available/records/source/cache_status/data_stale/message/detail/range_coverage` 等旧键含义与值不因新增合同而变；stale/local 历史数据可以继续展示，current_review stale/阻断仍为空记录和 unavailable。
3. API route 仍为 `/api/stock-kline/:stock_code`，响应仍为 `success/data`；合同只在 `data.input_contract`。
4. quote overlay 仍只影响获准的 daily `display_history`；quote fields 与时间保持原样。盘中 5m 不接受该日线 quote 覆盖。
5. `display_history`、`current_review`、`historical_research` 等用途不能互换；来源优先级和 W0 权限不改。
6. `range_coverage.complete/latest_refreshed/range_fill_persisted` 的含义不以记录条数或 `available` 推导；未知时间戳/完整性保持 unknown。

## 待主管裁决（不自行更改）

1. 方案第 3 节说“数据失败在模型之前终止，返回精确来源及原因”；当前盘中路径不直接以分钟K的 `current_review` 调服务，而是 `display_history + data_stale` 检查（core:4334-4338），并在单独报价链与后续模型门控制。若新总方案要求所有盘中 K 输入都使用 current_review 完整区间门，则它与当前路径/早期 fail-closed 能力依赖存在行为冲突；P1任务卡要求忠实描述且不借元数据改造拆门，建议 P1 暂保持现状，在合同明确“display only / 不授予当前分析准入”，由主管裁定是否另开后续变更。
2. 盘中即使 `data_stale=False`，`bar_timestamp_convention` 目前固定 unknown（kline_service:1509-1510、1569），core 明确不生成模型概率直到可信来源时间口径为 end（core:4355-4379）。P1不能用 inferred `last_bar_at` 或 `request_at` 改写该现有门；若上位需求期望当前盘中概率，需要单独核实 provider timestamp contract，而不是在 P1 元数据层放行。
3. 成功分支中的 patterns/operation 是在 payload 返回前由行情 records 计算（例如 kline_service:1513-1514、1573-1574），而 current_review 的早期阻断无此字段。`input_contract.analysis_allowed` 不应被解释为这些旧展示计算已验收或可用于新模型。

## 完成/验证状态

- 初审已完成；待工人1实现稿后按本范围复核，当前报告不表示 P1 验收通过。
- 本报告是本轮唯一写入文件；未写业务源码，未运行任何测试/runner/编译、行情请求或生产任务。
- 已有历史隔离副本改动原样保留；未回滚。由我启动的进程：无。

## 第二阶段：实现稿兼容复核（2026-10-27）

复核范围仍限 P1 调用兼容。只读查看 `webui/services/kline_service.py` 与 `analysis/quant_contracts.py`；未运行测试或请求数据。以下行号按本次复核时的文件版本。

### 复核结果

- **旧主体与 tuple 接口：通过静态检查。** 公共 `get_payload` 在 `kline_service.py:1351-1391` 保留原参数名/默认值/关键字参数及 `(payload,error)` 返回类型；原实现主体移入 `_get_payload_impl`（1393 起），内部仍对无效代码返回 `(None, 'Invalid stock code')`（1404-1407）。公共入口遇 `payload is None` 原样返回 `(None,error)`（1374-1375）；其余路径浅复制顶层 payload、增加 `input_contract`，并仍返回 `(enriched,error)`（1378-1391）。Robyn/core 调用协议无需改动。
- **非空返回统一附合同：通过静态检查。** 所有旧返回分支都在 `_get_payload_impl` 内（当前对应第一阶段表中 `kline_service.py` 行号整体 +42）；公共 wrapper 对任何非 None payload 统一包装，包括正常源、缓存/本地历史、当前研判早期阻断、权限阻断和空结果。唯一不附合同的是既有 `payload is None` 的参数错误形状，符合任务卡“非空payload出口”和保留 None/error 协议。
- **purpose 继承风险：已修复。** wrapper 建 `contract_payload` 副本；只有旧分支未返回 `code/period/purpose` 时才从已解析请求补齐（1380-1387），实际 purpose 经 `validate_purpose(purpose)` 规范化后写入副本。`build_kline_input_contract` 从该副本读取 purpose（`quant_contracts.py:150-166`），不会因 Sina 错误空结果、默认空结果等旧分支漏字段而退回 `display_history`。enriched 原 payload 不被注入或改写这些兼容字段。
- **报价叠加后 records：接入时序正确，静态检查通过。** `_apply_quote_to_records` 仍在 1280-1301 原地更新当日最后一根日K的 close/high/low/pct_chg；overlay 在 1322 执行。`get_payload` 只对 `display_history` 且 1d 允许 quote（1517-1526），先完成 overlay 再组成分支 payload（如 Sina 1540-1561、efinance 1602-1620），公共 wrapper 最后才构造合同。因此合同的 `input_hash` 根据已返回、确实显示的 OHLCV 行计算，而不是 overlay 前的旧bar；合同也标识 quote overlay/provisional（`quant_contracts.py:397-411`），同时 display_history 的 `analysis_allowed` 固定 false（424-427）。current_review 与5m overlay限制保持原样。
- **真实调用/旧门：保持第一阶段判断。** Robyn/core 不需要为合同调整 envelope。盘中服务仍走 `display_history`，其 freshness、bar convention 与模型门未由 wrapper 修改；不得把 `display_allowed` 或 `data_status=available` 当成模型/当前研判准入。

### 实现稿当前检查指纹与限制

- 检查时 `webui/services/kline_service.py` SHA256：`6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B`。
- 检查时 `analysis/quant_contracts.py` SHA256：`128B9BC07C87E0BF62A228103AE07B21D16D8D15E998330C05FEB18B86449997`。
- 两文件最后修改时间分别为 2026-10-27 00:39:42、00:38:07（Asia/Shanghai）；复核读取期间 wrapper 连续版本包含 purpose fallback。未执行测试，因此这里只确认源码结构/控制流，没有宣称运行分支行为已通过测试矩阵。
- `analysis_allowed` 的 display_history/current_review 分支沿用 P1 既有静态规则；第一阶段列出的旧 current_review 严格时间线/区间门与盘中 `display_history` 路径潜在产品语义冲突仍需主管裁决，不由本次兼容复核放行或改动。

第二阶段结论：当前实现稿在本次指定的四个兼容检查点（wrapper/tuple、非空返回覆盖、报价叠加时序、缺省 purpose 继承）静态兼容；P1整体仍需工人2/4意见、组长测试验收和主管最终核验。本报告仍不是 P1 ACCEPTED。
