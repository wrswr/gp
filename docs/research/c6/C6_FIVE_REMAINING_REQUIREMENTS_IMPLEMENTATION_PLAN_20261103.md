# C6 五项剩余需求实施目标 — 2026-11-03

## 总目标

把已迁入开发版的 C6 研究组件按产品需求逐步接线，并补上可审计的真实数据与前瞻评估基础。产品范围维持 **forecast-only**：不新增量化买卖、组合生成、自动下单或交易执行。每一阶段都要有源码差异、针对性验收记录和哈希；证据不足时显示 `not_confirmed`，不得把合成或历史回放结果说成真实 Lumo 预测效果。

## 当前基线

- 已在开发版：F1 横截面研究候选评分与离线 CLI；F2 前瞻数据合同校验器；F3 Linux Docker/Qlib 合成 runner 和公开价格样本的完整性/CSV 解析 smoke；F4 Qlib 探索性回放和评估器；F5 哈希校验的只读历史研究摘要页/API。
- F5 只读研究摘要的定向 Docker 测试和浏览器视觉/交互验收已有通过记录。它不是日常 Lumo 预测页面。
- F3 接受范围不含权威点时股票池、完整公司行动和日历证据。F4 探索性回放已完成，但真实同期 Lumo 预测效果仍为 `not_confirmed`。
- 开发版已有通用自选股和模拟账户模块；它们尚未按本计划接入 C6。模拟账户不等于本计划要新增下单或交易功能。

## 实施顺序与验收目标

| 阶段 | 需求目标 | 具体代码产物 | 验收门 / 依赖 | 状态 |
|---|---|---|---|---|
| 1 | 候选查询后随查随存 | 为每次候选查询生成不可变 query/run ID；保存完整筛选请求、完整命中成员、显示/命中/基数计数、来源/筛选条件、查询时点和内容哈希。筛选器排除项计数单列，不能冒充有逐股排除证据。 | 同一查询可复核；每次查询自动留存；重复保存不覆盖历史；空结果、截断显示、归档失败和来源缺失显式保留；租户/用户隔离；不访问生产数据。 | 部分完成：v2 快照记录基座股票逐股命中/排除/未评估；技术条件缺数据时 fail closed；请求级登录/归档隔离路由和最近归档列表 UI 已接线；跨账号 API 隔离已由 A/B 两用户路由测试通过。真实浏览器部署/会话接线和来源真实性仍未验收 |
| 2 | 日预测 API/UI 接线与 P3/C6 版本适配 | 先实现显式、版本化 adapter；暴露目标版本、锚点、cutoff、期限、预测/状态、来源和 run ID。不同锚点/日历/价格调整/标签状态契约必须拒绝隐式映射。把排名、情景和预测分开呈现。 | P3 `daily-close-target-v1` 与 F2 `close-session-return-v1` 的适配字段、状态映射、期限和分母逐项固定；无可信输出时 fail closed 并显示未确认。不得伪称 F2 是预测器。 | 部分完成：正式 API/UI、P3→F2 结构诊断、不可变账户归档、B0/B1 只读预览均已接入；新增 Kronos 服务端模型适配，加载时流式生成模型/Tokenizer 内容哈希，正式归档只接受服务端 predictor 与已准入日线，浏览器行情仍只用于未归档预览。Robyn 路由定向回归仍使用 fake predictor；另有实际固定 Kronos 权重的隔离合成路由 smoke 通过（加载 200、正式预测 201、评估 200，结果归档回读哈希一致），详见 `C6_DEVELOPMENT_VALIDATION_20261103.md`。新增 `kronos-mini` 固定模型/Tokenizer 哈希的本地目录加载入口，默认未设置环境变量时仍走旧 ModelScope 路径；部分配置/哈希不匹配失败关闭。`test_model_runtime.py` 12 passed；隔离禁网 Docker 走实际 `load_model_payload` + `run_kronos_daily_bars`，返回 200、archive-ready、三日输出。另有完整产品模板 Chromium smoke：实际页面 K 线按钮→Robyn K 线 handler→报价 UI→6 个 C6 handler，合成凭据只在页面内存，可信 resolver 缺失时正式路由按预期 fail closed。此 smoke 不是部署会话/真实证据接线验收。F2 仍是评估合同，不是预测器。 |
| 3 | 盘后价展示并隔离预测输入 | 展示已接收报价、来源、行情日期、接收时间与未知状态；预测服务只接受 cutoff 前可用输入。 | 价格只能作为展示；时间戳不得被倒填成预测时点。价格源/复权定义未冻结前不得作预测输入。 | 部分完成：报价卡片保留供应商声明的 source/quote_date 和带时区 UTC 服务端接收时间；明确显示盘后未核验、禁止作为预测输入。Chromium smoke 使用真实页面 K 线查看按钮与 Robyn K 线 handler，核对报价显示转义、预览请求剔除 quote/quote_updated_at、且报价不进入预测输入。该 UI/接口合同使用合成报价；缺经独立核验的盘后来源/市场时段证明，不能标记盘后价验收通过 |
| 4 | F3/F4 真实数据接入和点时证据 | 在现有流式校验器基础上接入明示来源的历史 PIT 股票池/完整成员与排除、行情、公司行动、停复牌/退市、交易日历、特征可用时间和成熟标签；数据清单、转换和结果均可哈希复核，流式/分块读取大文件。 | 每份数据均有来源、使用许可/授权、时间范围、完整分母和可用时间；保留缺失/迟到/退市/未成熟状态；真实数据源无法核验则停止该数据的验收。 | 部分完成：新增 JSONL 流式校验、正式日线准入门、SQLite 只读精确区间读取器，以及固定哈希 DuckDB 只读审计/分批读取器。候选库 7 表结构已检、暂停交易行可保留；`bars` 的 14,496,343 行已做完整键唯一性核对且无重复，但源真实性/许可、完整 PIT 成员历史、公司行动知识时间和特征可用时间仍未证明，来源不准入，F3/F4 数据验收未完成 |
| 5 | 同期预测归档与真实前瞻效果确认 | 建立每日不可变 Lumo forecast/candidate 快照及标签对账；冻结 1/2/3 交易日 horizon、样本、确认区间、指标、基线和统计方案；按日配对评估并保存原始分母、结果与哈希。 | 同期预测不能用今天重算替代；有 PIT 股票池和授权数据；完成至少 252 个交易所交易日确认期、成熟标签与预注册统计门槛。此前 Qlib 回放仅作探索，不计作该确认期。 | 部分完成：不可变存储库增加读回哈希校验；显示用 B0/B1 只读预览、正式归档 API/UI 和 Kronos 三期限快照适配已实现。新增实际固定模型+账户归档的合成路由 smoke 通过，但数据与来源证据均为测试注入；F4 指标重算器强制输出 exploratory/not_confirmed/not_accepted。可信证据 resolver 未配置时 fail closed；没有同期历史预测、准入市场源或成熟标签，故未产生真实效果结论，252 交易日确认期尚未开始 | 

## 依赖图与执行约束

```text
1 候选快照 ─┐
2 版本适配/API/UI ─┼─> 5 同期归档与效果确认
3 盘后价展示/输入隔离 ─┤
4 PIT 数据接入/完整性证据 ─┘
```

- 先冻结接口/字段，再分阶段改代码；不同时改动 P3 原有预测目标或标签语义。
- 阶段 1–3 可先用确定性本地 fixture 做合同与交互验收；fixture 不能证明真实行情正确或预测有效。
- 阶段 4 只读用户提供或许可明确的本地数据；任何获取/复制操作都要记录来源、许可、时间范围、行数和 SHA-256。大文件用流式解析或分块索引，不整批载入内存。
- 阶段 5 的 252 日门槛不能靠合成数据或缩短期限满足。若必要历史快照不存在，结论永久标记“无法回溯为同期预测”，从新归档的首日开始前瞻计时。
- 现有 paper account/orders 能力不在本计划接线范围；当前 C6 页面不得出现买卖信号、订单、持仓执行或组合配置入口。

## 交付/验收记录要求

每项完成后更新本表状态并记录：源码文件及前后 SHA-256、明确的范围差异、测试命令与完整分母/跳过原因、独立审查结果、使用数据的来源/许可/时间范围/哈希、残余限制。旧失败记录不覆盖。最终状态逐项标注 `accepted`、`blocked_external_evidence` 或 `not_started`；不以口头汇报替代源码与原始证据。

## 当前需要的外部材料

F4/F5 的真实效果结论仍需：授权的点时股票池全集及成员/排除历史、同期归档的 Lumo 预测与输入版本/时间、逐日行情与公司行动/停复牌/退市、权威交易日历、特征发布时间/接收时间、标签成熟数据和可审计的使用许可。仅公开价格 CSV 或今天生成的回放结果不满足这些条件。

## 阶段 1 实施记录 — 2026-11-03

开发版新增 `C6CandidateSnapshotService`，将一次已完成筛选查询的请求、完整命中成员（服务端在显示截断前复制）、显示/匹配/基础池计数和筛选元数据保存为独立 JSON 快照；每次保存生成新的 UUID，不覆盖既有查询，单文件上限 16 MiB、成员上限 10,000。临时文件写入后原子替换；读取和列表均验证快照 SHA-256，损坏文件 fail closed。该哈希只保证保存后的内容完整性；`provenance_status` 明确为 `caller_declared_unverified`，不伪装来源真实性。存储位于应用用户数据根下的 `data/c6_candidate_snapshots/`，不修改现有自选股列表。空查询结果也会保存为 0/0/0 分母。

新增 API：

- `POST /api/c6/candidate-snapshots` 保存已完成的候选查询。
- `GET /api/c6/candidate-snapshots` 列出最近快照。
- `GET /api/c6/candidate-snapshots/:query_id` 读取并核验一个快照。

定向验证：服务/HTTP/筛选器测试合计 **32 passed, 0 failed**（包含 `test_screener_query_persists_complete_matches_before_display_limit`：服务端在 `limit=10` 时保存完整 42 条命中，响应只返回 10 条且不泄漏私有成员列表）；`tests/test_c6_candidate_pool_ui.cjs` **2 scenarios passed**（自动传递归档意图并显示完整分母、归档失败明确不报成功）；快照服务单独覆盖 7 个测试；`py_compile` 成功。更早的一次隔离 handler 冒烟曾返回 POST 201、GET 200 且哈希一致、LIST 200/1 条；该冒烟首次因缺少 `PYTHONPATH=E:\lumo-trade` 未能导入项目，随后修正环境变量通过。导入 Robyn 模块时可见已有 sentiment-cache SQLite 初始化日志；未启动 Robyn 服务、未调用外部行情/新闻请求、未执行数据库业务查询。

阶段 1 当前限制：桌面筛选查询会要求 `/api/screener/run` 服务端在显示截断前保存完整命中集合；结果以 `complete_screener_matches` 标明，不把全市场基数中未命中成员伪造成逐股排除记录。查询中的来源时间/点时股票池真实性仍未核验，因此不是 F3 所需权威 PIT universe 证据。已补充 Chromium 完整产品模板的合成浏览器验收，并覆盖 C6 候选归档 UI；这些检查使用测试身份与 Robyn TestClient，不等于部署环境的真实浏览器会话验收。服务使用现有 `user_root()`/账户代理路径；静态检索没有发现 Robyn 请求入口建立 `user_scope()` 的代码，因此多用户/租户隔离目前**不能宣称已验收**。上线前需有可信请求身份到用户数据根的连接，或明确产品仍为单机单用户。

本轮源码 SHA-256（无 `.git` 元数据，按文件核验）：

| 文件 | SHA-256 |
|---|---|
| `webui/services/c6_candidate_snapshot_service.py` | `7823C5006AED643B77A0FCF43113EFFFF9C0498998989BBBACCDD3DEC0BB73F2` |
| `webui/services/stock_screener_service.py` | `98405FD2C365C40A1FEDD4B0D2D0BCBBD84DCE4BC4EC0B3EDC7665B25B44CDD6` |
| `webui/core.py` | `336328249BB7FB63A7CA51ABFF37E0E3F2EED173BFA2E4AC5E6AE604491463C5` |
| `webui/robyn_app.py` | `2B8E66BA8A7574810E712838A943ACB240B4B2E16ED9449CDB398F81236EA0B5` |
| `webui/static/lumo_c6_candidate_pool.js` | `918E29BA33D8DD858E8E85DF774AF89550B1407675A872AA88BA490A96FBC5E6` |
| `webui/templates/desktop.html` | `C4AB9E3898B3BB62AB0C959AC0B31B5AA506266BF515CFF6ED832C27AC9BA4F9` |
| `tests/test_c6_candidate_snapshot_service.py` | `EAC2CBC9D2E207F802EFD136C18ABF2644EAEFA795363DA847149C0567474EB5` |
| `tests/test_stock_screener_service.py` | `657DF82A9A84FE5AA5C64898865E7D0F57F757F2CBCA90D71D2AE6B3D1016061` |
| `tests/test_robyn_app.py` | `0DB81EF0EBA695332D543FBB167B47AEA27011155DF8763A85DCF38E63069CE4` |
| `tests/test_c6_candidate_pool_ui.cjs` | `95BA2EF3F00139A232DF232276A87F489FED9F9D8DC065B9732C8898F2AB9FED` |
| `webui/templates/stock_analysis_home.html` | `05D9F622D6B3D47C55E8621A416CE5A906094D1C5D334B5CC7BA73A480C53B8C` |
| `webui/static/lumo_c6_quote_snapshot.js` | `469D1797061348757EBCD26D1EA964C5522E9EAACED010DBE1129D5430BE1DDE` |
| `tests/test_c6_quote_snapshot_ui.cjs` | `0F93E919F7C19A29149A0099B4046806653013D954A057103CB725FE8F521432` |

## 阶段 3 实施记录 — 2026-11-03

个股 K 线面板增加独立“最新报价快照”展示卡片。卡片只读取 `/api/stock-kline` 已返回的 `quote`、`quote_date`、`source` 和本机 `quote_updated_at`，不触发额外行情请求；无有效报价时隐藏。文案明确“交易时段及盘后属性未独立核验”，并说明该报价不得作为预测锚点、特征、训练输入或历史标签。展示 helper 不改写 K 线、forecast scenario 或输入 payload；来源字符串转义后再写入页面。

定向验证：`tests/test_c6_quote_snapshot_ui.cjs` **2 scenarios passed**（报价显示/转义/输入不变、无报价隐藏）；阶段 1 的服务/HTTP/筛选器 32/32 与保存 UI 2/2 复测通过；Python 编译检查通过。当前行情接口没有供应商会话类型/盘后资格证明，所以这只是带未知状态标签的最新快照展示，**不代表已接入或验收盘后行情源**，不支持将该价格用于预测。

## 阶段 4 工程准备增量 — 2026-11-03

`research/c6_prospective_forecast_contract.py` 增加 `validate_rows_jsonl(manifest, lines)`：逐行解析 JSONL 并复用现有逐行/分母验证，不构造完整行列表；流式输入要求按 `(security_id, prediction_session, horizon_sessions)` 严格升序，以便增量计算与旧序列入口一致的规范 `rows_sha256`。校验器仅保留轻量 slot key 集合用于查重和完整分母，所以内存仍为 O(请求 slot 数) 加 manifest；这不是常量内存，也未声称历史行情读取已流式化。畸形行报稳定错误代码，输入顺序不符合合同则拒绝。

定向验证：`tests/test_c6_prospective_forecast_contract.py` **27 passed, 0 failed**，覆盖流式/内存行摘要哈希一致、乱序拒绝和 JSONL 坏行行号；实际流式接口不读取生产数据、不访问外部行情、不启动服务或 Qlib。第一轮为 26 passed/1 failed：测试把空对象当作有效前序 JSONL 行，实际合同校验正确地先拒绝了字段不全；只修正测试夹具为有效行后，第二轮 27/27 通过，第一轮记录保留。真实 PIT 股票池、日历/复权/特征可用时间证据仍缺，因此阶段 4 仍未验收。

本增量 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `research/c6_prospective_forecast_contract.py` | `8698AC5B055129822AC996CA45EF75E3F3C198E5C05A694FA05DD71FEADAC725` |
| `tests/test_c6_prospective_forecast_contract.py` | `D76F1B503C292C9B5EBA32236392813819E1ABFF1CCEE383D256FDF34D207630` |

## 阶段 2 契约边界增量 — 2026-11-03

新增 `research/c6_p3_adapter.py`，只生成 P3 `daily-close-target-v1` 与 F2 `close-session-return-v1` 的结构兼容诊断：核对目标公式、期限、价格基础、复权定义哈希、日历引用/哈希、预测时点和特征可用时间证据。输出明确区分 `structurally_compatible` 与 `evidence_status`；即使结构字段相符，也固定返回 `evidence_status=not_confirmed`、`evaluation_status=not_run`，并声明不会生成 F2 标签行或预测质量结论。原因是目前无证据签名/可信请求身份机制，字段和哈希只证明自报内容一致，不能证明来源真实。

定向测试：adapter 5 项、P3 归档 4 项和 F2 流式合同 27 项组合 **36 passed, 0 failed**。Adapter 初次两轮各 4 passed/1 failed：第一轮测试对“日历哈希不相等且引用对象也不相等”的预期与实际输入不一致；第二轮进一步发现实现仅在哈希相等时比较引用的条件缺陷。已修正为独立比较引用并通过第三轮及组合测试；两轮失败均保留。该模块当前尚未挂入 API/UI，所以第 2 项仍未验收。

本增量 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `research/c6_p3_adapter.py` | `D333D28D717138517CD1A658CD1187DC426F17FC38EB504429691B8A5411ADE0` |
| `tests/test_c6_p3_adapter.py` | `693199F3C68080602D4BFFB75CC80BE89F7C1B6EF930B5B6ED53011E22756458` |

## 阶段 5 归档完整性增量 — 2026-11-03

`data_store/daily_forecast_repo.py` 现在在读取 P3 日预测快照时重算稳定身份哈希并核对 forecast ID，同时要求 append-only 事件流中存在且仅存在一个 `forecast_created` 事件，并验证其快照哈希。状态/标签 JSONL 读取逐行验证所属 forecast ID、唯一事件 ID 和事件/标签内容哈希；损坏或篡改的记录 fail closed，不继续参与后续写入/复核。内容哈希用于检测意外损坏和未同步篡改，不构成来源真实性或有密钥认证。

定向验证：`tests/test_daily_forecast_repo.py` 与 F2 合同流式测试合并运行 **31 passed, 0 failed**。覆盖快照及创建事件读回、快照内容篡改、状态事件篡改、成熟标签篡改、流式分母/哈希等。仍缺每日预测 API/UI、请求级身份/隔离、权威来源与真实前瞻标签，因此阶段 5 未验收。

本增量 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `data_store/daily_forecast_repo.py` | `4143C2A0017FB62C331485EF5FB26152B6E7B7EEDBA4D03366C7731CA1886B46` |
| `tests/test_daily_forecast_repo.py` | `E7DB669904CE4E0756E3C2E7E64BECC79F0EA2AB3508DA88CA5DC3546D21DEC1` |
| `research/c6_prospective_forecast_contract.py` | `8698AC5B055129822AC996CA45EF75E3F3C198E5C05A694FA05DD71FEADAC725` |
| `tests/test_c6_prospective_forecast_contract.py` | `D76F1B503C292C9B5EBA32236392813819E1ABFF1CCEE383D256FDF34D207630` |

## 阶段 2 页面预览增量 — 2026-11-03

新增 `/api/daily-forecast/preview` 与个股页 B0/B1 预览控件。页面只把已经载入的日线 payload 发给本地预览路由；服务最多接受 500 根日线及 2 MiB 请求，排除上海时区当天/未来日期，至少要求 21 根已完成日线，并拒绝分钟线或 OHLC 不一致输入。服务只构造确定性基准，不再抓取行情、不写预测仓库。所有响应均带 `status=not_confirmed`、`persisted=false`、输入 SHA-256、P3/F2 版本兼容诊断和未核验原因；页面明确来源、复权口径、日历与效果未核验。它用于验证页面/API/基准计算接线，不是可信行情、正式预测归档或效果结论。

前端上下文变化会使在途请求失效并清空旧结果；请求失败会保留错误提示。结果使用 `textContent` 渲染。测试没有启用生产服务、外部行情请求或真实数据读取。

定向验收：

- `node tests/test_c6_daily_forecast_ui.cjs`：**4 scenarios passed**，覆盖请求/结果渲染、无效周期禁用、HTTP 错误提示保留、上下文切换后不显示陈旧响应。
- `python -m pytest -q tests/test_robyn_app.py -k 'daily_forecast_preview or stock_analysis_page_exposes_read_only_daily_forecast_preview'`：**3 passed, 25 deselected**。
- `python -m pytest -q tests/test_daily_forecast_preview_service.py tests/test_c6_p3_adapter.py tests/test_daily_forecast_repo.py tests/test_c6_prospective_forecast_contract.py`：**42 passed, 0 failed**。新增断言确保缓存/新鲜度状态改变时输入 SHA-256 改变，且 stale 标志进入未确认原因。

实现和测试文件 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `webui/services/daily_forecast_preview_service.py` | `3BB6E70F7DD05A8B68AF8209D427D164DA02152C138E11609F9DCE6372E560F2` |
| `webui/robyn_app.py` | `46BA8945E9E14A2DEB93752C5A2F3D23E40D17F246043A6FB07222547EDE795B` |
| `webui/templates/stock_analysis_home.html` | `9F239A04C9682A18B20980B6BACBD7F1BEFF52FDC89F1D285EDA61A077ED5B82` |
| `webui/static/lumo_c6_daily_forecast.js` | `DD842A08AD9963F39E61D162B71FA07B547055BC6C21D6A9E684FB7684B14A44` |
| `tests/test_daily_forecast_preview_service.py` | `25EFD47496BD8F338EF70837D472939AC9CFFA7B33D977C7B55CEEADD011DDF5` |
| `tests/test_c6_daily_forecast_ui.cjs` | `FE41B2F34C8CA224367448F54CED9E328409A01E6DDB283D49B85784C5C656F1` |
| `tests/test_robyn_app.py` | `B945A47F6BD0CC632A659379BD0A30852851DA9B1516749F6554422E148E8053` |

范围仍未验收为真实预测：请求级认证、服务端可信行情读取器、价格调整/日历/特征可用时间证据、正式归档、F2 完整数据集构造和浏览器实机验收均未完成。本预览不得用于交易、模型训练或效果评估。

## 阶段 2/4 正式输入准入门增量 — 2026-11-03

新增纯函数 `research/c6_daily_input_admission.py`。它要求服务端已解析的输入、数据源合同和证据，检查 OHLCV 完整/非临时/非过期状态、来源合同版本/能力/许可/复权与有效时间窗、系统接收时间不晚于决策 cutoff、事件日期不晚于 cutoff、交易日历会话和哈希一致、特征可用时点不晚于 cutoff，并要求来源证据签名与请求身份上下文已由可信层验证。结果即使 admitted 也只表示输入可用于正式预测计算，`forecast_accuracy_confirmed` 仍固定为 false。

本门当前尚未连接 HTTP 路由或读取数据库。调用者不得把请求体里的声明直接传入作为可信 source contract/evidence；必须从服务端受控存储/验证器解析。开发版现有 Sina/Eastmoney/efinance 日线合同记录仍是 `partial/unverified`，因此当前实际源不会被准入。

定向验收：`tests/test_c6_daily_input_admission.py`、P3/F2 crosswalk 与预览服务组合 **19 passed, 0 failed**；覆盖有效证据仅达 input-ready 不达准确率确认、缺合同/未授权、复权不匹配、接收或特征晚于 cutoff、日历篡改/会话不符、身份/签名缺失、合同过期。仅使用隔离内存 fixture，不连接数据库、不抓取行情、不启动服务。

| 文件 | SHA-256 |
|---|---|
| `research/c6_daily_input_admission.py` | `E966060402C577A5D21347A61053AFD688129CFD52CE2D3F3ED6138960C67402` |
| `tests/test_c6_daily_input_admission.py` | `959613E211849B6722B4B5A4B79AFF715CDA42A1B05ED764FA43F541DAF32A7A` |

## 阶段 1 完整候选决策分母增量 — 2026-11-03

候选快照 schema 升为 v2，逐股 disposition 明确为 `included`、`excluded` 或 `not_evaluated`，并分别记录完整分母计数。筛选服务归档的是本次服务端接收并规范化的基座股票集合，不声称它等于权威全市场股票池；每个排除项保留首个未通过筛选阶段的原因码。技术/量化评估超过候选上限的成员记作 `not_evaluated/technical_evaluation_cap`；缺少 K 线读取器时，激活的技术/量化条件不再被跳过后误报为命中，而将成员记作 `not_evaluated/technical_data_unavailable`。API 快照元数据标注 `complete_base_universe_decisions` 并检查成员数与基座数一致。

定向验收：候选快照服务 + 选股服务 **33 passed, 0 failed**；Robyn 候选快照 HTTP 定向及相关服务用例 **11 passed, 50 deselected**。完整 `test_robyn_app.py` 回归进程持续运行且未得到 pytest 总结，本次不把它计为通过；过程中发现重复启动的同一整组回归，已停止较早的重复进程。测试只使用注入数据和临时目录，没有读应用行情数据库或启动常驻服务。

本增量文件哈希：

| 文件 | SHA-256 |
|---|---|
| `webui/services/c6_candidate_snapshot_service.py` | `F973860317BCC262290FD2E6CBF3B88A3C85A69327E4AF998D5CE6008AADA607` |
| `webui/services/stock_screener_service.py` | `636880B86BCB79F83CC8A290A874635F3E654BF2669785F74401810D5DD3ACC2` |
| `webui/robyn_app.py` | `E5F42977C3C10171DFA37E8692A46B2A2FEAAE128C88EF2FFF815C4A16230236` |
| `tests/test_c6_candidate_snapshot_service.py` | `C5DFB9E7AA2E4AD52F69F7A3C7D9092F48EF84BDD73903323CA010BF5A73A602` |
| `tests/test_stock_screener_service.py` | `DF633D578FF40F19772C17BA53D3B7DC8DF20DFAC5BC5A2BC5941C34038C413C` |
| `tests/test_robyn_app.py` | `B010D4D3021DF5C75798E80F6C3BD9DB98A11A7E7ACBC28C3F7A269DA67B9239` |

## 阶段 2 请求身份解析器基础 — 2026-11-03

新增 `webui/services/c6_request_auth.py`：仅从唯一的 Robyn `Authorization: Bearer …` 请求头向本地 `AuthService.user_for_token` 解析会话身份，再通过 `user_scope` 绑定账号数据根；缺失、重复、逗号合并、格式错误、无效/过期令牌均失败关闭。用户 ID 不从 body/query/自定义 header 接受。该模块当前**尚未接入任何 C6 Robyn 路由**，也没有登录、bootstrap、退出或浏览器会话流程，因此不是已完成的用户认证功能。

定向验收：`tests/test_c6_request_auth.py` **4 passed, 0 failed**，覆盖 header 歧义、无效会话、请求作用域复位，并以隔离临时账户库验证真实 `AuthService` 注册/会话解析/退出后失效。未访问开发版或用户账户数据库。

| 文件 | SHA-256 |
|---|---|
| `webui/services/c6_request_auth.py` | `F2CD55B6E4F170E13DFAC3493E6C77DF0964DDB85BD9744807672F99297BE985` |
| `tests/test_c6_request_auth.py` | `F1FAF88A93DDB5BBDFC359029030A0F7C9AC8DCB4167BE837F09EA73A13C5B7E` |

## 阶段 2 C6 路由认证接线增量 — 2026-11-03

Robyn 新增 `/api/c6/auth/login`、`/api/c6/auth/me`、`/api/c6/auth/logout`。登录成功返回 bearer token 并设置 `Cache-Control: no-store`；退出使会话失效。候选快照保存/列表/读取路由和选股结果的自动快照归档现在必须提供有效 Bearer 会话，并在调用 account service proxy 时绑定 `user_scope`。无/重复/畸形/失效会话返回 401。新增 `scripts/c6_auth_admin.py`，以 getpass 交互创建账户，不把密码放在命令行参数；本轮仅编译该脚本，没有创建真实用户。

定向验收：认证 helper + Robyn 登录/me/退出/未认证拒绝/快照归档隔离 **7 passed, 27 deselected**；账户创建脚本 `py_compile` 成功。全部使用假的 Robyn AuthService 或临时隔离账户库；未创建开发账户、未访问行情/生产数据库，也未启动常驻服务。

当前重要缺口：候选池浏览器页面还未实现登录控件或安全会话持有/请求注入，故被保护的自动快照功能目前从页面调用会返回 401；这只是 API 身份边界已接线，不能宣称产品 UI 登录已完成。Bearer token 由登录 API JSON 返回，页面侧存储方案仍待实现和审查。

| 文件 | SHA-256 |
|---|---|
| `webui/services/c6_request_auth.py` | `01091D9669449BBD5BEFCD77471B31E3195D73C8D6FF452B2E3BAA44D15DC4DD` |
| `webui/robyn_app.py` | `FD3EA9A4C7422BEC745034E021BAABB8876FBAE7914EF94C97BC56886F58DCD6` |
| `tests/test_c6_request_auth.py` | `F1FAF88A93DDB5BBDFC359029030A0F7C9AC8DCB4167BE837F09EA73A13C5B7E` |
| `tests/test_robyn_app.py` | `6B558FDCF137F2BCFA174718594BA29A3D887C3747DE5E03B8788040352D23EE` |
| `scripts/c6_auth_admin.py` | `8C8311D97AF38B6175047D38BCB51C863CE486BC47812F9E61F9A6D717F66DD8` |

## 阶段 2/4 只读本地行情读取增量 — 2026-11-03

新增 `data_store/daily_forecast_input_reader.py`，由调用者显式传入 SQLite 连接，只执行 `SELECT`/schema 元数据查询；不自行打开应用数据库、不触发迁移、不联网、不返回行，除非精确区间、来源合同、观察行哈希、获取 attempt 分母及准入证据全部通过。明确区分 `market_data_observation.source_contract_version=daily-ohlcv-v1`（存储字段格式版本）和 `data_source_contract.contract_version`（供应商/许可审核版本），不再把两者错误地当作同一版本。合同表加 `valid_until`（schema v31）以支持准入时点合同有效期检查；未执行任何真实数据库迁移。

定向验收：读取器、输入准入门和既有来源合同测试 **21 passed, 0 failed**。覆盖有效内存库读取且 `total_changes` 不变、缺失/篡改/分母不一致时 fail closed 并隐藏行、未来 cutoff 拒绝、v30→v31 只加有效期列、已过期 source contract 拒绝。首轮 **9 passed、5 failed、4 errors**，原因是新迁移 tuple 的空 SQL 字符串写成了多余引号，导致隔离 fixture 迁移报 SQL 语法错误；修正后复跑并加入迁移/过期合同测试。失败轮次保留，真实开发/用户 DB 未打开或迁移。

兼容回归：包含读取器、准入门、来源合同、P3 预览、crosswalk、归档和 F2 JSONL 合同共 **63 passed, 0 failed**；Robyn 定向 HTTP/页面 **3 passed, 25 deselected**；Node UI **4 scenarios passed**。

| 文件 | SHA-256 |
|---|---|
| `data_store/schema.py` | `5B2D75C9B403277E3A8B2B8582EAF12CBCF437C41120DFED6792BDC9F5A878E9` |
| `data_store/source_contract_repo.py` | `550575B5679F7FADD71DA129DB2B2119CE269032EFF707F41CF6475C954B605A` |
| `data_store/daily_forecast_input_reader.py` | `77EAE1B5789E0B153DFD1EBFE93628784A0159B5FA0C83A5E331313321CEEC1B` |
| `research/c6_daily_input_admission.py` | `80D57773629991DF54DE694709E365523CC833DC45B276F4EA157805A1A7279A` |
| `tests/test_daily_forecast_input_reader.py` | `CC3826239BDD24B0EA7DFF84700D5C83939C577B4D6261932AFFB7DC5A9FD08C` |
| `tests/test_c6_daily_input_admission.py` | `FC7D661CB75941F7AA7D1745999560B730B8E1C9F3D86D7AFBE183B2961C174B` |
| `tests/test_multi_day_decision_repo.py` | `3D7CBBAF1869CFC9D4BCEC1E370F0FBEA3DFE7F772AB044AFA3CBD08B817045C` |

## 阶段 2 候选池登录 UI 接线增量 — 2026-11-03

候选池页面新增登录/退出交互：登录通过 `/api/c6/auth/login` 取得令牌；密码在成功后清空；访问令牌只保存在页面 JavaScript 内存，不写入 localStorage/sessionStorage；仅在用户登录时向筛选归档请求加 Bearer 头并请求自动归档，未登录仍允许筛选但不归档；退出时清空页面令牌并调用 logout。页面状态明确区分“只筛选”和“归档成功/归档失败”。这完成的是候选查询归档 UI 的认证接线，不代表正式日预测 UI、可信行情、点时数据或租户隔离已完整验收。

定向验证：`tests/test_c6_candidate_pool_ui.cjs` **3 scenarios passed**（登录清空密码、令牌仅用于归档请求、成功归档/归档失败/退出后不归档）；`tests/test_c6_request_auth.py` **4 passed**；Robyn 登录/me/退出及未认证快照拒绝 **2 passed, 28 deselected**；认证脚本与路由 `py_compile` 成功。以上使用测试夹具和隔离临时认证库；没有创建真实账户、运行常驻服务或访问生产数据。

| 文件 | SHA-256 |
|---|---|
| `webui/templates/desktop.html` | `0523C2572304A3984DC46CBE963A3C3895A5DFB22B30BDE3DDE02ADDC761CB51` |
| `webui/static/lumo_c6_candidate_pool.js` | `E30FAB6DF0891172145FF835DAD54F3FF853785CA002B4495AD6A7FE655EF2A0` |
| `tests/test_c6_candidate_pool_ui.cjs` | `393779F7C98BECB7EBF95507BDE0E4D7F7C3C1FA13DA5D050B960EBBA69517CE` |
| `webui/services/c6_request_auth.py` | `01091D9669449BBD5BEFCD77471B31E3195D73C8D6FF452B2E3BAA44D15DC4DD` |
| `webui/robyn_app.py` | `FD3EA9A4C7422BEC745034E021BAABB8876FBAE7914EF94C97BC56886F58DCD6` |
| `scripts/c6_auth_admin.py` | `8C8311D97AF38B6175047D38BCB51C863CE486BC47812F9E61F9A6D717F66DD8` |
| `tests/test_robyn_app.py` | `6B558FDCF137F2BCFA174718594BA29A3D887C3747DE5E03B8788040352D23EE` |

## 阶段 2 P3/F2 目标合同结构诊断增量 — 2026-11-03

新增 `assess_target_contract_compatibility`，直接比较 P3 与代码中冻结的 F2 目标合同版本、目标公式和期限集合；它不接收或伪造 F2 数据集 manifest。只要结构相符，输出 `structurally_compatible=true`；证据状态仍固定为 `not_confirmed`，原因明确要求日历、复权、来源和 cutoff 证据。原有完整 crosswalk 仍负责真实 manifest/evidence 对齐。`/api/daily-forecast/preview` 现在返回独立 `target_contract_compatibility` 对象，页面显示 `daily-close-target-v1 → close-session-return-v1` 结构兼容状态，同时继续标明来源、复权、日历、效果未确认且未归档。

定向验证：Adapter + preview service + input-admission 相关 Python 用例 **22 passed, 0 failed**；日预测 UI **4 scenarios passed**；Robyn preview/page 路由 **3 passed, 27 deselected**；两处修改的 Python 模块 `py_compile` 成功。首次编译命令因命令拼接多写了一个 `-m python` 而未执行；修正命令后成功。未调用行情服务、数据库或生产服务。

| 文件 | SHA-256 |
|---|---|
| `research/c6_p3_adapter.py` | `86CF666AC57EBF3D365E9F58ECB9EC4E331B5592710187F25B78FCBFE71C4D1E` |
| `webui/services/daily_forecast_preview_service.py` | `393D0C8C36BC7C72EE975C13CCAF46CC3DD5CF8E22DAE78E66EF211079C308AE` |
| `webui/static/lumo_c6_daily_forecast.js` | `60B8C6987EE6FA6AA8F5D94F70EE2A5E9BE25502E178911FD5FF885F0B9948F4` |
| `tests/test_c6_p3_adapter.py` | `D91CF0EA5D6C9D00A189268A1FAC7C643A8CF5DF425713335E7918F4FB1950ED` |
| `tests/test_daily_forecast_preview_service.py` | `0B571FFC7291766298A19D785893D231E3034E80993C83A626FC1342EA5608B5` |
| `tests/test_c6_daily_forecast_ui.cjs` | `D776EF57708AE99BD06E8BEDD2CC2C7B8FA92F5A8A89502DC61551A71512C741` |

## 阶段 1 历史候选归档浏览 UI 增量 — 2026-11-03

登录后可查看当前账户最近 20 条候选归档；页面用 `textContent` 显示保存时间、来源、完整分母四类计数、query ID 和 `provenance_status`，不会把 caller-declared 来源描述成核验通过。请求携带当前页面内存中的 Bearer token；退出会清空归档列表。接口沿用既有用户作用域，不接受请求参数选择其他账户。当前只展示列表摘要；完整逐股成员仍可由受保护的快照读取 API 获取，跨账户 API 端到端隔离已由两用户 Robyn 路由测试验证（A 用户保存的快照对 B 用户列表不可见且读取返回 404）。

定向验证：`tests/test_c6_candidate_pool_ui.cjs` **4 scenarios passed**；候选快照服务、认证 helper 与候选归档/认证 Robyn 路由 **9 passed, 32 deselected**。没有启动常驻服务、访问真实行情数据库或创建真实账户。

| 文件 | SHA-256 |
|---|---|
| `webui/templates/desktop.html` | `E4F9272B02BD1DE401DF308C2E0E78C26789D6B77ABE06B7E5AFBE11D81C3877` |
| `webui/static/lumo_c6_candidate_pool.js` | `5CF179338D2484CCFC94EA2228BFDFA98E4FBA9E44B2C0647C42C9E4C90A2C5F` |
| `tests/test_c6_candidate_pool_ui.cjs` | `0CE167EE0F9F28D85C2354A2510D363979B9CF5EFBFAFE68AFC0172D0E6D7317` |

## 阶段 1 跨账号 API 隔离端到端验证 — 2026-11-03

新增 Robyn 集成测试：用户 A 通过认证保存一条候选快照；用户 A 的列表包含该 query ID，用户 B 的列表为空，用户 B 按 A 的 query ID 读取得到 404。测试使用临时 `KRONOS_USER_DIR` 和假会话，不读开发账户库或生产库。它证明路由到账号存储代理的隔离合同，不证明真实浏览器部署环境配置已验收。

定向验证：`tests/test_robyn_app.py -k test_c6_candidate_snapshot_routes_isolate_accounts` **1 passed, 30 deselected**。

| 文件 | SHA-256 |
|---|---|
| `tests/test_robyn_app.py` | `B166A13D590CD559C4DCD68A6B61EBCB28A86519B287704B1253C3769F9C60E9` |
| `webui/templates/desktop.html` | `E4F9272B02BD1DE401DF308C2E0E78C26789D6B77ABE06B7E5AFBE11D81C3877` |
| `webui/static/lumo_c6_candidate_pool.js` | `5CF179338D2484CCFC94EA2228BFDFA98E4FBA9E44B2C0647C42C9E4C90A2C5F` |
| `tests/test_c6_candidate_pool_ui.cjs` | `0CE167EE0F9F28D85C2354A2510D363979B9CF5EFBFAFE68AFC0172D0E6D7317` |

### 阶段 1 组合回归补充

候选快照服务、C6 请求认证、候选快照 Robyn 路由（含两账号隔离）组合回归：**10 passed, 32 deselected**。Node 候选池登录/列表/归档/退出 UI：**4 scenarios passed**。

## 阶段 2/5 正式日预测 API/UI 合成接线增量 — 2026-11-03

新增 `POST /api/daily-forecast/run` 和 `webui/services/daily_forecast_application_service.py`。客户端只提交股票代码、历史区间和 B0/B1 模型选择；不得提交行情行、来源合同、身份/签名声明或目标日历。路由要求 Bearer 身份，服务从请求上下文取得 user ID 并传给可信 evidence resolver；获准输入必须通过本地只读行情读取器和准入门，目标日历须含完整有序 session 日期、哈希与证据引用，且预测目标为锚点后前三个已验证交易日。通过后按账户保存不可变预测快照，并读回验证身份哈希；预测和结构合同兼容都不会被描述为准确率已验证。

**实质限制：** `_C6_DAILY_EVIDENCE_RESOLVER` 显式注入优先；未注入时 Linux 路由只在固定系统路径的 root-owned signer pin、Ed25519 公钥、签名包和签名文件全部存在时构造默认 resolver。当前开发环境没有这些获准证据文件，因此 API 仍返回 `503/not_confirmed`，在数据库连接和快照写入之前停止。resolver 的 Linux 权限、真实 OpenSSL 签名和管理员数据准入尚未在已配置的 Linux 服务环境完成验收；这次测试只证明签名包合同、准入拒绝和路由逻辑，不代表真实来源可预测、F3/F4 真实评估通过或浏览器实机验收。

定向验收：`tests/test_daily_forecast_application_service.py tests/test_daily_forecast_repo.py` **9 passed, 0 failed**；`tests/test_c6_f4_extended_p3_replay.py -k b1_replay_matches_daily_forecast_service` **1 passed, 3 deselected**；两个正式日预测 Robyn 路由用例 **2 passed, 31 deselected**；`node tests/test_c6_daily_forecast_ui.cjs` **6 scenarios passed**；相关 Python 模块 `py_compile` 成功。新增路由用例确认 resolver 仅收到服务端解析的 user ID/代码/日期区间，伪造的 body `user_id`、行情行与证据被忽略；在隔离临时账户 DB 中因精确持久化区间缺失返回 `409/not_confirmed`，没有写入快照。应用服务测试还覆盖无请求身份时不调用 resolver/数据库、resolver 获得可信 user ID、无 resolver 前不打开数据库，以及归档身份 hash 读回。初次在系统 Python 和 `.venv-webui` 下运行 pytest 因环境未安装 pytest 未执行；改用 `.venv-intraday` 的 pytest 后，初轮发现缺少 user_scope 的测试 fixture（1 failed），修正测试上下文后 9/9 通过。Robyn 定向测试通过时由 `.venv-intraday` pytest 加载 `.venv-webui/Lib/site-packages` 依赖；未启动常驻服务、未请求网络行情、未访问用户或生产账户数据库。

| 文件 | SHA-256 |
|---|---|
| `webui/services/daily_forecast_application_service.py` | `8fda7786dc4e76f04640114a09d07c5d81ab842ed79cec2863cea5cac3d8d20a` |
| `webui/robyn_app.py` | `913c0e25d8262bc0f6acfd8b85963cdf4f5cee7472e96ac30f30c47ae5f47a22` |
| `webui/templates/stock_analysis_home.html` | `fd6ecbbc0607834e9c88d447728e118df8c73d990c358182e8660e3ffec3cf3b` |
| `webui/static/lumo_c6_daily_forecast.js` | `c0c458a295352ce8f5fd96af40478cb2cbe316eac2e4ff19626e42bb1b69644a` |
| `analysis/daily_forecast_service.py` | `26bff9b5118f7d1113ed1cdf4f213af18722566caa405d273dc8b1ab62bc81bf` |
| `tests/test_daily_forecast_application_service.py` | `5f5f079962dae213f1b397187c18e6532ca2a48b3572920d4bc1a59b56cd71ff` |
| `tests/test_daily_forecast_repo.py` | `e7db669904ce4e0756e3c2e7e64becc79f0ea2ab3508da88ca5dc3546d21dec1` |
| `tests/test_c6_f4_extended_p3_replay.py` | `e0aa5e2181ecd0e58429a364a3a2bf32e48bafdf17bae0a15b4c1a935fb999b1` |
| `tests/test_robyn_app.py` | `226c8df51c63226868179123891f63b6777cca382d4746d8016723417a903e74` |

## F3 public dataset intake deep audit — 2026-11-03

Fetched `noblechang/a-share-data` release `FREE_DATA_v0` into the isolated research intake directory. The downloaded tar SHA-256 is `9e5d9d7386f695f5b255b4d44adb435aec410c5df4276f8db44be111deed0d35` (927,546,368 bytes); the release README describes use as learning/research and no SPDX/standard dataset license was found. Keep this archive in isolated research/test storage; do not register it as an approved product source.

A bounded DuckDB 2.0.0 scan (512 MiB memory cap, one thread) found 11,142 extracted Parquet files. The daily bars have 5,559 per-security files, of which 64 are empty; 5,495 securities have observations, totaling 14,496,343 rows across 4,064 sessions from 2010-01-04 through 2026-09-24. No duplicate `(code,date)` groups or non-trading-session bar dates were found. Three close rows are invalid/nonpositive. There are 16,195 rows with blank volume or amount: 16,194 are marked `tradestatus=0`, but one is marked `tradestatus=1`; preserve the latter as an incomplete/invalid row and do not silently repair it. OHLC ordering checks found no other errors in the scanned rows. Calendar, index, industry, and adjustment-factor table counts are recorded in the machine-readable audit.

**Decision:** this dataset can be used for isolated parser, streaming, data-shape, and missing-data robustness tests, with the source and all exclusions labeled. It does **not** close F3 source acceptance or F4 true-effect evaluation: daily PIT universe membership was not reconciled to exchange-primary records; complete corporate actions and source availability timestamps are not established; 64 empty security partitions and one incomplete tradestatus=1 bar remain; the archive has no contemporaneous Lumo forecasts or input-version records; and the dataset license is not standardized. It cannot satisfy the 252-trading-session prospective confirmation period. F4 true Lumo effect therefore remains `blocked_external_evidence`; no accuracy figure should be inferred from this package.

The detailed counts and exact scope are in the isolated file `C6_A_SHARE_DATA_DEEP_AUDIT_20261103.json` beside the archive extraction manifest. This audit is data qualification for internal research tests, not a test-run pass or product-source approval.

## F3 research-only Parquet audit tool — 2026-11-03

Added `research/c6_public_parquet_audit.py` as a repeatable offline structural audit utility. Before scanning, it verifies every extraction-manifest entry by relative safe path, file size, and SHA-256; rejects symlinks, duplicate/unlisted/missing Parquet paths, and denominator mismatch; then scans with an explicit bounded DuckDB memory limit and one thread. It reports empty partitions and malformed fields rather than silently filling or excluding them. The utility labels output `research_only_not_product_source_approval`; it cannot admit data into product services or claim prediction quality.

Focused tests: `python -m pytest -q tests/test_c6_public_parquet_audit.py` — **3 passed**. Cases cover retained empty partitions and incomplete rows, tampered/unlisted files, and malformed resource limits. DuckDB is optional and the test module skips when that research-only dependency is unavailable; it does not add DuckDB to product dependencies.

Reproducible audit run on the downloaded `FREE_DATA_v0` package verified all **11,142 / 11,142** files and **896,035,422** expanded bytes against the extraction manifest, then reproduced the full structural denominators at 512 MiB / one thread: daily bars 14,496,343 rows / 5,495 observed codes / 4,064 sessions; 64 empty per-security files; 3 blank close rows; 16,194 blank volume/amount rows marked non-trading and 1 such row marked trading; no duplicate `(code,date)` groups and no bar dates outside the supplied calendar. Machine result: `lab_tmp/portfolio_c6_20261031/public_data_intake/a_share_data_2026-11-03/C6_A_SHARE_DATA_REPRODUCIBLE_AUDIT_20261103.json`, SHA-256 `b2b4fc7bcd4d9d5a9db3e4b1de14dd543e1e05a39950dc6f841df7114856ea98`.

This completes a repeatable **research data integrity/shape audit**, not the signed Linux Docker/Qlib runtime test, F3 source acceptance, or F4 effect evaluation. The previously documented license, authoritative PIT universe, corporate-action and source-availability-time gaps remain. No production service, database, real provider, or trading path was used.

| File | SHA-256 |
|---|---|
| `research/c6_public_parquet_audit.py` | `A5972EED3AA03216B2B1DBA32AC971AF302AAF2FD4CA21110EF128781BB42169` |
| `tests/test_c6_public_parquet_audit.py` | `C6D91924ECD99F987ED7813AE93F81E9C7DFC50898ACD62F9A9C71AC5B889E31` |

## F3 Docker data-audit image preparation — 2026-11-03

Built an isolated, network-disabled Linux amd64 audit image from the locally cached digest-pinned Python 3.11.5 base and an official-PyPI DuckDB 2.0.0 Linux wheel whose SHA-256 is checked during the build. The image copies only the research audit module and a small entrypoint; at runtime it will need the extraction tree and manifest mounted read-only. Image: `lumo-c6-f3-parquet-audit:20261103-02`, local image ID `sha256:951514534326708404b509ae4b43308d211867745e5447e1950e36b8fca1edc7`, Linux amd64, 341,660,796 bytes. The first build attempt is preserved as a failure because pip rejected an incorrectly renamed wheel; the corrected offline build succeeded and imports DuckDB 2.0.0.

At the time of image preparation, the audit container had not yet been run on the downloaded data. The existing signed F3 Qlib approval bound a different synthetic-only command and was not reused; a new one-use approval was created for the exact audit runner, image ID, audit module/entrypoint/wheel hashes, archive/extraction-manifest hashes, read-only input mounts, resource caps, and unique run ID. The subsequent Docker audit and its limited scope are recorded in the next section. Image build details are recorded in the isolated `docker_audit_image/image-build-result.json`.

## F3 isolated Linux Docker Parquet audit — 2026-11-03

The read-only container audit completed successfully on run `f3-parquet-audit-20261103-02` after retaining the first failed attempt (`f3-parquet-audit-20261103-01`, whose 10 MiB file-size cap was too low for DuckDB spill). The successful run took 327.05 seconds. Container ID `aad6a4727f2c750710bf492a7ce3ea561f227e734fb98672dd6751b8bc062ab6`; pinned local image ID `sha256:951514534326708404b509ae4b43308d211867745e5447e1950e36b8fca1edc7`. Runtime used network none, read-only root and input mounts, UID/GID 65532:65532, all capabilities dropped, no-new-privileges, 2 CPU / 2 GiB memory and swap / 64 PIDs, 1 GiB tmpfs and per-file cap, and DuckDB at 512 MiB / one thread.

The container independently verified **11,142/11,142** extraction files and **896,035,422** expanded bytes against the signed-by-hash extraction manifest, then reproduced the host audit denominator: **14,496,343** daily-bar rows, **5,495** observed codes, **4,064** sessions; 64 empty security partitions; 3 blank close rows; 16,194 blank volume/amount rows marked non-trading and one marked trading; zero duplicate `(code,date)` groups and zero bars outside the supplied trading calendar. Full result: `lab_tmp/portfolio_c6_20261031/public_data_intake/a_share_data_2026-11-03/docker-runs/f3-parquet-audit-20261103-02/audit-result.json`, SHA-256 `2350382bef20cbbdfef7064ce7d8d324ec84f9437b1414295eecd999a145f3aaa`; container log SHA-256 `91c0d53cb3f83143dd396d328f844f73e4ce0c3016c569fea14c93380c0fb958`. The first run failure and second run receipt are preserved under the same isolated directory.

This passes the **isolated Docker data-integrity/reader-shape smoke** only. It is not a Qlib training run, not authoritative source/PIT acceptance, and not F4 Lumo-effect validation. Dataset license, authoritative point-in-time universe, complete corporate actions/availability timestamps, and contemporaneous Lumo forecasts remain open. No project service, provider, production database, or trading functionality was used.

For audit continuity, the WSL trusted signer pin was updated from the old user-key fingerprint `811c…` to the exact new public-key fingerprint the user supplied, `efbb…`; the previous root-owned 0444 pin was retained at `/etc/lumo-c6/approved-signer.sha256.backup-20261103`. The public-key fingerprint was checked; the private key was not read. External-state details are in isolated `trust-pin-rotation-record.json`.

## C6 current-source focused regression — 2026-11-03

Current development-source checks:

- Python product/research contracts: **89 passed, 1 skipped** across candidate snapshot, request auth, P3 adapter, daily input reader/admission, preview/application service, immutable forecast repository, prospective contract, forecast-quality evaluator, Parquet audit and F5 research-summary tests. The skip is the optional DuckDB test dependency in this Windows venv; the data audit itself was separately run in the isolated Linux Docker audit recorded above.
- F3 Linux-runner policy plus F4 P3 replay: first attempt **22 passed, 1 failed, 3 subtests passed**. The failure showed that `_trusted_pin_stat_valid` incorrectly depended on the Windows host exposing POSIX `os.getuid()`, even though it validates the supplied stat record and the runner separately refuses Docker execution on Windows.
- Minimal fix removed that host-capability check while retaining the required `st_uid == 0` and exact read-only `0444` mode. The Linux-only launcher guard remains unchanged. Re-run: **23 passed, 3 subtests passed**.
- Node UI contract scenarios: candidate archive **4**, daily forecast **6**, quote snapshot **2**; **12 scenarios passed** total. These are DOM/contract tests, not a real-browser visual acceptance.

Current SHA-256: `research/c6_f3_linux_docker_runner.py` = `7AE1E460F11D509987511F1FAB8D9AFF934C12802E394743BF72AEB128BF1C15`. The pre-edit hash was not captured before the one-line policy fix, so it is intentionally not reconstructed or claimed here. No live Docker runner, provider, production DB, or app service was invoked by these regression commands.

## Remaining objective gates

The source-code contracts now have focused regression evidence, but the five-capability goal is not fully accepted. A Linux root-pinned Ed25519 evidence resolver is implemented and connected; the formal route still fails closed because no approved signed source bundle is provisioned in this development environment. Activation still requires accepted data-use scope, source/runtime semantics, point-in-time calendar and availability evidence, and qualified input source. The downloaded public sample remains research-only and cannot be promoted into that resolver. The quote card still cannot verify that a quote is specifically post-close. F4 true Lumo performance remains `not_confirmed`; no contemporaneous Lumo prediction archive exists for the public historical period, and the prospective 252-trading-session confirmation window is not complete. Existing historical replays and synthetic tests do not satisfy that gate.

## Signed daily evidence resolver and lineage hardening — 2026-11-03

Added `webui/services/c6_daily_evidence_resolver.py`, an opt-in Linux resolver using four fixed system paths under `/etc/lumo-c6/daily-evidence/`. It rejects symlinks, non-root-owned files/ancestors, writable ancestors, non-0444 trust files, missing OpenSSL, key pin mismatch, invalid Ed25519 signature, noncanonical/duplicate-key JSON, expired evidence, out-of-scope user/instrument, missing hashes, incomplete/expired source contract, uncovered calendar interval, unclosed sessions, future feature availability, and invalid freshness policy. The Robyn route discovers this resolver only when all administrator files exist; it remains unconfigured on this Windows development host. JSON schema and Linux provisioning contract are documented in `C6_DAILY_SIGNED_EVIDENCE_BUNDLE_V1_20261103.md`.

Hardened `data_store/daily_forecast_input_reader.py`: signed source contract fields must exactly match the persisted `data_source_contract` row; every fetch attempt must match the exact selected range, selected attempt must match the observation receipt and valid timestamp order, and the full attempt denominator is included in the input SHA-256. Actual observation receipt time must be timezone-aware, no later than cutoff, and within the signed `max_input_age_seconds`; stale/future rows are withheld. No schema migration was added or executed, and no database is opened by the resolver itself.

Focused verification: resolver/input/application/repository suite **35 passed, 2 subtests passed**; formal daily forecast Robyn route selection **5 passed, 28 deselected**; `py_compile` passed for resolver, reader, route and both changed test modules. An initial broad Robyn test-file attempt used the wrong environment and produced **20 passed / 5 setup errors** because that venv lacked Robyn; with the correct WebUI site-packages, the five targeted route cases passed. A subsequent full Robyn file run progressed without final output and was interrupted; it is not counted as passed. No live server, Docker runner, provider or production database was invoked.

Current changed-file SHA-256 values:

| File | SHA-256 |
|---|---|
| `webui/services/c6_daily_evidence_resolver.py` | `3dc72fa831685ab73dcfe0f982848694f39920882bb28fdbb289fe8b1ff0095d` |
| `data_store/daily_forecast_input_reader.py` | `fb2f5f367d86ff17c3437cb1e7d9bc9cb613740731f202486abef82abb66a436` |
| `webui/robyn_app.py` | `8b70250a569832f735231194576686650113e04254ec144b6947bd52844d8b7f` |
| `tests/test_c6_daily_evidence_resolver.py` | `9c9ef2c0bd0fa958d92197ffe03217974902c11f187e1cff73b634826bae660c` |
| `tests/test_daily_forecast_input_reader.py` | `cfeecbdab5472659c257d5968f60465747870a9a2f1c929fa6f00ef2999b3b08` |
| `docs/research/c6/C6_DAILY_SIGNED_EVIDENCE_BUNDLE_V1_20261103.md` | `22b3df1d9f0d1397f9bbaF154c1fb2783f037b07594fca3f7b8e64ab7524b894` |

Residual: no real source contract/signature bundle has been approved or installed; the source remains unverified, so the resolver will not activate on this Windows environment and formal forecast remains `not_confirmed`. This advances API/security/data-lineage implementation only; it does not close F3 source acceptance, F4 true effect confirmation, 252-session prospective evaluation, browser visual acceptance or post-close source verification.

## Quote/display and forecast-input clock separation — 2026-11-03

The daily preview now uses only the daily-bar payload's `data_received_at` as its receipt evidence. It no longer treats the separate live-quote `quote_updated_at` as the daily bars' receipt time. A regression test removes the daily receipt timestamp, injects quote price/receipt metadata, and verifies the preview receipt remains null and the forecast input hash is unchanged.

The K-line quote snapshot now preserves provider-declared `source` and `quote_date`, adds a timezone-aware UTC server `received_at` (with the legacy `updated_at` alias), and labels market-session status `unverified`, `post_close_verified=false`, and `forecast_input_allowed=false`. The UI prefers quote-level server receipt time and displays source/date/UTC receipt and explicit unverified/blocked labels. This is display metadata only: no provider has been independently qualified as an official post-close source, so the feature does not establish post-close correctness or authorize quote use in forecast inputs. Existing K-line overlay behavior remains for display; the daily preview excludes current/future bars and ignores quote receipt metadata.

Focused checks on the current development tree: `tests/test_daily_forecast_preview_service.py` plus `tests/test_kline_service.py` — **25 passed**; `node tests/test_c6_quote_snapshot_ui.cjs` — **2 scenarios passed**. This is a focused regression result, not full C6 acceptance or browser visual acceptance.

Current SHA-256:

| File | SHA-256 |
|---|---|
| `webui/services/daily_forecast_preview_service.py` | `8b80b35f42536777ee3edecb4d0c3c410a3eaa63da5532e611066f6fd9196ed3` |
| `webui/services/kline_service.py` | `47e8c89b7755d1486eeba40f2f79e0e24c65be170c23be232c78db2708e23b36` |
| `webui/static/lumo_c6_quote_snapshot.js` | `af483035db896351305037cbcf8c9235494e315743b5a0783b81d547b833f5de` |
| `tests/test_daily_forecast_preview_service.py` | `1c8e50bf68e9f76f1d29c0d5f935dcfa8ac76f42325703d0105424385f0f4251` |
| `tests/test_kline_service.py` | `8d5f37c12115863f03f2acf7a650204d61b5f379cd09a4c4fdb9c749da1a9390` |
| `tests/test_c6_quote_snapshot_ui.cjs` | `446f1ba1db8ec914c4f6a8c8d79488592e9be94ca889ae5bca88af8967d6988a` |


## F4 evaluator acceptance-scope hardening — 2026-11-03

The frozen-run metrics evaluator now hard-codes its result as `status=exploratory_metrics_only`, `effect_status=not_confirmed`, and `acceptance_status=not_accepted`; it also declares source authenticity and the prospective confirmation window unverified. These values are generated by the evaluator and cannot be promoted by caller-supplied fields. The CLI now prints `F4_METRICS_RECOMPUTED_NOT_ACCEPTED` instead of the ambiguous `F4_REEVALUATION_PASS`. Missing metric values print as `n/a` rather than raising a formatting exception after writing the output report.

Focused verification: `tests/test_c6_forecast_quality_eval.py` — first attempt **9 passed, 1 failed**. The new CLI test exposed the `None` formatting crash for unscored horizons; the printer was fixed, retaining `n/a` for those metrics. Re-run: **10 passed, 0 failed**. The tests assert that caller-declared `effect_status=confirmed` cannot promote evaluator output and that the CLI never emits the old acceptance-sounding marker. This still does not provide real contemporaneous forecasts, point-in-time source evidence, or the required 252-session prospective confirmation.

Current SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_forecast_quality_eval.py` | `6b5938f8629122ef1c88e2956ab649aa4cbac4b54a8f64ab2fe16969edeec7a9` |
| `scripts/research_c6_forecast_quality_eval.py` | `fd5aec24699920f8613a3afb7f5a0944dec4671ca2f034371e12bd688e9a639a` |
| `tests/test_c6_forecast_quality_eval.py` | `7abc40c320934e3df2f3f408da6d7561669a3294819e11aa8e16f95b34a1365d` |


## F5 read-only forecast archive evaluator — 2026-11-03

Added `research/c6_f5_archive_evaluator.py` to evaluate the existing append-only P3 forecast repository without opening product databases or loading the entire archive into memory. It inventories bounded per-forecast files, verifies each immutable snapshot/event/label stream through `DailyForecastRepository`, scores only a mature horizon label whose target matches the frozen target, whose source name/SHA-256 and price-adjustment basis match the forecast, and whose source-complete and recorded timestamps establish maturity. Pending, missing, ambiguous/revised, invalid, or calendar-unconfirmed horizons stay in the requested denominator with explicit state counts. A before/after repository inventory and content digest check rejects concurrent archive changes. The evaluator always emits `exploratory_archive_metrics_only`, `effect_status=not_confirmed`, `acceptance_status=not_accepted`, and false source-authenticity/confirmation-window claims; repository hashes do not authenticate the provider.

Focused regression: `tests/test_c6_f5_archive_evaluator.py tests/test_daily_forecast_repo.py tests/test_c6_forecast_quality_eval.py` — first run **17 passed, 1 failed** because the corruption test expected a different stable repository error string; the repository correctly failed closed. After correcting the test expectation and adding the CLI, **19 passed, 0 failed**. `py_compile` passed for the evaluator, CLI and tests. Cases cover mature one-horizon scoring while the other two remain pending in denominator, calendar-unconfirmed exclusion, empty denominator, archive tampering rejection, repository event/label tampering, caller-declared confirmation being unable to promote metric output, hash-bound CLI output and overwrite refusal.

This is F5 evaluation plumbing, not true forecast-effect acceptance. The formal daily forecast resolver still lacks a provisioned approved source bundle; the public F3 data is not qualified as a product source; no concurrent historical Lumo forecast archive exists; and the 252-trading-session prospective window has not elapsed. Consequently all real-effect conclusions remain `not_confirmed`.

| File | SHA-256 |
|---|---|
| `research/c6_f5_archive_evaluator.py` | `371c4c5ea69d11f3e3b3994ee5962ef148ec2e7c0944f755a91cabe60fc6ba64` |
| `scripts/research_c6_f5_archive_eval.py` | `a75180adf6e7a58900fb287466ac42e6f81e1f2a1003aa8d476cc04b240e1969` |
| `tests/test_c6_f5_archive_evaluator.py` | `b1497ff4e93c622550b2033a5629051280407c046935e7fa4594908edbd8ed23` |


### F5 authenticated account-scoped evaluation API — 2026-11-03

Added `GET /api/daily-forecast/evaluation`. It requires the existing single Bearer-session identity and resolves the repository root only from the active server `user_scope`; the caller cannot submit a path, account ID, or forecast list. The route only reads and verifies the current account's immutable forecast/event/label archives and returns the evaluator's fixed exploratory/not-confirmed status. No database connection, forecast generation, label mutation, provider access, or trading action is performed.

Focused Robyn test `tests/test_robyn_app.py -k daily_forecast_evaluation`: first run **1 failed** because the fixture placed Alice's archive under the wrong `tenants/` directory; the implementation's established account root is `accounts/<user-id>`. After fixing the fixture path, **1 passed, 33 deselected**. It verifies unauthenticated 401, Alice's archive denominator of one, Bob's separate zero denominator, pending labels preserved, and `effect_status=not_confirmed`.

| File | SHA-256 |
|---|---|
| `webui/robyn_app.py` | `9a981266cb12ed62a99b867d27a58dafe26d5c409ecca54d16ed6bcd2c7c8206` |
| `tests/test_robyn_app.py` | `d9ab661bc75d56a0c9d14268b10c4cb02c8e4256ad33c115948025e1d79a2bf1` |


### F5 日预测页面只读归档评估接线 — 2026-11-03

把已实现的账户隔离归档评估 API 接到日预测页面。新增“只读评估本账户归档”按钮；未登录/退出后保持禁用，登录后使用当前页面内存中的 Bearer 会话令牌调用 `GET /api/daily-forecast/evaluation`。页面只用 `textContent` 展示总归档分母、模型/期限的请求与评分分母及覆盖率，并固定显示 `not_confirmed / not_accepted` 和来源真实性、252 交易日确认期、真实预测效果仍未证明。该功能不修改归档、不调用行情源、不生成预测或执行交易。

定向验证：`node tests/test_c6_daily_forecast_ui.cjs` — **7 scenarios passed**；`tests/test_robyn_app.py -k daily_forecast_evaluation` — **1 passed, 33 deselected**，覆盖未认证拒绝及两个账户互相隔离；F5 归档评估/仓库/质量评估回归 — **19 passed**。没有运行生产服务或浏览器实机视觉验收。当前结果只验收页面/API 合同与账户隔离，不代表归档真实来源或预测效果已确认。

源码 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `webui/robyn_app.py` | `9a981266cb12ed62a99b867d27a58dafe26d5c409ecca54d16ed6bcd2c7c8206` |
| `webui/templates/stock_analysis_home.html` | `6598d0e24e97b53e7dd3ade89f7d1dc32f3c793a00fea062580f343135d0b575` |
| `webui/static/lumo_c6_daily_forecast.js` | `bc874a164de7f34448f445adf0c5fe4c9962e9cc2840678de99e9375d782308a` |
| `tests/test_robyn_app.py` | `d9ab661bc75d56a0c9d14268b10c4cb02c8e4256ad33c115948025e1d79a2bf1` |
| `tests/test_c6_daily_forecast_ui.cjs` | `31bba0458b737e58ab36e59eadcdbc2299a5084b8d4dda9f8f315605708f1169` |
| `research/c6_f5_archive_evaluator.py` | `371c4c5ea69d11f3e3b3994ee5962ef148ec2e7c0944f755a91cabe60fc6ba64` |

### 日预测归档评估页面视觉门复查 — 2026-11-03

新增模板合同断言，确保 Robyn 首页真实渲染包含评估按钮和状态区域。定向验证：`node tests/test_c6_daily_forecast_ui.cjs` **7 scenarios passed**；`tests/test_robyn_app.py -k 'daily_forecast_evaluation or stock_analysis_page_exposes_read_only_daily_forecast_preview'` **2 passed, 32 deselected**。

视觉验收尝试使用本地隔离静态 harness（仅包含实际模板样式/控件片段与当前 JS，API 用固定假响应）；临时 HTTP 服务只绑定 `127.0.0.1:18771`，随后已停止。Computer Use 安全层无法以足够置信度确定 Chrome 当前 URL，并拒绝读取窗口；未向页面导航、未输入用户凭据、未访问外网。因此**实机视觉验收仍未完成**，不能以此 harness 或 DOM 测试冒充浏览器验收。隔离页面产物留在 `lab_tmp/c6_daily_forecast_browser_qa_20261103/`，但没有浏览器截图/交互结果。

当前相关 SHA-256：`webui/robyn_app.py` `9a981266cb12ed62a99b867d27a58dafe26d5c409ecca54d16ed6bcd2c7c8206`；`webui/templates/stock_analysis_home.html` `6598d0e24e97b53e7dd3ade89f7d1dc32f3c793a00fea062580f343135d0b575`；`webui/static/lumo_c6_daily_forecast.js` `bc874a164de7f34448f445adf0c5fe4c9962e9cc2840678de99e9375d782308a`；`tests/test_robyn_app.py` `efda67c60fc98a967c1b7185aeeb449eec910c979f9dde8132618936e76681e5`；`tests/test_c6_daily_forecast_ui.cjs` `31bba0458b737e58ab36e59eadcdbc2299a5084b8d4dda9f8f315605708f1169`。

## F2/P3 evidence diagnostics in daily forecast preview — 2026-11-03

The preview response already returned `compatibility_status` and machine-readable `evidence_reasons`, but the daily forecast UI only showed target-structure compatibility. The UI now maps the known evidence codes to plain-language diagnostics (unauthenticated browser rows, unverified adjustment basis/calendar/feature availability, unvalidated forecast quality, stale input), while unknown codes remain a generic gap. Added assertions to the UI contract test for `not_confirmed` plus the unauthenticated-row and adjustment-basis warnings. The diagnostic does not authenticate browser data or promote the forecast status.

Focused verification: `node tests/test_c6_daily_forecast_ui.cjs` — **7 scenarios passed**. The screenshot/visual gate is still pending: Chrome is open, but the Computer Use safety layer could not determine its current URL with enough confidence and stopped before any navigation or input. No visual acceptance is claimed.

After the evidence-message assertions, the template/API route check was rerun: `tests/test_robyn_app.py -k 'daily_forecast_evaluation or stock_analysis_page_exposes_read_only_daily_forecast_preview'` — **2 passed, 32 deselected**. Current SHA-256: JS `0f2b9b94ce71d588686ead486f6c9c8b2743c8eaf0896233ba27307d1e4e7df6`; UI test `6c6063fa14a1a5523c0a987bb1ab25ad420c36c6d60605e26fba75d858fd5101`.

## F3 public-data intake status — 2026-11-03

Candidate source reviewed: `noblechang/a-share-data` release `FREE_DATA_v0`, whose project page describes a broad A-share historical/PIT package. The release checksum file was downloaded to `lab_tmp/c6_public_data_intake_20261103/upstream-SHA256SUMS.txt` (SHA-256 `3044AE9C4AB17F66DC820F5DB4DFC4411870A28FB461C0B92255003B10F96649`). Its published entries are raw tar `9e5d9d7386f695f5b255b4d44adb435aec410c5df4276f8db44be111deed0d35` and DuckDB `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`. Project documentation says the DuckDB is about 955 MB and labels the data for learning/research; no explicit repository license was found during inspection, so do not redistribute or treat the source as product-qualified.

The first single-stream attempt was too slow (about 26.7 KB/s) and was stopped after about 2.5 MB. That partial transfer was never used; it was subsequently superseded at the same path by the fully downloaded and hash-verified parallel assembly below. F3 runner/code tests remain distinct from data-source authenticity and data-quality acceptance.

### Completed download and bounded read-only inspection

After measuring a 10 MiB HTTP range and confirming byte-range support, the asset was fetched as 30 disjoint 32 MiB ranges with 12 workers. Each response had to be HTTP 206 with an exact `Content-Range` and length; memory was bounded to response chunks. The assembled artifact is exactly **1,001,402,368 bytes** and SHA-256 matches the release checksum `95601e2f...f90e4778`. The earlier incomplete single-stream artifact was overwritten by the checked parallel assembly.

Installed `duckdb==1.5.6` only into `lab_tmp/c6_public_data_intake_20261103/duckdb_runtime` from the official PyPI wheel, using a hash-pinned requirement; no application environment or dependency lock was changed. A new read-only audit tool `scripts/research_c6_public_duckdb_audit.py` first hashes the database, then opens it with DuckDB `read_only=true`, `memory_limit=512MB`, two threads and external access disabled. It reads catalog/schema and bounded aggregate summaries, not full tables into Python memory. The audit report is `lab_tmp/c6_public_data_intake_20261103/audit-report-v2.json`.

Observed structure: 7 expected tables; `bars` has 14,496,343 rows across 5,495 security IDs, 2010-01-04–2026-09-24; `security_master` 5,559 IDs, including 337 with a delist date; `industry` snapshots cover 2010-01-29–2026-09-24; `trade_calendar` has 6,111 unique dates, 4,064 marked trading days. Three `bars` rows have missing OHLC; a sample check shows those rows have `tradestatus=0`, but that semantic still needs source corroboration before any scoring. The security master and industry tables are not proof of complete historical point-in-time membership; corporate-action knowledge time and feature availability time are absent from the inspected schema.

Result: **schema verified; data review required; source authenticity and license remain `not_confirmed`; acceptance remains `not_accepted`**. The first audit version did not perform row-key uniqueness. A follow-up now checks that gate; full PIT membership completeness, receipt/source records, corporate-action knowledge times, feature availability times, and independent market-source validation remain unverified. Therefore this asset can support internal parser/adapter experiments after data semantics are checked, but it cannot substantiate F4 true prediction effectiveness or be merged as an accepted product market source. The GitHub project states learning/research use; no explicit repository license was found during review.

Focused verification: `python -m py_compile scripts/research_c6_public_duckdb_audit.py` passed; one read-only audit against the pinned database emitted `status=schema_verified`, `data_quality_status=review_required`, `acceptance_status=not_accepted`. The DuckDB Python runtime is isolated under `lab_tmp` and was invoked with `PYTHONPATH` pointing only there.

Artifact SHA-256: current audit tool `BB2E486E87DF42F61CCEFC1209B00B1D6D7DDE8AF8BEB15F0012E9C0243F4247`; initial schema report `079EBFD0C104BA93C0AEA4015D11F5DB8B249EB5D8238C4E7C627976F2B12D55`; follow-up report with key uniqueness `79E9A9F06E88A0BCA28810D46739BA46D2523A4AE156B0B164D5C52D3E72B098`; range downloader `A5A5BB0EAA01153623D62344725492B126F2A845ECE12E6F84022107010D8D4D`; hash-pinned DuckDB inspection requirement `B506D3398A9A47862D76766908A62E9CE5BA5896E106346C18FA0EC282925642`. The downloader refuses to overwrite an existing nonmatching file and verifies an already-complete asset using bounded-memory hashing.

Follow-up key check: `--check-row-keys` ran `count(*)` and exact `count(DISTINCT (security_id, trade_date))` on `bars` read-only, with one thread, 1 GiB memory limit, no external access/spill. Result: **14,496,343 rows; 14,496,343 distinct keys; 0 duplicate keys** in 4.8 seconds. Python compilation passed. This verifies key uniqueness for the current hashed release only; it does not close source authenticity, PIT completeness, license, or market-data semantic checks.

### Bounded row-stream adapter smoke

Added `scripts/research_c6_public_duckdb_stream.py`. It requires the pinned 1,001,402,368-byte database/hash, limits each request to 1–100 explicit security IDs and a closed date interval, opens DuckDB read-only with external access disabled, streams 2,000 rows per batch, preserves null OHLC and provider flags, writes JSONL with source/request hashes, and emits a receipt. It hard-codes `source_authenticity=not_confirmed`, `license_status=not_confirmed`, `pit_eligibility=not_proven`, and `acceptance_status=not_accepted`; it does not build forecast labels or claim a complete universe.

One focused real-data smoke selected `CN:SZSE:000022` for `2018-12-26` and streamed exactly one row. The row retained null OHLC and the raw `tradestatus=0`/`adjustflag=3`; no row was dropped or converted into a fabricated price. Receipt reports 651 output bytes, batch size 2,000 and memory limit 512 MB. JSONL SHA-256 `4E0F095D13D0AF1DBA268C78CCCDF00D96DFE621F1DD03CD73403EA2896F28C3`; receipt SHA-256 `51FE2F928916F4731D9A03E9DB176570A8A257CC2CA33FC5956B74ADE51A95EE`. Current script SHA-256 `3F997029A1D8891166726C81923363AD5BE050A34791FF704E6F68A6349EF04D`. Python compilation and this real-data smoke passed. It validates bounded extraction and preservation of a no-OHLC row only; it is not a complete 14.5-million-row data-quality scan or F4 scoring run.

## Kronos-to-daily-archive adapter scaffold — 2026-11-03

Added `analysis/c6_kronos_daily_adapter.py` as a strict snapshot builder for three server-produced daily closes. It reuses the P3 input validator and forecast schema, requires a server-supplied model descriptor with immutable model and tokenizer SHA-256 values, maps closes to verified horizons 1/2/3, and includes a digest of the three normalized outputs in the immutable model identity. It does not load a model, accept HTTP input, select a data source, or run a product route; integration remains a separate step.

Focused test: `tests/test_c6_kronos_daily_adapter.py` — **5 passed**. The cases cover immutable repository persistence, horizon returns, missing/invalid model artifact hashes, insufficient/invalid output, and output changes producing different snapshot IDs. This verifies the builder contract only; it does not prove real Kronos inference, model artifact hashing in the loader, route/UI integration, or prediction effectiveness.

Current SHA-256:

| File | SHA-256 |
|---|---|
| `analysis/c6_kronos_daily_adapter.py` | `211012ffd79feb799fe1442ce156db8215f7ed5d12ce5a4f208cb13d95576efd` |
| `tests/test_c6_kronos_daily_adapter.py` | `33ccafc7d329bdcf6fe2bee2f41729d910beaa3720af858f5adfc54829902eb9` |

## Kronos authenticated daily API integration — 2026-11-03

The strict snapshot builder is now connected to the authenticated `POST /api/daily-forecast/run` path. The server accepts `KRONOS` only when the existing signed daily-input/calendar gates pass, a server-loaded predictor exists, and the loaded model descriptor has streamed content hashes for both the model and tokenizer. The HTTP request cannot supply rows, model identity, or provenance. Kronos receives only the admitted daily records and the three verified target sessions; the fixed inference policy is `pred_len=3`, `T=0.6`, `top_p=0.9`, `sample_count=10`, and is included in the archived descriptor. Archive identity includes model/tokenizer hashes and a digest of predicted closes. The model loader hashes artifacts in 1 MiB chunks; fingerprint failure leaves the existing interactive model usable but prevents formal archive admission.

The daily page now offers Kronos for formal archive runs. If Kronos is selected, the browser-row preview explicitly remains B1 and is not archived; only the authenticated server route can produce the Kronos snapshot. No buy/sell or portfolio action was added.

Focused verification after the final parameter choice:

- `tests/test_c6_kronos_daily_adapter.py tests/test_daily_forecast_application_service.py tests/test_model_runtime.py`: **22 passed**.
- `tests/test_robyn_app.py -k 'daily_forecast_evaluation or formal_daily_forecast or stock_analysis_page_exposes_read_only_daily_forecast_preview'`: **4 passed, 30 deselected**. Robyn was loaded from the existing `.venv-webui` site-packages while pytest ran in `.venv-intraday`; no packages were installed.
- `node tests/test_c6_daily_forecast_ui.cjs`: **7 scenarios passed**.
- `py_compile` for adapter, runtime, application service, Robyn route and core: **passed**.

These tests use a fake predictor for inference contracts. No real Kronos model was loaded or run; no signed production evidence bundle is provisioned here. Therefore this verifies API/application/UI wiring and fail-closed behavior, not a real forecast or its effectiveness. The public data release still has unresolved licensing/authenticity/PIT gates; F4 effect confirmation remains `not_confirmed` pending trustworthy contemporaneous forecasts and the preregistered forward window.



Final SHA-256:

| File | SHA-256 |
|---|---|
| `analysis/c6_kronos_daily_adapter.py` | `943d81c3048035f1b28a409844890e0b4899ac01939f4b8c62fedb9dc8ca1b17` |
| `tests/test_c6_kronos_daily_adapter.py` | `33ccafc7d329bdcf6fe2bee2f41729d910beaa3720af858f5adfc54829902eb9` |
| `webui/services/model_runtime.py` | `763ce8bc93119a07612e8c3ce944b1aeb2160e1a13bcba3b53134411d5d58ff3` |
| `tests/test_model_runtime.py` | `520e72dd199f0ab5f0e4e6a6ea9f8d52094af77825938850883a760f05efb32a` |
| `webui/services/daily_forecast_application_service.py` | `b076ac2850d24fbfe04b698c7e66144b04799381df457bff23a81b0437e083fa` |
| `tests/test_daily_forecast_application_service.py` | `4bc55225f3107608130a65b008f11ab3d7c2440a6be6658069a2bcc86c062faf` |
| `webui/robyn_app.py` | `d29eb64f845adf0c1f873a53a93a6ae861033027826c56b7e2b52d1aeb830f28` |
| `webui/core.py` | `db6a821d673f2966b27843695fc0341036ac9279eecbbb994d24a5677d857a52` |
| `webui/templates/stock_analysis_home.html` | `e53c946387c39edef8b5418fdc13e7d6d23e466fe3c06c8a040d923d3e508162` |
| `webui/static/lumo_c6_daily_forecast.js` | `e8593d036c2eba1c2b5aed5533c06eca302f5f0fba1204da8f4fa20f4b287960` |
| `tests/test_c6_daily_forecast_ui.cjs` | `233ae510b4a642bf3d4728bcdf65bf11e355bee2ad0782e8d5f735dff32c4577` |

### Direct Kronos route integration regression — 2026-11-03

Added a Robyn route-level test that selects `KRONOS`, injects a loaded server model descriptor and fake predictor, and includes forged client model identity and browser rows. The route passes only the loaded server descriptor/runtime into the formal application service; client-supplied identity/rows are ignored. Focused result: **1 passed**. This closes the previous unit-only route wiring gap; it remains a fake-predictor contract test, not a real-model inference run.

`tests/test_robyn_app.py` SHA-256: `5ae4217b1aa2f8809f7ee337a9baedfc989720929aa3c04737259713e7303100`.

### F3 stream contract hardening — 2026-11-03

Hardened `scripts/research_c6_public_duckdb_stream.py`: the CLI/API memory cap now accepts only explicit integer `1MB`–`1024MB` settings (no unbounded or GB value); output receipts count every requested security ID, including zero-row IDs; and the pinned source is re-hashed after streaming and before the `.partial` file is committed. Added unit coverage that verifies missing OHLC rows are preserved, zero-row IDs remain in the requested denominator, the receipt stays `not_accepted`, and DuckDB opens read-only with external access disabled, two threads, and the 512 MB default. Four invalid memory settings are rejected before any database access.

Focused verification: `tests/test_c6_public_duckdb_stream.py` — **5 passed**. This is local adapter/guard coverage only; it does not run the Linux Docker/Qlib dependency runner, certify the public source's license/authenticity/PIT completeness, or establish F4 forecast effectiveness.

SHA-256:

| File | SHA-256 |
|---|---|
| `scripts/research_c6_public_duckdb_stream.py` | `ABDB633D80F3690C8A7E5001BFD1609AF5C478A5F6EE70318FB8EAE32C545868` |
| `tests/test_c6_public_duckdb_stream.py` | `DBFD3300F6DA73D481A07D52147761B61B17E27F843A576180E5D7F2DCBBFAB0` |

### F3 current runner preflight and approval freeze — 2026-11-03

Revalidated the live Windows Docker Desktop and WSL Linux context: Docker client/server `29.8.1`, server `linux/amd64`; the pinned local image resolves to ID `sha256:6bca33c0311b422565da1a36945cf7df8f3c427d67b7db70d1202c297493a04b`. WSL runs as UID/GID 1000, the external claim root is user-owned mode `0700`, and the root-owned read-only signer pin matches the newer C6 approval public key at `/home/admin123/.local/share/lumo-c6-approval-20261102/approval-public.pem`. The older C5 approval key is not the trusted signer.

Current runner regression: `pytest -q tests/test_c6_f3_linux_docker_runner.py` — **19 passed, 3 subtests passed**. Stream adapter regression: `pytest -q tests/test_c6_public_duckdb_stream.py` — **5 passed**. Docker image inspect is read-only and found the exact pinned image locally; no pull or container launch occurred in this preflight.

The only existing signed approval is run `12ad9fc4-cf38-4c2f-8ca2-42f37beb733b`; it is expired, was signed by the prior signer key, and binds the old runner SHA `6f8d97a1...`, while the current runner SHA is `7ae1e460...`. It is intentionally not reused. A new one-hour payload is prepared, with no signature and no execution yet:

- Run ID: `ccc94461-70fd-4e44-afb8-66f4b93ad637`
- Payload SHA-256: `435649e2ad71323d13c933a9eab4f2e4498d74a96877bee54e9d55a0e42e859a`
- Current runner SHA-256: `7ae1e460f11d509987511f1fab8d9aff934c12802e394743bf72aeb128bf1c15`
- Dependency lock SHA-256: `027f826a043a28a07b2316b6c45b58d2e40059f8e64a344b9ffb155aad8f26c0`
- Scope: one offline, network-disabled synthetic forecast-only Qlib run; no market data or trading artifacts.

Execution gate: a signature over this exact payload. No source/fixture/lock/image edits should be made after signing. If the signature expires, stop and report rather than cycling through repeated approval requests.

### Public-source provenance recheck — 2026-11-03

Rechecked the upstream GitHub primary pages for `noblechang/a-share-data`. The repository page currently lists one commit and the visible file set contains `.gitignore`, `DATA_SOURCE_DECISION.md`, `README.md`, `RESTORE.md`, and `SHA256SUMS.txt`, with no `LICENSE` file shown. The README describes the release as FREE_ONLY, claims 5,559 securities and 14,496,343 bars, and explicitly limits use to learning/research. `DATA_SOURCE_DECISION.md` describes intended BaoStock/AKShare/exchange-rule inputs and says historical membership should be cross-checked from date-specific listings and listing/delisting intervals. These are repository-author claims, not independently corroborated evidence. Accordingly the downloaded checksum proves byte identity to that release, not provider authenticity, permission scope, historical PIT completeness, or forecast-effect validity; status remains `source_authenticity=not_confirmed`, `license_status=not_confirmed`, and `acceptance_status=not_accepted`.

Primary-source references: https://github.com/noblechang/a-share-data and https://github.com/noblechang/a-share-data/blob/main/DATA_SOURCE_DECISION.md

### Visual acceptance stop condition — 2026-11-03

A single Chrome inspection attempt selected the existing `Google Chrome` window titled `会员列表 - Google Chrome`. The desktop browser safety layer refused state capture because it could not determine the page URL with sufficient confidence. No navigation, click, typing, credential entry, or page request was performed. Following that refusal, do not retry computer-use inspection in this task; visual acceptance remains pending and needs a user-provided screenshot or a browser surface that exposes the local development page unambiguously.

### F3 signed Linux Docker/Qlib synthetic runner execution — 2026-11-03

The current signed, one-use approval was executed in WSL Ubuntu-24.04 against the locally pinned Linux image. The runner verified the approval and all bound hashes, ran the container, and verified the emitted result:

- Run ID: `ccc94461-70fd-4e44-afb8-66f4b93ad637`; approval payload SHA-256 `435649e2ad71323d13c933a9eab4f2e4498d74a96877bee54e9d55a0e42e859a`; signature SHA-256 `9a36534ccfba922df0df06e555ec532b852dcfb3f26b4c45bee73a853ca1abec`.
- Image: `lumo-c6-f3-synthetic@sha256:6bca33c0311b422565da1a36945cf7df8f3c427d67b7db70d1202c297493a04b`; container ID `feb42e5b36a13b80a622e5f99e891322be7ff716625bc44e8b70a87d9805fdff`.
- Exit code `0`; elapsed `6.363005s`; `docker_run_invoked=true`; `container_result_verified=true`; 25 synthetic predictions; Qlib `0.9.7`; `forecast_effect=not_confirmed`; trading artifacts disallowed.
- Final dependency lock SHA-256 `027f826a043a28a07b2316b6c45b58d2e40059f8e64a344b9ffb155aad8f26c0` (190 LF-normalized lines). The approved package/version/hash entries did not change; line endings were normalized to match the exact signed payload bytes.
- Run artifacts are retained under `lab_tmp/portfolio_c6_20261031/f3_docker_work/runs/ccc94461-70fd-4e44-afb8-66f4b93ad637/`. Launcher receipt SHA-256 `db0128bc3b4c1ec6409882c8cb8ad7d44cb7c7ba929fd343d0b53327e6e6e55`; container receipt SHA-256 `17edd599b02ced6aec3788c2531fdc1223f14b948758bd73aacebe9121315dd2`; predictions SHA-256 `05ec1add4cd14a056ad332c96c768b96d13ea1de3273b6e96f528ceaa30c9d3d`.
- Two pre-launch refusals are preserved in the interaction history: first the Windows CRLF lock bytes failed the signed lock hash; after normalizing only line endings to the approved LF bytes, a command typo referenced a nonexistent signature path. Both were rejected before Docker launch; the corrected invocation above is the sole successful execution for this approval.
- The Qlib log includes optional-model skip messages and `git: not found` warnings while Qlib tried to record source metadata from `/tmp`; the synthetic prediction execution and receipt verification still succeeded. These warnings do not establish real model availability or forecast quality.
- A separate read-only PowerShell cross-check parsed the fixture manifest, container/launcher receipts, and prediction output without calling the runner verifier: expected forecast denominator 25 matched 25 output rows; the prediction file SHA matched the container receipt; 5 synthetic codes and 5 sessions were present; Qlib execution was marked true, effect remained `not_confirmed`, and trading artifacts remained false.

This accepts only the isolated F3 synthetic runner path for the bound source/image/fixture. It does not validate public-data provenance or licensing, install a production Qlib service, load a real strategy model, establish F4 effectiveness, or accept C6 overall. F4 remains `not_confirmed`.

### F4 requested-slot denominator hardening — 2026-11-03

The frozen-snapshot evaluator previously used only the rows present in `snapshots` as its denominator, so a whole missing forecast anchor could not be distinguished from an anchor never requested. It now accepts an explicit `requested_slots` list (`code`, `anchor_at`), rejects duplicate slots and provided snapshots outside that list, and counts absent snapshots as `forecast_snapshot_missing` against the requested denominator. Legacy inputs without this contract remain supported but now explicitly emit `requested_slot_contract_status=not_provided` and `missing_snapshot_count=null`; they cannot demonstrate denominator completeness. A declared slot list is caller-declared and does not authenticate its source or establish forecast effectiveness; all results remain `exploratory_metrics_only/not_confirmed/not_accepted`.

Focused verification: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_forecast_quality_eval` — **14/14 passed**. The new cases cover absent snapshot retention, unexpected snapshots, duplicate requested slots, and explicit unknown status for legacy denominator inputs.

SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_forecast_quality_eval.py` | `146d7c9234c73842720d8614251d45222bbcd98dff9b1cf7b2c872dea72f598e` |
| `tests/test_c6_forecast_quality_eval.py` | `7c827be57d1cdb06c6813634c89672236aa23d2dda111b83145aab82a8b8ad89` |

## Daily requested-forecast schedule completeness — 2026-11-03

The read-only archive evaluator and CLI now accept an optional bounded requested-slot manifest (`lumo-c6-f5-requested-slots-v1`) whose rows bind `model_id`, `model_version`, `code`, and `anchor_date`. For scheduled runs, each missing forecast remains in the overall and 1/2/3-horizon denominators as `forecast_snapshot_missing`; duplicate slots and archive forecasts outside the schedule fail closed. Legacy runs remain supported but explicitly report `requested_slot_contract_status=not_provided` and unknown missing count. The schedule digest is emitted in the report.

The schedule is caller-declared, not cryptographically pre-registered or source-authenticated. This is denominator-accounting support only; all report statuses remain exploratory/not_confirmed/not_accepted.

Focused verification: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_f5_archive_evaluator` — **10/10 passed**. New cases cover missing daily slots across all three horizons, duplicate schedule entries, unexpected archived slots, CLI schedule loading, and legacy unknown completeness.

SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_f5_archive_evaluator.py` | `e335b9ed25870b3a9bb0bacaa6c0f416a60e748f73afae7f871fc8394918ae6e` |
| `scripts/research_c6_f5_archive_eval.py` | `850d86bcb33de6e978ca819a245058a055fe83295822b677efe245b52eb1ecf1` |
| `tests/test_c6_f5_archive_evaluator.py` | `b5edbcb4a239bf7acd2e172be1580c834ee6fa6a9b985b41f2df53fdff3b1651` |

## F4 paired confirmatory statistics helper — 2026-11-03

Added `research/c6_f4_confirmatory_statistics.py` for the pre-registered statistical layer: it compares candidate and baseline daily cross-sectional Rank IC on the same dates, resamples whole paired trading dates in bounded batches, requires at least 10,000 bootstrap replicates, computes a one-sided centered-bootstrap p-value and percentile 95% interval, and applies Holm step-down correction across horizons. It rejects unrequested/invalid dates and Rank IC values. Any missing paired day or fewer than 252 requested sessions suppresses confirmatory inference and remains visible in the denominator. The result schema is explicitly `exploratory_statistics_only`, `effect_status=not_confirmed`, `acceptance_status=not_accepted`, and never claims real Lumo effect.

This is a statistics helper only: it consumes already-computed daily Rank IC values, does not authenticate the source rows or exchange calendar, does not validate PIT membership, does not connect to the product archive evaluator, and does not close F4. Synthetic unit fixtures use calendar dates to test the arithmetic; they are not market-session evidence.

Focused verification: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_f4_confirmatory_statistics` — **5/5 passed**. A missing date in any one horizon now suppresses inferential output for the whole pre-registered three-horizon family; complete horizons cannot quietly reduce Holm family size. Bootstrap index batches cap temporary index allocation at 1,048,576 elements; session and replicate counts have explicit upper bounds. Two earlier assertion-only attempts are retained in the task log: first used exact float equality for 0.2; second asserted the wrong result field name. No source behavior failed; corrected assertions passed in the final strengthened run. The earlier 69 Python and 13 Node C6 subset results also remain as reported above; these targeted subsets are not a full repository suite.

SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_f4_confirmatory_statistics.py` | `305e1bf8904f95eb62b78bcbaF8B7CF8AE9D922FCF4D59F08B6228B93016C154` |
| `tests/test_c6_f4_confirmatory_statistics.py` | `7ff6effaa8e6cf1324b0dc83f7e045aface0f1bde3d722ebc1f6c41f6c8d2dd7` |

## F4 archive-to-Rank-IC evaluator integration — 2026-11-03

Connected the confirmatory statistics helper to the read-only P3 archive evaluator. When a caller-declared requested-slot schedule is supplied, the evaluator now computes each horizon's daily cross-sectional Spearman Rank IC only when every requested forecast slot for that date has a mature, source-shape-valid label, at least 10 unique securities are present, and all rows share the same target date. Missing forecasts, pending/invalid labels, incomplete cross-sections, duplicate securities, or mixed target dates stay visible and suppress that date's IC. Any incomplete day in any horizon suppresses confirmatory p-values for the fixed three-horizon family; fewer than 252 scheduled dates also suppresses inference. Without a requested schedule, rows are not treated as a complete confirmation denominator.

The CLI report remains exploratory and never authenticates the caller-declared schedule, source rights, PIT membership, exchange-calendar identity, or contemporaneous capture. It does not claim F4 acceptance. The synthetic integration fixture only checks arithmetic and fail-closed behavior.

Focused verification: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_f5_archive_evaluator tests.test_c6_f4_confirmatory_statistics` — **16/16 passed**. Integration checks include a 10-security daily cross-section producing Rank IC 1.0 on synthetic inputs while still reporting `insufficient_confirmation_sessions` and `not_confirmed`.

SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_f5_archive_evaluator.py` | `bba014f946ccf9b572f74219ccb4ab4d2597dcbcbec37c08918085dbed32f009` |
| `tests/test_c6_f5_archive_evaluator.py` | `abb1abf336d1060d02c875c759e698a4140fad9f602a76603d44230e103fcf29` |

## F4 signed requested-slot preregistration — 2026-11-03

Added `research/c6_f4_preregistered_slots.py` and wired it into `scripts/research_c6_f5_archive_eval.py`. The signed manifest uses schema `lumo-c6-f5-requested-slots-preregistered-v1` and binds `preregistration_id`, timezone-aware `preregistered_at`, and the exact requested forecast slots. The CLI verifies canonical JSON bytes, rejects duplicate JSON keys, verifies Ed25519 using OpenSSL, checks a pinned SHA-256 public-key fingerprint, records manifest/signature/key hashes, and requires every observed forecast generation time to be later than preregistration. If there are no forecasts yet, the report records `signed_schedule_waiting_for_first_forecast`; it does not fabricate completion.

The signer fingerprint must be obtained from an independent frozen trust policy. The CLI accepts the fingerprint as an argument, so a fingerprint chosen by the same caller is only caller-level integrity and is explicitly reported with `organization_authorization_verified=false`. The schedule, signature, and key can establish a verifiable preregistration artifact only when the key pin is independently trusted. This does not authenticate market data, PIT membership, licenses, or model output, and all effect/acceptance statuses remain `not_confirmed`/`not_accepted`.

Example invocation (all files are local; provide the trusted fingerprint out-of-band):

```text
python scripts/research_c6_f5_archive_eval.py --archive-root <archive-root> --output <new-report.json> --requested-slots <canonical-signed-schedule.json> --requested-slots-signature <schedule.sig> --requested-slots-public-key <trusted-signer.pem> --requested-slots-key-sha256 <trusted-64-hex-fingerprint>
```

Focused verification: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_f4_preregistered_slots tests.test_c6_f5_archive_evaluator tests.test_c6_f4_confirmatory_statistics` — **22/22 passed**; `py_compile` passed for all changed research, CLI and test modules. In addition, an end-to-end ephemeral synthetic key/manifest/signature run through the actual archive CLI passed with Windows OpenSSL 3.2.0: `SIGNED_ARCHIVE_CLI_OK`, `signature_verified_pre_registered`, `signed_schedule_waiting_for_first_forecast`, `effect_status=not_confirmed`, `acceptance_status=not_accepted`. The temporary key, signature, empty archive, and report were created under an OS temporary directory and removed automatically. This validates cryptographic wiring, not real market data, PIT membership, signer governance, or forecast effectiveness.

SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_f4_preregistered_slots.py` | `ad0b81c061919f06d0cb64addb3cb1a8865b931810d7c1220a248ba47f7de734` |
| `research/c6_f5_archive_evaluator.py` | `42d27698cea9a0f89f815ad51c4de8c2164d53a1de2d04c45128933dbed7eee1` |
| `scripts/research_c6_f5_archive_eval.py` | `22ea9708a85c255dbc28f42905c86c2d811b6ca75930b5e1b9c0b42e61c88804` |
| `tests/test_c6_f4_preregistered_slots.py` | `f61d6b10d04bdeb3acee68c882ebd206cacb26a0e212a55916e2aedc7dfce959` |
| `tests/test_c6_f5_archive_evaluator.py` | `abb1abf336d1060d02c875c759e698a4140fad9f602a76603d44230e103fcf29` |

## Current C6 offline regression sweep — 2026-11-03

Ran the 21-module C6 Python regression subset covering candidate snapshots, P3 adapters, auth/input admission, daily forecast services and repository, signed evidence resolution, F3 public-data parsers, F4 contract/data checks, and F5 report/archive evaluation. First invocation under `.venv-intraday` reported **158 passed, 1 skipped, 2 setup errors, 2 subtests passed**; the only errors were the two F5 route tests importing Robyn, which is absent from that venv. Reran those exact two route tests with the same Python/pytest runner and `.venv-webui\Lib\site-packages` on `PYTHONPATH` (Robyn 0.88.0) — **2/2 passed**. Effective current result: **160 passed, 1 skipped, 2 subtests passed**, with the initial environment setup errors retained in the record.

Static UI contracts rerun on the same current tree: candidate pool **4 scenarios**, daily forecast **7 scenarios**, quote snapshot **2 scenarios** all passed. No live service, market provider, production database, or order/trading path was invoked. This is a targeted C6 regression sweep, not the full repository suite, browser visual test, F3 real-source acceptance, or F4 real-effect confirmation.

## Linux system trust-policy enforcement — 2026-11-03

The signed-schedule CLI no longer accepts `--requested-slots-key-sha256`; the caller could previously choose both the schedule and the pin in the same invocation. It now reads signer authorization only from `/etc/lumo/c6/preregistration-trust-policy.json` on Linux. The policy and every parent directory must be regular, non-symlink, root-owned, and not group/world writable; the JSON must be canonical and bind an Ed25519 key fingerprint to the `f4_preregistration` purpose and an explicit UTC validity interval. Windows fails closed because this implementation does not validate Windows ACL ownership. The CLI records the trust-policy ID and hash.

This demonstrates that the schedule signer is present in the local root-protected policy; it does not establish a separate organization's approval process. Reports explicitly keep `organization_authorization_verified=false`, `trusted_timestamp_verified=false`, and `archive_forecast_times_authenticated=false`. A signature plus caller-recorded generation timestamps cannot prove when the schedule was actually signed. An independent trusted timestamp or immutable pre-forecast audit log is still needed for formal prospective confirmation. Effect and acceptance remain `not_confirmed` / `not_accepted`.

The system policy is administrator-managed and is not generated from a schedule command. Its required canonical schema is:

```json
{"approved_signers":[{"key_sha256":"<64 lowercase hex>","purpose":"f4_preregistration","valid_from":"2026-01-01T00:00:00Z","valid_until":null}],"policy_id":"<admin-assigned-id>","schema_version":"lumo-c6-preregistration-trust-policy-v1"}
```

Signed schedule use must run on the Linux research host/container with this policy installed. Do not copy private keys into the project or expose them in logs.

Focused verification after this change: `.venv-intraday\\Scripts\\python.exe -m unittest -v tests.test_c6_f4_preregistered_slots tests.test_c6_f5_archive_evaluator tests.test_c6_f4_confirmatory_statistics` — **26/26 passed**; `py_compile` passed for the modified helper, evaluator, CLI and tests. The tests verify the CLI cannot accept a caller-selected fingerprint, policy schema/scope/validity and signer mismatch fail closed, and reports do not overstate timestamp or effect evidence. Test-runner trust loading is mocked for isolation; a real root-owned Linux policy has not been provisioned or independently approved.

SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_f4_preregistered_slots.py` | `76d00bd6b27cfbbec6ef2c272d7bcf6a2a255c8df9cc0508ef7617e65428fd54` |
| `scripts/research_c6_f5_archive_eval.py` | `9bfdb44b3a47c04a150b445bffe42643be84b2e04a1e8d0cfc48a76703f0ad17` |
| `tests/test_c6_f4_preregistered_slots.py` | `e49847a9992da5077078a119ce42086fc89a83781650d32468c1ffc973cdfeda` |

## Bounded unsigned schedule intake — 2026-11-03

Removed the CLI's unbounded `read_text()` pre-pass over unsigned requested-slot manifests. Signed and unsigned schedules now share the bounded regular-file reader (4 MiB maximum, non-symlink, inode/change checks). Oversized files are rejected before opening/parsing; an unsigned caller cannot downgrade a preregistered-schema manifest to the legacy declaration path. The incomplete-signature diagnostic now references the system trust policy rather than the removed fingerprint argument.

Current focused command: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_f4_preregistered_slots tests.test_c6_f5_archive_evaluator tests.test_c6_f4_confirmatory_statistics` — **28/28 passed**. New regressions assert oversized rejection before `os.open` and refusal to downgrade a preregistered manifest. These remain local synthetic/contract tests; real-source and prospective-effect gates remain open.

| File | SHA-256 |
|---|---|
| `scripts/research_c6_f5_archive_eval.py` | `5018fca936eba285457b335d931cbc404f4e61ca88fba6625770202f97c5a4da` |
| `tests/test_c6_f4_preregistered_slots.py` | `dff91e019f9c1bc93b78a800d905a75ef419ea31b0c24aea4bc3f36652665f74` |

## Actual Linux protected-policy integration — 2026-11-03

`tests/linux_c6_preregistration_smoke.py` exercised the current archive CLI with real ephemeral Ed25519 signing and a real root-owned policy inside a disposable Linux container. **5/5 cases passed**: valid policy/signature; rejected writable policy file; rejected writable parent; rejected altered signature; rejected unapproved signer. Each CLI subprocess ran as uid/gid 65534 with supplementary groups cleared. Negative cases produced no report. The successful empty-archive report retained one missing requested forecast and `not_confirmed/not_accepted`; timestamp authenticity remained false.

Image ID: `sha256:6bca33c0311b422565da1a36945cf7df8f3c427d67b7db70d1202c297493a04b`. Execution used no network, no image pull, read-only root/source, 512 MiB memory, 1 CPU, 64 PIDs, no-new-privileges, and only CHOWN/SETUID/SETGID capabilities for temporary setup/demotion. Policy and private key existed only on container tmpfs and were removed with the container. No host trust policy was installed and no market data or model was loaded.

Final log: `lab_tmp/c6_linux_prereg_smoke_20261103_101710/output.log`, SHA-256 `f36145d357f5f33deae23d60b06e32116cc36fd334c5e2a026cd699d3a2cefc2`. Test script SHA-256 `44dccbf2d76fd3ee8d3bc7d33a9dcb1f77de8a1dd12086da1f1d19b48883e40d`.

Two earlier setup failures are retained at `lab_tmp/c6_linux_prereg_smoke_20261103_101640/output.log` (image default user was non-root, so setup refused) and `lab_tmp/c6_linux_prereg_smoke_20261103_101653/output.log` (capability-limited parent could not read the child-owned 0700 synthetic output directory). Explicit root setup and a 0755 synthetic output directory fixed the fixture; the evaluated CLI stayed non-root. These failures were not application-signature failures. This closes Linux runtime verification for these five synthetic branches only; approved real signer provisioning, trusted timestamps and the real data/effect gates remain open.

## Coverage percentage and Chromium attempt — 2026-11-03

Fixed the daily archive evaluation UI percentage conversion: evaluator coverage is a fraction in [0,1], and 0.5 previously displayed as 0.5% instead of 50.0%. Current `node tests/test_c6_daily_forecast_ui.cjs` passes all 7 scenarios, with 0%, 50%, and 100% assertions on matched scored/requested denominators.

Added `tests/browser_c6_daily_smoke.py` for isolated Chromium interaction against the current template fragment and JS with intercepted synthetic API responses only. The first no-network, read-only container attempt stopped before browser launch because the pre-existing Playwright browser image lacks the Python `playwright` package. Log retained at `lab_tmp/c6_chromium_daily_20261103/output.log`. This is an environment failure, not passed browser or visual acceptance; browser verification remains open pending dependency preparation.

## Chromium daily forecast fragment verification — 2026-11-03

Installed the official PyPI Linux wheels for Playwright 1.64.0 and its three resolved dependencies into container tmpfs only, using a SHA-256 dependency lock. Browser execution then ran with network disabled, source/root read-only, uid/gid 1000, no capabilities, no-new-privileges, 1 GiB memory, 1 CPU and 256 PIDs. Image ID: sha256:330d401ae23c905896a0c26c66c36fc971b621519e7b11b435a8328d7bf6e031. No host Python environment or production configuration was changed.

Current actual Chromium run passed against the current daily forecast template fragment and JS with intercepted synthetic API responses: login clears the password; evaluation is disabled while signed out; authenticated evaluation sends Bearer; 0/0.5/1 coverage renders 0%/50%/100%; no localStorage/sessionStorage token persistence; a synthetic 503 formal-source gate shows not run/not archived; formal request contains only code/date bounds/model and no browser price rows; logout disables evaluation. There were no page errors. Both 1280px and 390px screenshots were visually inspected; mobile has no horizontal overflow. Replaced the static model option's unsupported “already loaded” claim with a server-readiness requirement.

Evidence is in lab_tmp/c6_chromium_daily_20261103/: result.json, receipt.json (source/dependency/log/screenshot hashes), daily-desktop.png, daily-mobile.png and offline-run-04.log. Tests/browser_c6_daily_smoke.py is the reproducible harness. The API is intercepted, so this verifies browser behavior/layout of the fragment, not real Robyn authentication, account storage, model inference, the full site, or real-source/effect acceptance. Those requirements remain open.

Preserved earlier failures: output.log records missing Python Playwright; offline-run-01.log records native-extension mapping failure because tmpfs was non-executable. Allowing execution on disposable container tmpfs resolved the environment issue; offline-run-02 and -03 passed earlier harness/source revisions; -04 covers the latest source plus formal-source rejection. No failed attempt is counted as passed.

## Candidate snapshot browser acceptance — 2026-11-03

Added `tests/browser_c6_candidate_snapshot_smoke.py` to exercise the actual desktop screener template fragment, its current `lumo_desktop.css` / `lumo_operations.css`, and `lumo_c6_candidate_pool.js` in headless Chromium. All network requests are intercepted at the explicit `http://c6.test/` origin; login, screener query, snapshot list, and logout responses are synthetic. The run used the existing Playwright Python image pinned by digest, offline wheels with `--require-hashes`, Docker `--network=none`, read-only source mount, non-root UID 1000, read-only root, 1 GiB RAM, one CPU, pids limit 256, dropped capabilities, and no-new-privileges. No project service, production container, user/account database, provider, market data, or model was accessed.

The six checked scenarios passed: password clears on login; authenticated screener query automatically requests snapshot persistence and the full 120-base/42-hit denominator; history list uses text rendering for untrusted source strings and shows `caller_declared_unverified`; logout clears the rendered archive and does not persist browser storage; archive failure is not displayed as saved; desktop/mobile layouts have no horizontal overflow at 1280x900 and 390x844. No page errors. This covers the current fragment and JS with mocked APIs; it does not constitute deployed full-app browser E2E, actual Robyn authentication/tenant isolation, or source-provenance acceptance.

Artifacts are under `lab_tmp/c6_chromium_daily_20261103/candidate-run-02/`. The first exploratory screenshot run used an incomplete CSS fragment and is retained under `candidate-run-01`; it was not used for visual acceptance. After switching to the two actual desktop CSS files, the inspected screenshots are `candidate-desktop.png` and `candidate-mobile.png`; the result manifest says synthetic data and caller-declared provenance. Test output: `CHROMIUM_C6_CANDIDATE_SNAPSHOT_SMOKE_PASSED scenarios=6`.

SHA-256:
- Browser harness: `tests/browser_c6_candidate_snapshot_smoke.py` — `09a6158eca3e0dbf386fce4a30c06b7323225681e47fbc71a31859e2cebfd148`.
- Run log — `51700487ad6bc75b08ae94f96a641a97370d41176c95e022eaf719ec36a37df6`.
- Result manifest — `e8b8b7125480ae631873082fdbf93ab8d27e36aa52efdb4c1f353cf7af947813`.
- Desktop screenshot — `1f834901e7c01240c648a8b9730dc3cdb1b9634767c03bca0bd00d6d0a95c7b0`.
- Mobile screenshot — `8a26d4a52c61bd906536f9e4eba93a7c0395cc451389cfcf49d208d036d2f576`.


## Candidate snapshot browser acceptance — corrected scenario count — 2026-11-03

Corrected the browser harness's console summary, which previously hard-coded `scenarios=6` even though the result manifest contained seven checks. Re-ran the current harness as a fresh isolated Docker run (`candidate-run-09`). It now reports `CHROMIUM_C6_CANDIDATE_SNAPSHOT_SMOKE_PASSED scenarios=7`; the result manifest lists seven scenario IDs and `status=passed`. All earlier runs, including the stale-count run-08, remain preserved.

Run-09 used the pinned Playwright image `mcr.microsoft.com/playwright/python:v1.64.1-noble@sha256:330d401ae23c905896a0c26c66c36fc971b621519e7b11b435a8328d7bf6e031`, Docker `--network=none`, read-only source/root, UID/GID 1000, 1 GiB RAM, one CPU, pids limit 256, all capabilities dropped, no-new-privileges, and executable disposable `/tmp`. Dependencies were installed from the existing local wheelhouse with `--no-index --require-hashes`; no network, host Python, project service, production container, provider, account database, market data, or model was accessed. The actual screener button handler was exercised; all API responses were synthetic/intercepted. This is fragment/interaction acceptance only, not full-app/live API/auth/tenant-isolation acceptance or real source-provenance acceptance.

Artifacts: `lab_tmp/c6_chromium_daily_20261103/candidate-run-09/` (`run.log`, `candidate-result.json`, desktop and mobile screenshots). No page errors; mobile width check passed.

SHA-256:
- `tests/browser_c6_candidate_snapshot_smoke.py`: `21ed2e046b10611bc61df51aa18c25f96f7614f1ac0870789326e69bdf59ac47`
- `candidate-run-09/run.log`: `204ca5ba0a8e84ca1124a17d49fce8d7c690f064fda221541d6a78b3176c0668`
- `candidate-run-09/candidate-result.json`: `252356534aac039ed4b55c1665fcfcf8b5ea9d0fdc6fe6ed43a3b21bffb03d94`
- `candidate-run-09/candidate-desktop.png`: `0ebcbd559fb7f3574786272d0bdd81dfef5fea4d84274bdc256fcf8afcbdf809`
- `candidate-run-09/candidate-mobile.png`: `7a0242d694c47fd61540188ea179002e2e15c9db56d5a64598255d4be39b7bed`

No permission, network, or runtime setup blocker remains for this isolated browser harness. The major outstanding evidence gate remains authentic prospective forecasting evidence (historical point-in-time universe, contemporaneous predictions, mature outcomes and trusted timestamp/authorization); synthetic browser data cannot satisfy it.

Run-09 reproducibility receipt: `lab_tmp/c6_chromium_daily_20261103/candidate-run-09/receipt.json`, SHA-256 `91d31338c0b051f2ce6463783f1e84ee95becfc16631523959944b441309e4a6`. It records the exact template, CSS, JS, harness, wheel-lock, screenshots and logs hashes, the pinned image digest, and isolation settings. I visually inspected both saved screenshots after the corrected run; desktop layout is intact and the 390 px mobile layout has no horizontal overflow. This adds source-to-artifact traceability for the fragment test, but does not upgrade it to full-app acceptance.

## F3 read-only real-source stream integration — 2026-11-03

The DuckDB intake audit was `schema_verified` only and explicitly reports `acceptance_status=not_accepted`, source/license authenticity `not_confirmed`, and PIT membership `partial_not_proven`. While attempting a bounded stream, a concrete integration defect surfaced: upstream rows use `CN:SSE:<symbol>`, but the stream reader accepted only `CN:SHSE`/`CN:SZSE` and would reject valid Shanghai-source IDs. Updated the allowlist to accept the upstream `SSE` spelling without rewriting it, and added a regression proving the original ID is preserved and all unknown-source/effect statuses remain fail-closed.

Focused regression: `.venv-intraday\Scripts\python.exe -m pytest -q tests/test_c6_public_duckdb_stream.py` — **6 passed**. Then exercised the reader against the pinned local 1,001,402,368-byte DuckDB in read-only mode, `512MB` DuckDB memory limit, two-thread stream reader, external access disabled, batch size 2,000. The deterministic engineering sample was 50 lexicographically first IDs per source spelling (`SSE` and `SZSE`) active according to the source's `security_master` fields for the selected window; this is explicitly **not random and not independently PIT-verified**. For 2024-01-02 through 2024-01-31 it streamed the full requested denominator of **100 IDs / 2,200 rows** into JSONL (1,466,391 bytes); 0 missing-OHLC rows, 22 rows flagged `tradestatus=0`, and all 100 IDs have 22 rows. The flagged rows were preserved, not silently excluded. Output SHA-256: `88ea26a7a5ec6b7765d2733c5b06ee4d7f1bbad417d65918f940cfd1cb4ba905`; request SHA-256: `53bb2ab0cd57b6746433300020af8c32a529c1203ebd0cfa6667d0539cbc578f`.

Artifacts: `lab_tmp/c6_public_data_intake_20261103/integration-20261103-01/selection.json`, `bars.jsonl`, and `bars.jsonl.receipt.json`. Selection SHA-256 `281dedb3c38984c66d00b105b69a0a29d8236ed7082318bfca9ce8be6098b5a27`; stream receipt SHA-256 `a31db554f2e895e86c95243d65825e6ea8a272724ea549b2751274800bcb68b2`.

Source/test SHA-256:
- `scripts/research_c6_public_duckdb_stream.py`: `33057a48d96def2de5f6c4f3f4b07ecb038990ca1d3116d69b1711fa44150df2`
- `tests/test_c6_public_duckdb_stream.py`: `46f51ff53b1c9b87d98c57fbb1fdcaa1de47780f9effcd9368ac2606550641f4`

A first attempt to issue the read-only symbol query had a PowerShell quoting parse error before Python or DuckDB ran; the query was retried through a piped Python script and completed as recorded above. The real-source stream verifies the local reader against this pinned data artifact only. Because source receipts/license, independent exchange truth, complete PIT membership, corporate-action knowledge times, and feature availability are unresolved, its receipt correctly remains `acceptance_status=not_accepted`, `source_authenticity=not_confirmed`, `license_status=not_confirmed`, `pit_eligibility=not_proven`, and it is not eligible to support F4 accuracy claims.

## Upstream evidence review for the F3 intake database — 2026-11-03

Reviewed the upstream repository and its own source/restore notes: `https://github.com/noblechang/a-share-data`, `DATA_SOURCE_DECISION.md`, `README.md`, `RESTORE.md`, and `SHA256SUMS.txt`. The repository describes `FREE_DATA_v0`, coverage 2010-01-04 through 2026-09-24, 5,559 securities and 14,496,343 daily bars, and says its inputs are BaoStock, Tencent ETF quotes, AKShare cross-checks and exchange rules. The checked-in file list has no `LICENSE` file; the use statement says learning/research only but is not an explicit data license. The release checksums match the pinned local DuckDB and raw tar hashes, which proves artifact-byte consistency with the repository's published checksum list, not who generated the data or whether upstream source use/redistribution is authorized.

The repository describes a historical-membership method using a date-specific stock-list query plus list/delist interval reconstruction, but the local intake audit does not have source receipts or independent reconciliation for those histories, corporate-action knowledge time, feature availability, or a second independent market source. Therefore this GitHub artifact is useful for bounded parser/streaming/invariant tests only. It remains `license_status=not_confirmed`, `source_authenticity=not_confirmed`, `point_in_time_universe_status=partial_not_proven`, and `acceptance_status=not_accepted`; it is not used for a true F4 conclusion. The remaining blocker is evidence from the data provider/rightsholder or a separately trusted source package, not Docker, network reachability, or local permissions.

## Candidate snapshot save-on-query gate — 2026-11-03

Closed a product-contract gap: the screener had allowed an unauthenticated query and then explicitly reported it was not archived, contrary to the plan's query-then-save behavior. The C6 screener UI now blocks the query before the API call unless the user has logged in; after login it always sets `persist_candidate_query=true` and sends the authenticated request. Malformed JSON is also blocked locally rather than falling through to the original API call without an archive request. The lower-level API retains its explicit non-persistence compatibility path for non-product clients; this does not change the C6 product UI contract.

Focused verification:
- `node tests/test_c6_candidate_pool_ui.cjs` — **6 scenarios passed**, including unauthenticated query blocked before API and malformed request blocked before API.
- `.venv-intraday\Scripts\python.exe -m pytest -q tests/test_c6_candidate_snapshot_service.py` — **7 passed**.
- With `.venv-webui\Lib\site-packages` on `PYTHONPATH`, `.venv-intraday\Scripts\python.exe -m pytest -q tests/test_robyn_app.py -k 'c6_candidate_snapshot or screener_query_persists_complete_matches'` — **3 passed, 32 deselected**, covering the real Robyn route's complete-match persistence, auth requirement and account isolation.
- The initial pytest invocation through `.venv-webui` failed because that environment does not contain pytest; rerunning the same selection via `.venv-intraday` with the existing Robyn package path passed. No new environment installation was needed.

Current Chromium run `candidate-run-11` passed **8 scenarios**, adding `unauthenticated_query_blocked_before_api` to the real button-handler flow. It uses the actual desktop template/CSS, extracted current screener handler and C6 JS, but all API responses are synthetic/intercepted. This is browser interaction acceptance for the page fragment, not live full-app/API/deployed auth or data provenance acceptance. Receipt: `lab_tmp/c6_chromium_daily_20261103/candidate-run-11/receipt.json`, SHA-256 `114b545b15f77785f996fdaf15947634aef52b8eacb4224681919201c1455cbb`; run artifacts are in the same directory.

Updated source SHA-256:
- `webui/static/lumo_c6_candidate_pool.js`: `2b7cbc9f9943bc0692e560011b3734695a3b6f19151d0b01fac62b04091eb42a`
- `tests/test_c6_candidate_pool_ui.cjs`: `fe171f832574c7572e04e7aa3d9984bc28cdec7218d2faea265db8ed2604725c`
- `tests/browser_c6_candidate_snapshot_smoke.py`: `bc453cfa5cfc72af3b5922dcd40daccd294edace94d4fcd9c09e9fa0a15c4386`

The source/provenance status remains caller-declared and unverified. This UI change does not upgrade F3/F4 evidence or claim a real forecast result.

## Current C6 regression rerun — 2026-11-03

Ran the current development-tree regression after the latest candidate-query, F4 denominator/statistics, signed-schedule trust-policy, quote-clock and F3 stream changes. The bounded set comprised 26 Python modules covering candidate snapshot service; signed daily resolver/input/application/repository; F3 Docker-runner guard and market-data adapters; F4/F5 evaluators, preregistration and adapters; K-line and model runtime. Result: **221 passed, 1 skipped, 5 subtests passed in 17.36s**. The one skip is retained in the raw pytest log. No production service, provider, order/trading path, or production database was invoked.

The three standalone UI contract suites also passed: candidate pool **6 scenarios**, daily forecast **7 scenarios**, quote snapshot **2 scenarios** (15 total). Raw logs and hashes are preserved under `lab_tmp/c6_regression_20261103_1135/`:

| Artifact | SHA-256 |
|---|---|
| `pytest.log` | `173904ca2bf4ced509374819739c2cf0c4dbb39511e9b76fb16c3da7a92cc6a0` |
| `test_c6_candidate_pool_ui.cjs.log` | `bae22b67689fad6efbe1fdb4e7846ad6a00c9ec1143cde8791abb799ad246379b` |
| `test_c6_daily_forecast_ui.cjs.log` | `6f8ae2dceee5220b56b19d17c18a6e7f4067b6e2469c54708ffa0b7da8fe2f6d` |
| `test_c6_quote_snapshot_ui.cjs.log` | `ec87f2a71731427e7ed22f3fd55633ba26432151eacedd1fe0e9ef706f46c84e1` |

Two broader attempts are retained but **not counted as passes**: the first collection stopped because `test_c6_f4_extended_qlib_eval_helpers.py` imports Qlib, which is not installed in the host venv; the second set included the full `test_robyn_app.py` and reached 82% without a final pytest summary before interruption. Qlib was not installed into the host environment; its execution path remains the separate pinned, network-disabled Docker evidence recorded above. Full Robyn-file completion remains open; earlier focused route tests are separate evidence and do not change this aggregate result.

This regression validates code contracts and bounded synthetic/local fixtures only. It does not make the public DuckDB source eligible, establish point-in-time completeness or permission, prove post-close price provenance, load a real Kronos model, or confirm true Lumo forecast effectiveness. F4 real effect remains `not_confirmed` until trusted concurrent snapshots, admissible PIT data and the full preregistered 252-session window exist.

## Public Qlib archive quarantine audit — 2026-11-03

For an additional engineering-data candidate, downloaded the public Hugging Face dataset card/manifest for `joshuaxql/qlib_data`. Its own metadata declares MIT, an archive of 883,089,271 bytes, 71,487 members, and 2,957,288,869 expanded bytes. The card describes Tushare-derived daily/PIT fields. These are publisher declarations, not independent proof of upstream redistribution rights or the claimed point-in-time semantics; this source is quarantined and is not admitted for product/F4 effect claims.

Added `verify_public_zip_against_manifest` and `scripts/research_c6_public_zip_audit.py`. It checks the publisher-declared archive size and SHA-256, manifest file count/expanded-size bounds, safe relative member paths, duplicate/member inventory, encryption/symlinks, each member size and SHA-256, and ZIP CRC while reading each member in 4 MiB chunks. It does not extract files or load dataset contents into memory. Its report explicitly fixes publisher authenticity, redistribution rights, PIT semantics, product-source admission, and forecast effect to `not_confirmed` / `not_accepted`.

Targeted tests: `.venv-intraday\Scripts\python.exe -m pytest -q tests/test_c6_public_zip_audit.py` — **9 passed**. A prior iteration had 2 failing assertions after adding a manifest file-count gate; those failures are preserved in the command history, test expectations were corrected, and the final targeted run passed. The first test command used the system Python (no pytest); the project intraday venv supplied pytest without installing dependencies.

Source SHA-256:
- `research/c6_public_parquet_audit.py`: `2D83C5827DD1F4408DEC3AE787928D38D1870FA02BEE84D7902FBF270914F702`
- `scripts/research_c6_public_zip_audit.py`: `774239E06882D012E2CF02BC670AED884B68A52BFEFCCABD19550BDACD7B9A8A`
- `tests/test_c6_public_zip_audit.py`: `7E82A2F5B7EB09F84AB7CDBCA41AFBB5DC9363A81D17FB2471B1DFB84C17C22E`

The archive was streamed through the Docker Desktop proxy to the isolated `lab_tmp/c6_public_data_intake_20261103/hf-qlibdata-candidate/data-download-01/cn_data.zip`. The first connection timed out at 499,122,176 bytes; the partial was retained, resumed with HTTP 206, and the whole source hash was then verified. Final size is exactly 883,089,271 bytes and SHA-256 is `50d6fbb35634eb858f0e665e4811cbcbdcaccfba1d1e0084e8b7227deae17757`, matching the downloaded manifest. The manifest SHA-256 is `ec3c450ce17555a89cb657d3b80c5af12e196a75430864917b2cc63ae6965eba`.

The no-extraction archive audit completed successfully: **71,487/71,487 member files** and **2,957,288,869/2,957,288,869 expanded bytes** matched the manifest and ZIP CRC. Audit JSON SHA-256 is `2B45FEDA2D7472AD6094403CE13F5E6BF1FA9B489E301A8EDF05EA390477A023`; log SHA-256 is `BF299F380853C0CABDD40C7BDF1FD01FFA04BC6242C6A7A6F8F75F7CADB08115`. The inventory consists of 60,390 feature files, 11,055 financial PIT data/index files, 32 industry files, six instrument lists, two calendars and two metadata files. The public archive integrity check is complete. A later section records a small selected subset extraction and Qlib-reader smoke; the full archive remains compressed and no model evaluation was performed. Byte-perfect matching does not settle licensing/authenticity or PIT availability semantics and does not upgrade F4 to a true forecast-effect conclusion.

Final source SHA-256 after adding CLI progress output:
- `research/c6_public_parquet_audit.py`: `7EA2E5DB7E825C14733129B7D7F8601747ACBF257774F994E53D8211BF1A8826`
- `scripts/research_c6_public_zip_audit.py`: `A5F7BC9AD046EF4E81D3D3B3551E04D5C51A326C7ED64F0DB3C9A5D5C6F98D88`
- `tests/test_c6_public_zip_audit.py`: `7E82A2F5B7EB09F84AB7CDBCA41AFBB5DC9363A81D17FB2471B1DFB84C17C22E`

## Qlib public-bundle reader smoke — 2026-11-03

To test whether the candidate is consumable by Qlib without expanding its 2.96 GB contents, `scripts/research_c6_qlib_zip_probe.py` re-ran the full archive/member audit and extracted only `day.txt`, `all.txt`, `stock_basic.csv`, and the 11 manifested daily feature files for the first five symbols in the publisher's `all.txt`. The sample is deterministic and **not random**; it is retained under `lab_tmp/c6_public_data_intake_20261103/hf-qlibdata-candidate/qlib-probe-01/cn_data/` and is not an accepted product data source. The extracted subset contains 58 files / 2,000,610 bytes, with each extracted member rehashed against the manifest.

Ran `scripts/research_c6_qlib_zip_runtime_probe.py` inside the already reviewed, pinned F3 Linux image `lumo-c6-f3-synthetic@sha256:6bca33c0311b422565da1a36945cf7df8f3c427d67b7db70d1202c297493a04b` with Docker `--network=none`, read-only root, read-only `/data` and probe source mounts, non-root UID 1000, 512 MiB memory, one CPU, 64 PIDs, dropped capabilities and no-new-privileges. Qlib 0.9.7 loaded the real Qlib-format subset and returned **35 rows** for the 5 deterministic symbols across 7 exchange sessions, with all seven requested fields (`open/high/low/close/volume/factor/vwap`) non-null for all 35 rows. Result status is `qlib_data_reader_smoke_passed`; it contains no forecast, label, model inference, trading or portfolio artifacts. Thus this verifies the Qlib file-format/reader integration only, not the claimed PIT semantics, source license, source authenticity or predictive effect.

An initial exploratory attempt with a separately installed `pyqlib/qlib_image_stable` image failed at import because its `qlib.data._libs.rolling` extension was absent. No application source was changed for that failure; retrying with the repository's already accepted Qlib 0.9.7 image passed. The failed attempt is retained in this implementation record.

Probe artifacts and SHA-256:
- `scripts/research_c6_qlib_zip_probe.py`: `48F2E408C3BDAE3948BA751C05FF1FA7DD0EC15D6816F76B72BA03A908F8DFB4`
- `scripts/research_c6_qlib_zip_runtime_probe.py`: `960A27EAAF83A7EB847B6CFF87C837C2A7B7D619700B9BBEE10920E21C0DC532`
- `qlib-probe-01/probe.json`: `F668BE8D80ED2FDBDDF7C664136C72EDD25F09121AD88FF8F4CEFDE53793E2F7`
- `qlib-probe-01/qlib-read-run-01.log`: `757E24D9DB8B0DCAB1033C3ED82EBD6C32D1B7090293A36357A5839BC0332A82`
- `qlib-probe-01/qlib-read-result-01.json`: `66671FE05A7E1D486C42DEAD432837639BA0EAA7783309E899917230C3CAF1DD`

F3's public Qlib-format **reader smoke** is now reproducible and has passed against a small archive subset. This does not change the F3 acceptance boundary for real source admission and does not count toward F4's 252-session prospective confirmation. Forecast effect remains `not_confirmed`.

## Full-package internal structure audit — 2026-11-03

Added `research/c6_qlib_public_structure.py`, CLI `scripts/research_c6_qlib_public_archive_audit.py`, and focused fixture tests in `tests/test_c6_qlib_public_structure.py`. This audit first verifies the complete ZIP against the publisher's manifest, then streams/reads the small metadata members to compare calendar, `stock_basic`, `instruments/all.txt`, daily-feature symbols, PIT finance file pairs and declared counts. It does not extract the full archive, admit the source, infer forecast effects, or claim independently proven point-in-time semantics.

The complete internal structural pass reported `structure_status=discrepancies_reported` (not accepted): 4,067 calendar sessions (2010-01-04 through 2026-09-30); 5,557 `stock_basic` codes; 5,493 instrument interval rows; 5,490 daily-feature codes; and 5,527 PIT-financial codes. The archive manifest's own declared counts match its corresponding file inventory, and all audited date intervals, calendar ordering, daily-feature field coverage, and PIT data/index pairs passed their local checks. Cross-table differences remain: 64 `stock_basic` codes are absent from `all.txt` (set SHA-256 `cf536ba9bf3de8b4fef1abcaebab0dffe343a86cce55e0b1b4ec73ddd104ba9f`); 3 `all.txt` codes have no daily feature files (`000787.SZ`, `000805.SZ`, `600003.SH`, set SHA-256 `c7c4be5045e60addffb7e21d4d10731a5d0cb94801a27659e1a298f0ba837415`); 38 PIT-financial codes are absent from `all.txt` (set SHA-256 `f234e54a4331b8e0f36953499db7f65b0aa090433004d629e78f3994b89a8f2b`); and 30 `stock_basic` codes have no PIT-financial files (set SHA-256 `868df00b687553cd3c612010fc1543aa3a4d1b5105e1cda60bd24b3712a7f77d`). These can reflect legitimate delisting/coverage distinctions, but no authoritative mapping/reason evidence was available, so they remain unresolved rather than silently reconciled.

Verification: `.venv-intraday\\Scripts\\python.exe -m pytest -q tests/test_c6_qlib_public_structure.py tests/test_c6_public_zip_audit.py` — **11 passed**. Real archive report is `lab_tmp/c6_public_data_intake_20261103/hf-qlibdata-candidate/structure-audit-01/structure.json` (SHA-256 `12E813B5723A55547CBC2BF58E9ACE22541FB19A232B52320F76C2C4379AF461`); log SHA-256 `94E5F25EDED6101013C5A94BAE0E160F241B5A322CBABB8962DFB004341D9FAA`.

Source/test SHA-256: `research/c6_qlib_public_structure.py` `00EC2F51336A178971F0D6F785880B147DA6ED6FB294BCE370686404F6516B83`; `scripts/research_c6_qlib_public_archive_audit.py` `5C3D8AD64DBCF72FAE2006FEF0FEBE3574F13D8341DE1B449242F5F7F558C02D`; `tests/test_c6_qlib_public_structure.py` `1567A34F58AA0FEE50A45811904064701D40127CDD58F3D74DF8800DDE146093`.

This audit is a local internal-consistency check only. Redistribution rights, publisher/source authenticity, actual PIT membership semantics, feature availability times, corporate-action knowledge times and forecast effect remain `not_confirmed`; F3 admission and F4 true-effect acceptance remain incomplete.

## Kronos-mini real-weight CPU smoke — 2026-11-03

Built `lumo-kronos-mini-smoke:20261103` from pinned Python 3.10.22 Linux base, installing 26 hash-locked wheels offline (`pip check` passed). Downloaded official `NeoQuasar/Kronos-mini` revision `f4e68697d9d5aed55cef5c96aabc3376bcad9f81` and tokenizer revision `26966d0035065a0cae0ebad7af8ece35bc1fb51c`. The container mounted repository model source and both artifacts read-only, disabled networking, ran as non-root with 4 GiB memory/2 CPU limits, and inferred three future daily rows from a 64-row synthetic fixture. Result `SMOKE_PASS`; log SHA-256 `493914732FCA9DA93E33D13D6A818A15C073AD461CCD8FEBA940BF1307037EA7`; detailed artifact and source hashes in `docs/research/c6/C6_KRONOS_MINI_CPU_SMOKE_20261103.md`.

Scope remains a model/runtime compatibility smoke, not route/UI end-to-end integration, market-data validation, F4 accuracy, or C6 acceptance. The Linux signed evidence resolver, permitted authoritative PIT/source data, contemporaneous Lumo forecasts and mature labels remain unprovided; real effect stays `not_confirmed`.

## Pinned Kronos product-loader follow-up — 2026-11-03

The development `kronos-mini` profile now declares official HF model/tokenizer revisions and matching artifact-tree SHA-256 values. `load_model_payload` supports the paired environment variables `LUMO_KRONOS_MINI_MODEL_DIR` / `LUMO_KRONOS_MINI_TOKENIZER_DIR`; unset means legacy ModelScope behavior, one-sided configuration or hash mismatch fails closed. Artifact-tree hashing excludes downloader `.cache` and uses normalized POSIX relative-path ordering, verified equal on Windows and Linux. Model identity records artifact source plus both revisions and content hashes.

Verification: `tests/test_model_runtime.py` **12 passed**; `test_formal_kronos_route_uses_only_loaded_server_model_identity` **1 passed, 34 deselected**; `node tests/test_c6_daily_forecast_ui.cjs` **7 scenarios passed**; `py_compile` passed. The Linux Docker integration invoked actual `load_model_payload` and `run_kronos_daily_bars` with pinned official artifacts and produced three finite rows from a synthetic input, network disabled, model/source mounts read-only, non-root, 4 GiB memory and 2 CPU limits. Raw log: `lab_tmp/c6_kronos_mini_runtime_20261103/runs/attempt-04-app-loader-integration.log`, SHA-256 `BCDAE8F19551FE8B861DAF691EFE26A7591BC91FF9D13338F8FEB712C994C417`.

Source SHA-256: `webui/services/model_runtime.py` `8752BA3575543FAFA3A031BCE883BC906B49D4D1ADD0EEC63EF2BA6512AA59E8`; `webui/core.py` `3AE285490770CF0FA77DCE06555077E48A9213603D4FF85BF0DDE44062820749`; `tests/test_model_runtime.py` `86458D6B0AF172AC31713849DA3681415594EF6F2215A7284666F61C4BF1DCB8`.

This is product loader/service-adapter evidence, not a full browser-to-HTTP formal prediction run. The HTTP route still depends on the Linux root-pinned signed evidence resolver files described in `C6_DAILY_SIGNED_EVIDENCE_BUNDLE_V1_20261103.md`; they are not provisioned on this Windows development host. The public Qlib dataset remains quarantined for source/license/PIT discrepancies. Accordingly F3 source admission and F4 effect remain unaccepted / `not_confirmed`.

The stock-analysis daily forecast panel now includes an explicit `加载 Kronos-mini` action calling `/api/load-model` with CPU mode. Formal archive prediction stays disabled until that endpoint returns `success=true` and `daily_archive_ready=true`; failed or incomplete model load keeps it disabled and reports the reason. Logout clears the page's model-ready flag, so reauthentication requires a fresh explicit load before formal forecasting. Browser preview remains B0/B1 and continues to send no browser bars to the formal route.

Verification after this UI change: `tests/test_c6_daily_forecast_ui.cjs` **9 scenarios passed**, including HTTP-200-without-archive-fingerprint stays disabled; focused Robyn formal Kronos route **1 passed, 34 deselected** (used `.venv-webui\Lib\site-packages` with the intraday pytest runner); `py_compile` passed for model runtime/core/model tests. A first route test invocation omitted the Robyn environment path and errored during fixture setup (`ModuleNotFoundError: robyn`); the corrected invocation passed. This is fragment/UI contract plus route contract evidence, not a live browser/server run.

UI follow-up SHA-256: `webui/static/lumo_c6_daily_forecast.js` `307199469509F6AC6EA03A1EDCBD37FFB4B7079B7D9819E55F704C03C7079F7C`; `webui/templates/stock_analysis_home.html` `DA9603F6C77FF5E5E4412E2396101B7A413B85A284064690BD62A3A460BFC0C4`; current `tests/test_c6_daily_forecast_ui.cjs` `94429C42C048C131BE6158664CCA19CC7C11968FCEB6ED8E949178C60E56247D`.

## C6 model-load auth follow-up

The daily forecast panel now loads Kronos through authenticated `POST /api/c6/model/load`, sending the in-memory bearer token. The new route validates the C6 session, limits the request to the pinned `kronos-mini` CPU profile, and binds `user_scope` while loading. It returns 401 without a valid session and 422 for unsupported profiles. The legacy `/api/load-model` route is unchanged. The UI disables model loading while logged out, disables formal forecasting until both authenticated model load and artifact identity succeed, and clears model readiness on logout.

Verification: `tests/test_robyn_app.py -k 'c6_model_load_requires_auth_and_limits_profile or formal_kronos_route_uses_only_loaded_server_model_identity'` — **2 passed, 34 deselected**; `tests/test_c6_daily_forecast_ui.cjs` — **9 scenarios passed**; route/test `py_compile` passed. These are isolated route/UI contract tests, not a live app/model server run. Source hashes recorded below.

Source SHA-256: `webui/robyn_app.py` `5FF074D41DC545A438B6FDD46C815ACBBD575360F055B88B302DE445FF4B968B`; `webui/static/lumo_c6_daily_forecast.js` `5F2FCB38888BA952F02560991E0E16F11120509261A6F04120E51EE985F8ED48`; `tests/test_robyn_app.py` `8B261CF43D2227BA30FF9A57048CD56E5E0A664DF60E5458FDEEC232020AFFA9`; `tests/test_c6_daily_forecast_ui.cjs` `8BEEAC6A4525769F62245F572B7B39856B47732482AE273DF45D0CA3309FE55F`.

Combined final directed regression for the model-load slice: `tests/test_model_runtime.py` **12 passed**; authenticated C6 model-load + formal Kronos route **2 passed, 34 deselected**; daily-forecast UI **9 scenarios passed**. All three commands completed in the same final run. This confirms local code contracts only; it does not provision the signed Linux evidence bundle or change the external F3/F4 status.

## Offline pinned model installation

Added `scripts/install_c6_kronos_mini.py` and `webui/services/c6_model_artifact_installer.py`. The CLI copies the two already-downloaded artifacts into the configured Lumo user root at `models/c6-pinned/`, excludes downloader `.cache`, verifies the expected content-tree hashes before and after copy, stages to unique temporary directories, and refuses to overwrite an existing installed model. It makes no network request. `load_model_payload` now automatically prefers these installed pinned directories when both exist; if only one exists it fails closed. Explicit `LUMO_KRONOS_MINI_MODEL_DIR` / `LUMO_KRONOS_MINI_TOKENIZER_DIR` overrides remain supported; when neither the pinned install nor env paths exist, legacy ModelScope behavior remains for compatibility.

Executed the CLI with `KRONOS_USER_DIR` set to an isolated `lab_tmp/c6_model_install_smoke_20261103/user-root`; it installed 8 files totaling 32,304,418 bytes and reported both pinned tree hashes. It did not touch AppData or the normal user root. `tests/test_model_runtime.py` **13 passed**, including offline install then load through the pinned default user-root paths; `py_compile` passed for installer, CLI, runtime and tests.

Source SHA-256: `webui/services/model_runtime.py` `29F256EC0D417164F4B15F6A4AF9D58F142B8DA5B9718C5526E3C84F6F199AF9`; `webui/services/c6_model_artifact_installer.py` `BEB0DF82F48774011FA035AB4F66308040A3D5970BC1BD2BC73D0157FF27B49E`; `scripts/install_c6_kronos_mini.py` `68B40631824B69BE31E9657C5709E99A8971BC42FAD5086E001C7A9B072C40A5`; `tests/test_model_runtime.py` `E9B4C563611CC299635E3AE1043E40364C69D883F14FD04E9807241A0D58711C`.

## Current daily-forecast Chromium integration acceptance — 2026-11-03

Updated `tests/browser_c6_daily_smoke.py` to exercise the current authenticated Kronos model-load action before enabling formal forecast. The isolated Chromium run now verifies login clears the password, account evaluation sends the in-memory Bearer token, `/api/c6/model/load` receives exactly `{model_key: kronos-mini, device: cpu}`, the server-ready response enables formal-run, and a synthetic trusted-source rejection leaves forecasts unrun/unarchived. Logout disables evaluation. Browser storage remains empty, no page errors occurred, and the formal request contains only symbol/date range/model (no browser price rows).

Run `lab_tmp/c6_chromium_daily_20261103/daily-run-05/` passed using the pinned Playwright image `mcr.microsoft.com/playwright/python:v1.64.1-noble@sha256:330d401ae23c905896a0c26c66c36fc971b621519e7b11b435a8328d7bf6e031`, `--network=none`, read-only root/source/wheelhouse, non-root UID/GID 1000, 1 GiB memory, one CPU, 256 PIDs, dropped capabilities, and no-new-privileges. Python wheels came only from the pre-existing local hash-pinned wheelhouse. The current daily forecast JS and actual template fragment were mounted read-only; all API replies were synthetic/intercepted. The 1280×900 and 390×844 screenshots were visually inspected; no mobile horizontal overflow. This is browser UI/API-contract acceptance with mocked APIs, **not** a live Robyn server, actual authentication/account storage, model inference, or qualified data-source acceptance.

Focused code regression: `tests/test_model_runtime.py` — **13 passed** (includes offline artifact install/load and pinned identity); `tests/test_robyn_app.py -k 'c6_model_load_requires_auth_and_limits_profile or formal_kronos_route_uses_only_loaded_server_model_identity'` — **2 passed, 47 deselected**; `node tests/test_c6_daily_forecast_ui.cjs` — **9 scenarios passed**; `py_compile` passed for runtime, installer, CLI, Robyn route and runtime tests. The two pytest selections were run separately so the model-runtime denominator is not suppressed by the Robyn `-k` filter.

Hashes: harness `tests/browser_c6_daily_smoke.py` `F36938FB42D3D99A29053AD7D28918785CA65A9A5BC439423C741B8E9D6DF169`; daily JS `webui/static/lumo_c6_daily_forecast.js` `5F2FCB38888BA952F02560991E0E16F11120509261A6F04120E51EE985F8ED48`; template `webui/templates/stock_analysis_home.html` `DA9603F6C77FF5E5E4412E2396101B7A413B85A284064690BD62A3A460BFC0C4`; model runtime test `tests/test_model_runtime.py` `E9B4C563611CC299635E3AE1043E40364C69D883F14FD04E9807241A0D58711C`; browser run log `8BD03519449D97A9D7EA88800D9EF51D5119B5CF4A86C7A17874E9A7DC43A76F`; result `E9AE38672BE02D5EAFEFE5CD001AB8C68932C2098EE1BEEADDBF6D994234C03F`; desktop screenshot `6A0D3FC872567EBFB1B27579D1969A190BD47A7878C46DF213E165E2C99ABFCE`; mobile screenshot `0BDF937F561296116CA529ACAD56E7806C45DBC783952AB404C52595ACDDDEDB3`.

This closes the current synthetic Chromium fragment interaction/visual check for the model-load and evaluation controls. It does not change any external acceptance boundary: the signed trusted daily-evidence bundle is not provisioned, public F3 sources remain research-only, qualified after-close quote provenance is absent, contemporaneous forecast history is absent, and the 252-session prospective effect period has not elapsed. Therefore F3 source acceptance and F4 true Lumo forecast effect remain unaccepted / `not_confirmed`.

### Desktop and status-text overflow assertion — run 06

Added desktop document-width and status-paragraph width assertions to the Chromium harness. Re-executed the same isolated flow as a new immutable run. **Passed** at 1280×900 and 390×844: no horizontal overflow, status text fits its box, no page errors, and all seven expected routes were intercepted. The fresh screenshots were visually inspected. All preceding run-05 artifacts remain unchanged.

Receipt: `lab_tmp/c6_chromium_daily_20261103/daily-run-06/receipt.json`, SHA-256 `A0268AC33400ABD163C29F36F9DF1E61A1C675DA34FA67251C3754554417A0EC`. Harness SHA-256 `F44146BCE9D5CAABB0E296370AD69CA751E3A2FEF98092B4AA86C41C0405554F`; run log `8BD03519449D97A9D7EA88800D9EF51D5119B5CF4A86C7A17874E9A7DC43A76F`; result `E9AE38672BE02D5EAFEFE5CD001AB8C68932C2098EE1BEEADDBF6D994234C03F`; desktop screenshot `6A0D3FC872567EBFB1B27579D1969A190BD47A7878C46DF213E165E2C99ABFCE`; mobile screenshot `3C59986272FC1D74578E9CB543C2DB6DEA525C1BD2292408181002320C4FD966`.

## Quote-display / forecast-input browser boundary — run 10

Extended the same isolated Chromium harness to include the actual `c6QuoteSnapshot` template section and quote-rendering JS. A synthetic quote deliberately carries `forecast_input_allowed=true`; the card still displays `post_close_verified=false` and `预测输入：禁止`, HTML-escapes the untrusted provider label, and leaves the quote object unchanged. The browser submits the full daily payload to the explicitly unarchived B1 preview, while the displayed preview anchor comes from the mocked daily close (10.00), not the quote (99.99). The formal Kronos route remains separate and its synthetic trusted-source rejection creates no forecast or archive. Chromium passed **12 enumerated scenarios** at desktop/mobile widths with no page errors or horizontal overflow.

Focused code regression also passed: `tests/test_daily_forecast_preview_service.py tests/test_kline_service.py` — **26 passed**; `node tests/test_c6_quote_snapshot_ui.cjs` — **2 scenarios passed**; browser harness `py_compile` passed. Raw logs and test-source hashes are included in the receipt.

`daily-run-10/receipt.json` SHA-256 `5B5CAE468DB31650F7BFA6CF373DEAE9E9ACCD9EB66E461CE708FD973DAD9337`; run log `E97E9E85EBA6D17055D9E76C9DE544F8F3A9EF3A0FC43536B760B7B8008F31A5`; result `D99EF51F90A47C26C68AD1B9C6758383478DEAD5DBCA2DDA74E7E47B0CC5E3A4`; desktop screenshot `41BF83E2A5125FA7155C6E7A79CFF4D756A3778486B3B1E0AAE1854882A01C71`; mobile screenshot `BF6CB7BF9D1C6CBFBC28BB9DA9917FE435A44FBE2E2292BDFC3098593C9524F`.

The first two attempts remain recorded: run 07 omitted the quote payload's `quoted=true` envelope flag; run 08 asserted HTML entities against DOM text rather than `innerHTML`. These were fixture/assertion defects, not application failures; run 09 corrected them and passed the full interaction, and run 10 adds the enumerated checks and receipt. This still proves only synthetic UI/input separation. It does not verify a real provider's after-close semantics, quote accuracy, licensed source provenance, or F4 forecast effectiveness.

### P3/F2 status rendering assertion — run 13

Extended `tests/browser_c6_daily_smoke.py` with browser assertions that the actual preview status shows the P3 `daily-close-target-v1` → F2 `close-session-return-v1` structural crosswalk while also displaying `P3/F2证据 not_confirmed` and `准确率仍未确认`. This guards against a UI that either hides the version mapping or overstates its evidence status.

The first new attempt (`daily-run-12`) failed only because the expected string used an ASCII closing parenthesis instead of the actual Chinese full-width `）`; the captured DOM showed the correct text. The attempt and its log are retained. Corrected run (`daily-run-13`) passed **13 browser scenarios** in the pinned Chromium image with Docker `--network=none`, read-only source/wheelhouse/rootfs, non-root UID 1000, 1 GiB RAM, one CPU, 256 PIDs, dropped capabilities and no-new-privileges. Desktop and mobile screenshots were inspected; there was no horizontal overflow or page error. All API replies remain synthetic/intercepted; this does not validate a live Robyn route, a real account session, forecast data provenance or predictive effect.

Run artifacts and SHA-256:
- `tests/browser_c6_daily_smoke.py`: `DFCA3964B55635D4B037EADA41F2B5033B2A75D5E7E5A2442EE3871EEB03E9B8`
- `daily-run-12/run.log` (retained assertion failure): `CA6B5D0FA126AE7A0DB6024FAF2C81E634092609F8B19BC40BF90E81D797809F`
- `daily-run-13/run.log`: `8D9A479B62F8EF02DD218CFF0C09E73519E7A04663B3DD284A921EDFD1AAF3C9`
- `daily-run-13/result.json`: `0327920DDBD8B6969083B6F0655FC445416F3381D5B64F4585E5C4BA97502300`
- `daily-run-13/receipt.json`: `25B96C5D1A62F6795739B55673506B3D93B04825B2FD311FF9D99F4D4E9DBFC5`
- `daily-run-13/daily-desktop.png`: `41BF83E2A5125FA7155C6E7A79CFF4D756A3778486B3B1E0AAE1854882A01C71`
- `daily-run-13/daily-mobile.png`: `BF6CB7BF9D1C6CBFBC28BB9DA9917FE435A44FBE2E2292BDFC3098593C9524F`

The change is limited to the browser harness; application template/JS hashes are unchanged from run 10. This closes the missing rendering assertion for the P3/F2 crosswalk only. Phase 2 remains partially accepted because formal server prediction still fails closed until trusted evidence resolver inputs are provisioned and independently accepted; F3 source admission and F4 real forecast effect remain unaccepted / `not_confirmed`.

## Authenticated model-load stale-session race — run 14

Review found a session race in the daily UI: if the user logged out while `/api/c6/model/load` was pending, a late successful response could restore `serverModelReady` in the page. The formal button still required a login, but a subsequent login could inherit the stale ready flag. The model-load handler now captures its bearer token and a monotonic request sequence, checks both after the response and on exceptions, and only its current request may update button state. Logout increments the sequence and clears readiness; successful login also starts with readiness false.

Regression evidence:
- `node tests/test_c6_daily_forecast_ui.cjs` — **10 scenarios passed**, including deferred load → logout → late success ignored → re-login still requires a new model load.
- `.venv-intraday\\Scripts\\python.exe -m py_compile tests\\browser_c6_daily_smoke.py` — passed.
- Pinned offline Chromium run `daily-run-14` — **14 scenarios passed**, exercising the real page fragment/JS and the stale-response race with all API endpoints synthetic/intercepted. Docker was `--network=none`, read-only root/source/wheelhouse, UID 1000, 1 GiB, one CPU, 256 PIDs, no capabilities and no-new-privileges; no page errors or horizontal overflow.

Hashes:
- `webui/static/lumo_c6_daily_forecast.js`: `9C98A497230D04278ACC7D491A3C6C2AD428E90C109829B3F16010EBAFC0F2CB`
- `tests/test_c6_daily_forecast_ui.cjs`: `426A0758E3756C0C6EDCD91777619CC3A2FC0BBC82CA19C51948F5162DC44710`
- `tests/browser_c6_daily_smoke.py`: `1D46F0BFF2D761EE7EFC6491C6303E0E13704563B34B88D888250F55958A55DC`
- `daily-run-14/run.log`: `E518849FA5F3F92340616AB4DDA3BC474B1915EFBFBD7A91B69A281603B9BD87`
- `daily-run-14/result.json`: `A3E2E94C508B981357FF149C1644E189A31C73DC1988CB9CE02361C8F6A6FA30`
- `daily-run-14/receipt.json`: `191F4E85C128AE6177984E59CD43D5E5A587CF3BD86EEA967050CBBEF7F8C363`
- `daily-run-14/daily-desktop.png`: `41BF83E2A5125FA7155C6E7A79CFF4D756A3778486B3B1E0AAE1854882A01C71`
- `daily-run-14/daily-mobile.png`: `BF6CB7BF9D1C6CBFBC28BB9DA9917FE435A44FBE2E2292BDFC3098593C9524F`

This closes the identified stale-session UI race, not the full daily-forecast route acceptance. The browser/API responses are fixtures; signed trusted-source resolver provisioning, F3 source admission and F4 real forecast effect remain unaccepted / `not_confirmed`.

## Robyn multi-value Authorization regression — 2026-11-03

Added a focused regression using Robyn 0.88.0's actual `Headers` container. Two separately appended `Authorization` values remain visible through `get_all("authorization")`, and `resolve_c6_request_identity` rejects them as `authorization_header_ambiguous`; it does not select either caller's token. This supplements the earlier fake-header unit cases and verifies the framework container used by C6 route handlers. It does not test an external reverse proxy's duplicate-header normalization.

Verification: with `.venv-webui\Lib\site-packages` exposed to the existing pytest runner, `tests/test_c6_request_auth.py` — **5 passed**.

Hashes: `webui/services/c6_request_auth.py` `01091D9669449BBD5BEFCD77471B31E3195D73C8D6FF452B2E3BAA44D15DC4DD`; `tests/test_c6_request_auth.py` `D2488D1A395F3193974C916FE47935B13ED54EC67D9FD77212F6775BC6A752ED`.

This closes only the Robyn in-process duplicate-header parser check. It does not close C6's source admission, route/browser end-to-end evidence, or forecast-effect requirements.

## Candidate-query route to real snapshot-store readback — 2026-11-03

Strengthened the focused Robyn route test: it no longer replaces `C6CandidateSnapshotService.save_query` with a fake. The test injects only a deterministic screener result, sends it through the actual `/api/screener/run` route, writes through the account-scoped real JSON snapshot store under a temporary user root, then reads the entry through the authenticated list/detail routes. It verifies the persisted SHA-256 matches the response, all 120 base decisions survive the UI display limit of 10, the 42/78 included/excluded denominator is preserved, and provenance remains `caller_declared_unverified`.

Verification: with the same Robyn 0.88.0 test dependency path, `tests/test_robyn_app.py -k screener_query_persists_complete_matches_before_display_limit` — **1 passed, 35 deselected**. This is route plus real-store integration using a deterministic screener fixture; the market-data filtering itself remains covered by `tests/test_stock_screener_service.py` and is not re-run here.

Changed test SHA-256: `tests/test_robyn_app.py` `716AED7AEEC06491522272F017A316020B836293747540BE96D4E4728C81ECA4`.

This improves the stage 1 archive-path evidence. Browser APIs and source data are still synthetic/unverified, so it does not upgrade F3 provenance or F4 real-effect status.

## F3 upstream Qlib data-source recheck — 2026-11-03

Rechecked the upstream Qlib README and initialization guide. The README says its official dataset is temporarily disabled, points users to a community-contributed archive, and states the dataset was collected from Yahoo Finance and may be imperfect; the initialization guide repeats the Yahoo provenance and recommends preparing higher-quality data when needed. This supports the existing quarantine decision: successful Qlib parsing/runtime compatibility is not proof of a licensed, authoritative point-in-time A-share universe or complete corporate-action/availability-time evidence. No dataset was admitted and no downloaded data was changed in this review.

Sources:
- https://github.com/microsoft/qlib/blob/main/README.md (Data Preparation section)
- https://github.com/microsoft/qlib/blob/main/docs/start/initialization.rst (initialization/data provenance note)
- https://huggingface.co/datasets/joshuaxql/qlib_data/tree/main (dataset page currently labels the repository MIT; that label alone does not establish upstream market-data redistribution rights or PIT completeness)

Status remains unchanged: F3 source acceptance and F4 true forecast effect are unaccepted / `not_confirmed`; the public archive remains research-only.


### Candidate snapshot/filtering regression sweep — 2026-11-03

Re-ran the targeted persistence/filtering regression after strengthening the Robyn route test to use the real account-scoped JSON snapshot store. Command: `pytest -q tests/test_c6_candidate_snapshot_service.py tests/test_stock_screener_service.py tests/test_robyn_app.py -k 'candidate_snapshot or screener_query_persists_complete_matches or snapshot_capture_is_not_included'` with the existing Robyn dependency directory on `PYTHONPATH`. Result: **11 passed, 58 deselected**. Coverage includes snapshot save/list/detail and denominator/hash integrity, the real `/api/screener/run` → persisted snapshot → authenticated list/detail route flow, plus the rule that snapshot capture metadata does not leak into the normal screener response.

This is focused code/contract evidence using deterministic local fixtures; it does not establish live-market source authenticity, point-in-time universe correctness, or forecast effectiveness. F3/F4 remain unaccepted / `not_confirmed`.

Test hashes at this run: `tests/test_c6_candidate_snapshot_service.py` `C5DFB9E7AA2E4AD52F69F7A3C7D9092F48EF84BDD73903323CA010BF5A73A602`; `tests/test_stock_screener_service.py` `DF633D578FF40F19772C17BA53D3B7DC8DF20DFAC5BC5A2BC5941C34038C413C`; `tests/test_robyn_app.py` `716AED7AEEC06491522272F017A316020B836293747540BE96D4E4728C81ECA4`.

### F2 evidence-admission and P3 adapter regression — 2026-11-03

Ran the focused F2 validation set: `tests/test_c6_daily_input_admission.py`, `tests/test_c6_daily_evidence_resolver.py`, `tests/test_c6_p3_adapter.py`, and `tests/test_daily_forecast_application_service.py`. Result: **35 passed, 2 subtests passed**. This covers fail-closed input admission, signed-evidence resolver contract, P3/F2 structural mapping and the daily-forecast application service using the current local test fixtures.

Source hashes: `webui/services/c6_daily_evidence_resolver.py` `3DC72FA831685AB73DCFE0F982848694F39920882BB28FDBB289FE8B1FF0095D`; `webui/services/daily_forecast_application_service.py` `B076AC2850D24FBFE04B698C7E66144B04799381DF457BFF23A81B0437E083FA`. Test hashes: `tests/test_c6_daily_input_admission.py` `FC7D661CB75941F7AA7D1745999560B730B8E1C9F3D86D7AFBE183B2961C174B`; `tests/test_c6_daily_evidence_resolver.py` `9C9EF2C0BD0FA958D92197FFE03217974902C11F187E1CFF73B634826BAE660C`; `tests/test_c6_p3_adapter.py` `D91CF0EA5D6C9D00A189268A1FAC7C643A8CF5DF425713335E7918F4FB1950ED`; `tests/test_daily_forecast_application_service.py` `4BC55225F3107608130A65B008F11AB3D7C2440A6BE6658069A2BCC86C062FAF`.

This is local contract evidence, not proof of actual market-source admission, deployed UI/API wiring, or true forecast effectiveness. The signed evidence bundle remains unprovisioned; F3/F4 are still unaccepted / `not_confirmed`.

### F3 local public-data candidate re-audit — 2026-11-03

Read-only review of the current intake receipts confirms that available files are engineering candidates, not an accepted source:

- `ashare_pit.duckdb` is 1,001,402,368 bytes with 14,496,343 daily-bar rows (2010-01-04 through 2026-09-24). The capped structural audit reports three rows missing OHLC, partial/unproven corporate-action/calendar evidence, PIT membership only partial/unproven, and no source receipts/license, feature-availability proof, or independent market-source validation. Acceptance remains `not_accepted`; license and source authenticity remain `not_confirmed`.
- The Qlib-format ZIP integrity audit verified all 71,487 members / 2,957,288,869 expanded bytes against the publisher manifest. Its separate structure audit still finds cross-table universe discrepancies (including 64 `stock_basic` codes absent from `all` instruments, 30 `stock_basic` codes without PIT-financial entries, and three instruments without daily features). The hosting archive's MIT label does not establish rights over underlying Tushare-derived data; redistribution and product-source admission remain unaccepted.
- The newer `chenditc` manifest describes a 2026-11-02 release but the local archive is only `qlib_bin.tar.gz.partial` (3,252,264 bytes versus declared 570,316,890 bytes); it is not a complete dataset and is not used for evaluation.

Evidence SHA-256: `audit-report-v3.json` `79E9A9F06E88A0BCA28810D46739BA46D2523A4AE156B0B164D5C52D3E72B098`; Qlib ZIP integrity receipt `2B45FEDA2D7472AD6094403CE13F5E6BF1FA9B489E301A8EDF05EA390477A023`; Qlib structure receipt `12E813B5723A55547CBC2BF58E9ACE22541FB19A232B52320F76C2C4379AF461`; partial-release manifest `BFBF1596F29CDCE290E1B8F951F75F3B492E25E975E260E721FA48F9A840A9A7`.

No data were extracted, altered, or admitted by this re-audit. This is an evidence-gate clarification only; F3 stays unaccepted and F4 real forecast effect stays `not_confirmed` until a source-specific permission/provenance package and complete point-in-time semantics are supplied and independently validated. The incomplete partial archive is excluded from all test and accuracy denominators.

### Official exchange data acquisition route — 2026-11-03

Prepared a concrete source-specific F3 intake checklist at `docs/research/c6/C6_F3_OFFICIAL_DATA_INTAKE_CHECKLIST_20261103.md` after checking official SSE, CIIS and SZSE/SSIC service pages. SSE/CIIS lists official historical EOD fields and an application/product-document path; SZSE/SSIC lists EOD and corporate-action/information services. These are acquisition leads only: no permission, contract, source package, or data has been obtained. The checklist asks for internal research/evaluation rights, full SH+SZ and delisted coverage, PIT membership/status, corporate-action knowledge time, adjustment/volume semantics, correction history, and a verifiable manifest. It separates this licensed daily-data gate from the unsupported five-minute OHLCV path. Existing public mirrors and partial archives remain research-only and excluded from formal F3/F4 evidence.

Checklist SHA-256: `E72B32731ABA6BE58E3E81E1305BEEA4C08B876AD91DC2548120C95CBD741023`.

Primary source pages reviewed:
- https://www.sse.com.cn/transparency/services/index.shtml
- https://www.ciis.com.hk/hongkong/en/historicaldata1/sample_data/index.shtml
- https://www.ciis.com.hk/hongkong/en/productsandservices/documentdownloads/index.shtml
- https://investor.szse.cn/English/services/dataServices/index.html
- https://www.szse.cn/marketServices/message/index/index.html

### Daily forecast Robyn route regression — 2026-11-03

A focused actual-Robyn `TestClient` sweep initially found **8 passed / 1 failed**. The failing check was a stale test-only Chinese model-option label (`已加载模型`) while the current template correctly says the server model must be ready before formal archive (`需服务端模型就绪`). Updated the assertion to match the current UI contract; no product source change was needed. Re-run of the same selection — `tests/test_robyn_app.py -k 'daily_forecast or formal_kronos or c6_daily_forecast_evaluation or c6_model_load or c6_auth_login'` — passed **9/9**, with 27 unrelated tests deselected. The route checks still use deterministic fixtures/mocks for auth, evidence and predictor; this is not live model or market-data acceptance.

The test process reports `torch` is not installed in the current local test venv, so the app logs that prediction is disabled until a model can be loaded. This did not fail the mock-based route regression, but it means this host did not exercise actual Torch inference. The isolated pinned CPU model smoke remains the separate model-runtime evidence recorded above.

Hashes: `tests/test_robyn_app.py` `4B34049A59BB832B650D0E5A3B5422A0943535B83DC8518A60E508D614166071`; `webui/robyn_app.py` `5FF074D41DC545A438B6FDD46C815ACBB575360F055B88B302DE445FF4B968B`; `webui/templates/stock_analysis_home.html` `DA9603F6C77FF5E5E4412E2396101B7A413B85A284064690BD62A3A460BFC0C4`.

This closes the stale assertion only. Formal route remains fail-closed without the signed evidence bundle; F3 source admission and F4 true effect remain unaccepted / `not_confirmed`.

### Full Robyn regression and host-dependent query test isolation — 2026-11-03

Ran the complete `tests/test_robyn_app.py` suite after the daily forecast assertion correction: **35 passed, 1 failed in 572.47s**. The sole failure was `test_robyn_native_query_params`: `GET /api/trading-clients?refresh=true` invoked recursive scanning of the host Windows Yarn cache, where a directory disappeared during traversal (`FileNotFoundError`). This was unrelated to C6 product behavior but made the route parameter regression host-dependent and slow.

Updated only the test to stub `TRADING_CLIENT_SERVICE.discover_clients`, record the `refresh` argument, and assert it receives `[True]`. Focused rerun: `tests/test_robyn_app.py::test_robyn_native_query_params` — **1 passed in 2.03s**. This verifies Robyn query binding and route-to-service parameter forwarding without scanning the host filesystem; it is not a rerun of the full file suite.

Current hashes: `tests/test_robyn_app.py` `059716fbcff30fc5e6adce8971c6d332130bcf6a97b0c139fcc9d794b3e3bcc7`; `webui/robyn_app.py` `5ff074d41dc545a438b6fdd46c815acbbd575360f055b88b302de445ff4b968b` (unchanged by this test isolation fix).

### Full Robyn route suite after isolation fix — 2026-11-03

Re-ran the full file after the test-only host scan isolation: `tests/test_robyn_app.py` — **36 passed in 242.80s**. Preserve the prior **35 passed / 1 failed** run above as historical evidence; the difference is explained by the deterministic `discover_clients` stub in `test_robyn_native_query_params`, not by suppressing an assertion or changing product source. This full-file pass supports local route regression stability only. Mocked source/model/identity paths remain mocked; signed F3 source evidence and true F4 outcome remain unaccepted / `not_confirmed`.

Hashes for the passing run: `tests/test_robyn_app.py` `059716fbcff30fc5e6adce8971c6d332130bcf6a97b0c139fcc9d794b3e3bcc7`; `webui/robyn_app.py` `5ff074d41dc545a438b6fdd46c815acbbd575360f055b88b302de445ff4b968b`.


### F3/F4/F5 and after-close quote focused regression — 2026-11-03

Executed local acceptance-contract regressions (no production DB, provider network, or live service):

- `pytest -q tests/test_c6_f3_public_market_sample.py tests/test_c6_qlib_public_structure.py tests/test_c6_public_duckdb_stream.py tests/test_c6_public_zip_audit.py tests/test_c6_f4_confirmatory_statistics.py tests/test_c6_f4_preregistered_slots.py tests/test_c6_f5_archive_evaluator.py tests/test_daily_forecast_preview_service.py` — **56 passed in 12.50s**.
- `node tests/test_c6_quote_snapshot_ui.cjs` — **2 scenarios passed** (`C6_QUOTE_SNAPSHOT_UI_OK`).

The first set covers quarantined public-data reader/audit contracts, F4 preregistered denominator and confirmatory-statistics logic, F5 append-only archive evaluation, and daily preview behavior. The UI scenarios cover the after-close quote snapshot display guard. These are deterministic local tests; they prove code contracts, not market-data permission/authenticity or forecast effectiveness. F3 source admission and F4 real effect remain `not_accepted` / `not_confirmed`.

Test hashes (SHA-256):
- `tests/test_c6_f3_public_market_sample.py`: `16e3a1812641699792d7a03dcd7b08589924adcc0d463b3f1cd9e4619fbac038`
- `tests/test_c6_qlib_public_structure.py`: `1567a34f58aa0fee50a45811904064701d40127cdd58f3d74df8800dde146093`
- `tests/test_c6_public_duckdb_stream.py`: `46f51ff53b1c9b87d98c57fbb1fdcaa1de47780f9effcd9368ac2606550641f4`
- `tests/test_c6_public_zip_audit.py`: `7e82a2f5b7eb09f84ab7cdbca41afbb5dc9363a81d17fb2471b1dfb84c17c22e`
- `tests/test_c6_f4_confirmatory_statistics.py`: `7ff6effaa8e6cf1324b0dc83f7e045aface0f1bde3d722ebc1f6c41f6c8d2dd7`
- `tests/test_c6_f4_preregistered_slots.py`: `dff91e019f9c1bc93b78a800d905a75ef419ea31b0c24aea4bc3f36652665f74`
- `tests/test_c6_f5_archive_evaluator.py`: `abb1abf336d1060d02c875c759e698a4140fad9f602a76603d44230e103fcf29`
- `tests/test_daily_forecast_preview_service.py`: `62f364b67910776fee5d369e2bcaad7a248b4777a161137206ece8673b63c1c7`
- `tests/test_c6_quote_snapshot_ui.cjs`: `3d4c8f52296750fbfd54549826b2d0dc0359520e07e4ced7dcfc1deb0d6db12d`


### Unified C6 Python regression and lazy Qlib imports — 2026-11-03

The first attempt to collect all 28 C6/daily/Robyn Python test files stopped at collection because the local Windows test venv has no `qlib`; the affected test exercises only pure NumPy/Pandas evaluator helpers, while `qlib` was imported at module import time. Moved Qlib-only imports into `main()` so helper imports remain available without installing the model runtime into the Windows venv. This preserves Qlib as a runtime requirement when the actual model-evaluation command runs.

Verification after change:
- `tests/test_c6_f4_extended_qlib_eval_helpers.py` — **5 passed in 7.53s**.
- Unified pytest invocation over every `tests/test_c6_*.py`, every `tests/test_daily_forecast*.py`, and `tests/test_robyn_app.py` — **28 files; 251 passed, 1 skipped, 5 subtests passed in 210.12s**. The one skip is the existing symlink traversal case because symlink creation is unavailable on this Windows host; the test explicitly records that platform limitation.
- No Qlib model training was performed by this Windows suite. The existing separately approved isolated Linux Docker/Qlib run remains the only Qlib runtime evidence; no live market source, production DB, service, or collection was accessed.

Machine-readable per-file SHA-256 denominator and result receipt: `lab_tmp/c6_unified_python_regression_20261103/run-01/receipt.json`, SHA-256 `45976acf7a7547d8dc836700df64eac4687d399c1c59ce9d909648d3dfa7a544`.
Changed source `scripts/research_c6_f4_qlib_extended_eval.py`: SHA-256 `f218ff780c30390b06e66c6254068c2990179ba2242c96bd99a063540a9586e5`. Helper test `tests/test_c6_f4_extended_qlib_eval_helpers.py`: SHA-256 `d2efcaeeb68a0db557b23f2dea3e8d9fa780a7966db38694c176286a96c135bb`.

This closes the local C6 Python contract regression collection gap only. External F3 source permission/authenticity/PIT completeness and F4 true-effect confirmation remain `not_accepted` / `not_confirmed`.


### Current-source candidate snapshot Chromium recheck — 2026-11-03

The prior candidate browser receipt was stale for `webui/templates/desktop.html` (its captured template hash differed from the current source). Re-ran the browser smoke against current source in pinned Chromium Docker `mcr.microsoft.com/playwright/python:v1.64.1-noble@sha256:330d401ae23c905896a0c26c66c36fc971b621519e7b11b435a8328d7bf6e031`; Python wheels were installed from the local hash lock into disposable `/tmp` only. Container ran with network disabled, source and root read-only, UID 1000, 1 GiB RAM, 1 CPU, 256 PIDs, all capabilities dropped, no-new-privileges, executable tmpfs only for dependencies. Result: **8 scenarios passed**, zero page errors, document width remained within viewport at 390 px; desktop and mobile screenshots were visually inspected. API responses and all data remain synthetic/intercepted. No provider, production DB/service or model was accessed.

Artifacts: `lab_tmp/c6_chromium_daily_20261103/candidate-run-12/` (`candidate-result.json`, desktop/mobile screenshots, `receipt.json`). Receipt SHA-256: `d58a8fa429ee5f048109696d228051a2569ad37a9a5a27fb63f18583aab63664`.
Current-source hashes are bound in the receipt, including the updated desktop template. This closes the stale source-to-browser-artifact gap for the candidate snapshot page fragment only; full deployed app/auth integration, F3 provenance/permission, and F4 true forecast effect remain open.


### F3 universe coverage correction — Beijing Stock Exchange — 2026-11-03

Scope audit found that the intake checklist's prior “full SH+SZ” request would not support a claim about all A shares if Beijing Stock Exchange (BSE) listings are omitted. Updated the F3 checklist: a full-A-share claim requires SSE, SZSE and BSE, including delisted history and daily PIT states, or the report must explicitly narrow its scope to Shanghai/Shenzhen A shares. BSE's official domestic market-data authorization guide says market-data use requires a license application; its current official notice publishes market-data and data-file interface specifications. These are official process/interface leads only, not proof of a historical EOD product, permission grant, or data receipt. The source-specific provider must confirm BSE daily OHLCV/EOD, security master/PIT status, calendar, corporate actions and event/knowledge times, adjustment semantics and internal evaluation rights.

Updated intake checklist SHA-256: `1c8631a5baf69d6d5682cbf64ac15334ce136256ed0bc8d90db1e122d83965dd`.
Official references checked: https://www.bse.cn/application/guide.html ; https://www.bse.cn/important_news/200026521.html ; https://www.bse.cn/service/multi_level_service.html . No download or provider contact was made.


### F3 real-market runner readiness audit — 2026-11-03

Rechecked the current development checkout and Docker host before starting a real-data run:

- The local Linux Docker daemon is healthy (`29.8.1`, `linux/x86_64`). The Qlib image built for the accepted synthetic run is present locally as `sha256:1f8808cf926e7d386539a4728f0711f9d8b9c42a533bd6bf5b378e7640945b79`.
- `research/requirements-qlib.lock` has 190 exact, SHA-256-hashed entries; the existing readiness parser accepts it and resolves `pyqlib==0.9.7`. Lock SHA-256: `027f826a043a28a07b2316b6c45b58d2e40059f8e64a344b9ffb155aad8f26c0`.
- The current `research/c6_f3_linux_docker_runner.py` is deliberately synthetic-only: it reads only `lab_tmp/portfolio_c6_20261031/f3_docker_work/fixtures`, only accepts approval scope `synthetic_only_forecast_only`, and the container entrypoint rejects any manifest where `dataset_kind != synthetic` or `market_data != false`.
- Existing signed approvals are bound to those synthetic fixture hashes and must not be reused for a real-market run. Therefore Docker, Qlib and the dependency lock are available; the missing implementation is a distinct, reviewed real-market runner and its data-bound approval contract. No real-market container was started in this audit.
- Added a regression asserting the current lock's 190 entries, exact lock SHA, and Qlib 0.9.7 pin; renamed the synthetic blocked-lock case so it no longer suggests the actual current lock is blocked. `tests/test_c6_f3_linux_docker_runner.py` reports **20 passed, 3 subtests passed**. Updated test SHA-256: `6F60DA1CC9C5680FAB7CE12B58EA597F02CFC0000ABC172056D2BE19ABC921C8`.

Next F3 implementation step: add a separate forecast-only runner that consumes a bounded, hash-bound JSONL sample exported from the already audited DuckDB, mounts all inputs read-only, writes only to a unique run directory, uses the local Qlib image by immutable ID, and reports `effect_status=not_confirmed`. It must bind the database/source digest, selected-row file, transformation code, image ID, lock, run ID and resource limits in a one-use approval; it must not reuse the synthetic runner's approval. Its tests must reject wrong source hashes, row denominators, provider lineage, non-forecast artifacts, and writable/unbounded inputs before requesting or consuming approval.

### F3 exploratory Qlib runner implementation — 2026-11-03

Implemented a distinct host gate and container entrypoint for one bounded exploratory market sample. The host gate hashes the 1 GB source incrementally in binary-safe 1 MiB reads, validates the frozen JSONL and provenance receipt, converts rows in chronological splits, and writes a fixed exclusive input package. Training has 1,089 rows, validation 198, and forecast 396 across 99 active securities; 1 suspended security and its 22 `tradestatus=0` rows remain in the source-denominator receipt but are excluded from model observations. Training/validation labels use next-observed-session close return and remain within their own split; forecast rows contain `label: null`. Features are deterministic 1-day return, intraday range, log volume and log amount. These are plumbing choices for a short exploratory sample, not a preregistered forecast-quality evaluation.

Added `research/c6_f3_real_market_container_entrypoint.py`: it rejects input-hash, provenance, scope, field, label, chronology, row-count and duplicate-key mismatches; runs Qlib 0.9.7 + LightGBM offline with a fixed small model budget; emits only 396 finite forecast predictions and a receipt; and permanently reports `license_status=not_confirmed`, `pit_eligibility=not_proven`, `effect_status=not_confirmed`, `acceptance_status=not_accepted`, `trading_artifacts_allowed=false`. Added `research/Dockerfile.c6-f3-real-market`, based on the already-local Qlib image by immutable digest and copying only the new entrypoint. It was built with `docker build --network=none --pull=false --no-cache`; image ID `sha256:ee2920bd84612a89dc8c5ce8f7a0f8cffca3a09125fe525b3574dc901bbb4667`. No dependencies were downloaded and no market-data Qlib container run has occurred.

The launcher creates a canonical one-use payload binding exact host/container sources, hashed lock, input manifest/rows/preparation receipt, source DB and sample digests, immutable image ID, fixed Docker argv/resource limits, Linux uid/gid, run ID and external 0700 claim root. Execution is Linux-only, refuses root, validates the external root-owned signer fingerprint, consumes an O_EXCL claim before launch, uses `--network=none`, `--pull=never`, read-only rootfs and input mount, 2 GiB RAM / 2 CPUs / 64 PIDs / 900-second timeout / bounded logs, and checks the exact forecast `(code, session)` denominator in the returned predictions. The existing synthetic runner and its approvals are not reused.

Focused suite: `tests/test_c6_f3_real_market_runner.py`, existing synthetic runner tests, public-market sample, DuckDB audit/stream and Qlib structural tests: **42 passed, 3 subtests passed**. During development a Windows text-mode hashing mismatch was detected and fixed by explicitly using binary descriptors; the audited DB hash again matches `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`.

Current frozen input package: `lab_tmp/c6_public_data_intake_20261103/f3-qlib-input-20261103-04/`; manifest SHA-256 `9AEE787955F5363399A995C47FAF923C4D528483764E9BCB34C956B865BB6E4D`, rows SHA-256 `B8056F6BC69637309BA2D34E5C35B319F643D1BAFE20FC16933935A294306793`, preparation receipt SHA-256 `05E0DC5F0E59B6FDECACC0C6A44F0857E901974E5A0993195D87C738A102F3D1`.

Source hashes: host gate `E3AD0FEC225841FB5ABD111631CC1ED40F6B03ECE4D28ED704058F2F66910C9C`; container entrypoint `8EFF09FE8D8FFC489F9180A3186C27720D8CA656FCF7E4572B6D096517AC5D0E`; Dockerfile `3FCE63A63AFFDF980B74513997E7F33FDEF197D44DA49C49E70443B083251D44`; lock `027F826A043A28A07B2316B6C45B58D2E40059F8E64A344B9FFB155AAD8F26C0`; focused tests `F6B98262A5FD59510F035B83E1953148BA3EF604ED6FC48FBCA7A3F071C69229`.

Remaining gate: independent code review and one-use signed approval for a specific run. The built image can be exercised in the user's Linux Docker/WSL environment after that approval is signed; until then, the model run is not started. Even after this exploratory Qlib run succeeds, F3 data acceptance and F4 real Lumo forecast-effect confirmation remain `not_confirmed` because the data license/PIT universe and contemporaneous Lumo forecast snapshots are not proven.

One-use request prepared for review/signature: run ID `f3run20261103`, payload SHA-256 `5E95A02900B86D90BCE101A2EAA8AEB4F50684430593339EA96830353E365CD5`, expiry 2026-11-03 UTC. It is bound to uid/gid `1000:1000`, claim root `/home/admin123/.local/state/lumo-c6-f3-real-market-claims`, image ID above, current source hashes, frozen input hashes and the exact offline Docker policy. It has not been signed or executed.

Final policy regression adds explicit argv assertions for offline network, pull denial, read-only root/input mounts, resource limits, no published ports and no writable host-output mount. Final focused suite: **43 passed, 3 subtests passed**; updated test SHA-256 `7376028865A7E2C02BDEF6F04A0346EF61A233B560145543169F6E06F67BC502`. This test-only change does not alter the already signed-payload-bound source files or invalidate the approval request.

### F3 real-market runner — bounded sample preflight — 2026-11-03

Implemented `research/c6_f3_real_market_runner.py` as the first isolated real-market runner component. It hashes the 1 GB DuckDB incrementally (1 MiB blocks), verifies the frozen 1.4 MB JSONL export hash and lineage receipt, parses bounded JSONL one line at a time, and checks the 100-security / 2,200-row / 22-session denominator, unique security-session keys, date and exchange scope, finite/range-valid OHLCV fields, suspension null semantics, and absence of trading/portfolio artifacts. The resulting status remains `exploratory_bundle_verified`; license remains `not_confirmed`, PIT membership `not_proven`, acceptance `not_accepted`, and forecast effect `not_confirmed`. It does not invoke Docker or Qlib yet.

The targeted suite `tests/test_c6_f3_real_market_runner.py` passed **3/3** using `.venv-intraday` on Windows. The real local preflight also passed with exact source DB SHA-256 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`, sample SHA-256 `88ea26a7a5ec6b7765d2733c5b06ee4d7f1bbad417d65918f940cfd1cb4ba905`, 100 securities, 2,200 rows, 22 sessions, 22 `tradestatus=0` rows, and 0 missing OHLC rows. The 22 `tradestatus=0` rows are retained in the source denominator but must be excluded from model observations unless the upstream status semantics are independently proven.

Hashes: preflight source `339888604CA15F928E441F20F52CB83456FF188DBA57997860DC41F9BE38220A`; test `4B04CAC8B89B9C68B47CD626E835BFB85DABAD958091CE0D8E4B303147C7313B`. Remaining F3 work is still substantial: materialize an explicitly exploratory, chronologically split forecast-only Qlib input without leaking labels; build a distinct read-only-input/no-network Linux Docker entrypoint and launcher; bind source/sample/transform/image/lock/limits/run ID to a new one-use approval; then obtain independent review and execute once. The existing synthetic approval cannot be reused. This exploratory run can establish plumbing only, not forecast quality or formal data acceptance.


### F3 Qlib adapter protocol fix and frozen rerun request — 2026-11-03

A read-only inspection of the exact Qlib 0.9.7 source in the local image found that `LGBModel._prepare_data` requires `dataset.segments` before calling `prepare`. The exploratory `_MarketDataset` omitted that attribute, so the first signed-run candidate would have failed before fitting. Added the Qlib segment list (`train`, `valid`, `test`) and a focused adapter contract test. The same review found two test-harness defects after moving the immutable prepared-bundle path: `_input_hashes` had captured the old path in a default argument, and the result-verifier test did not provide its own rows file. Both were corrected and covered by tests. The initial offline image-build attempt used the repository root as context and failed its `COPY`; it was rerun with the `research` directory as context and succeeded. All failed attempts remain part of the run history.

Independent read-only review of the Qlib adapter and final approval/source/input binding found no blocking findings. Reviewer verified the exact Qlib 0.9.7 `fit`/`predict` protocol, forecast labels remain unavailable to fitting, fixed split denominators and output count/finite checks; reviewer did not execute tests, approval, or a container. The adapter test is still a protocol-level test, not a full Qlib model fit.

Final focused command: `.venv-intraday\\Scripts\\python.exe -m pytest -q tests/test_c6_f3_real_market_runner.py tests/test_c6_f3_linux_docker_runner.py tests/test_c6_f3_public_market_sample.py tests/test_c6_public_duckdb_audit.py tests/test_c6_public_duckdb_stream.py tests/test_c6_qlib_public_structure.py` — **44 passed, 3 subtests passed**. Source hashes: host runner `DE48C804D26032ACFA32FB8B3108C77461A56AA89E654790E077BC3EE0D5F268`; container entrypoint `9701EEBD84CE2330C137432AF4606A1FF44F083E47E4CE83F9D2C67A59ABD7C7`; Dockerfile `3FCE63A63AFFDF980B74513997E7F33FDEF197D44DA49C49E70443B083251D44`; lock `027F826A043A28A07B2316B6C45B58D2E40059F8E64A344B9FFB155AAD8F26C0`; focused test file `376138C022598BA2DB4237AA4318ABCC9824F32AD43D74290F9F073DA022101A`.

Rebuilt offline image (correct `research` context; `--network=none --pull=false --no-cache`) and pinned its immutable ID: `sha256:7aaac23b0bb896a1bde554f20409636d6a89ea0baf2a2b4cbe567476185596ad`. Prepared a fresh, immutable input bundle at `lab_tmp/c6_public_data_intake_20261103/f3-qlib-input-20261103-05/`; it retains 1,089 train, 198 validation, 396 label-free forecast rows. The fresh one-use approval request is run ID `f3run20261103b`, payload SHA-256 `4d9de1c8bc1d3c5c99d7b2d4721e82f2720f4e44b64e179bb4021242738ad8da`, image ID above, and expires at epoch `1793703083`. The request is unsigned and no real-market Docker/Qlib run has occurred. Do not reuse signatures for prior request IDs. Even if this bounded plumbing run succeeds, public source permission/authenticity/PIT eligibility remain unaccepted/unproven and F4 real Lumo forecast effect remains `not_confirmed`.
### F3 exploratory real-market Qlib run and independent output cross-check — 2026-11-03

After the user-authorized one-use approval, WSL Ubuntu-24.04 signed the exact payload using the local Ed25519 key (the key stayed in WSL), verified it against the root-pinned public-key fingerprint, and ran the exact immutable image with the frozen offline/resource-limited Docker policy. Run ID `f3run20261103c`; exit code 0; elapsed 8.496798 seconds; timeout false; output limit false; Qlib 0.9.7; 396 forecast predictions; container result verified; no trading artifacts. The result JSON SHA-256 is `98b55cb941d826443e40f2b88b14f3a3a62e00809864b26049bc8fc5d9fcafc4`; launcher receipt SHA-256 is `24668C130E9C6A27C1D47CA4A89D8C2F6304740233ED9E4BEDF88C9040B5B8AC`. Signature SHA-256: `d513cd10f15a6f2484ebc35b6cd3edf0dab84ab196c8073ed42a856306d5c2d3`. The one-use claim is recorded outside the workspace at `/home/admin123/.local/state/lumo-c6-f3-real-market-claims/f3run20261103c.claim`.

A separate host-side read-only cross-check parsed the stored result and frozen input rows directly: 396 expected forecast keys exactly equal 396 unique output keys; all 396 predictions are finite. The container and launcher explicitly report `license_status=not_confirmed`, `pit_eligibility=not_proven`, `effect_status=not_confirmed`, `acceptance_status=not_accepted`, `trading_artifacts_allowed=false`. Qlib logged non-fatal warnings because the image has no Git executable and could not record code-diff metadata; the run and output verification succeeded. This is a successful real-market-data Qlib plumbing execution over an unaccepted public research candidate, not a data-source approval, forecast-accuracy result, or F3/F4 acceptance. F4 still requires admissible point-in-time market data and archived same-time Lumo forecasts over its preregistered confirmation window.
### F5 daily forecast quote-isolation regression — 2026-11-03

Inspection found the browser preview request forwarded the full daily-kline context, including the after-close quote overlay. The preview service ignored those fields, but forwarding them weakened the product boundary that quote data is display-only. The client now constructs an allowlisted preview payload from the daily-bar fields consumed by the preview contract and omits `quote` and `quote_updated_at`. The synthetic Node fixture asserts the exact request payload and absence of both quote fields; the browser smoke asserts the same at the intercepted HTTP boundary and still verifies that the quote remains visible in the display panel.

Verification: `node tests/test_c6_daily_forecast_ui.cjs` — **10 scenarios passed**. Offline pinned Playwright Chromium smoke — **14 scenarios passed**, using image `mcr.microsoft.com/playwright/python:v1.64.1-noble@sha256:330d401ae23c905896a0c26c66c36fc971b621519e7b11b435a8328d7bf6e031`, source mounted read-only, network disabled, output isolated to `lab_tmp/c6_chromium_daily_20261103/daily-run-17/`; wheel dependencies were installed offline from the existing hash-locked wheelhouse. Result: `lab_tmp/c6_chromium_daily_20261103/daily-run-17/result.json` SHA-256 `E7DAB19BE2AEA48217A386ED6C0F517777FD14247CFA0FBAF8A2D475FEE5AC8C`.

Current source hashes: `webui/static/lumo_c6_daily_forecast.js` `66EFC48B060666021ADDE2DBFFB1D45D99BE951C68FBB986372C32F2056729D9`; `tests/test_c6_daily_forecast_ui.cjs` `FAF608A973B8D3F05629814E86FD9CA1C1D2AD43B4E52F836DDE68930AD99CBC`; `tests/browser_c6_daily_smoke.py` `491DBA0F069CC3388D61947AF11347F073C1F9A53D40CA8CD58ADB5FBEAAF966`.

This closes the quote-forwarding regression only. The full F5 product acceptance still needs endpoint/service integration against the trusted source, formal-run archive/error recovery checks, and product-wide regression. F4 accuracy/effect remains `not_confirmed`: the public-data Qlib run proves execution plumbing only, while data license/PIT membership and contemporaneous Lumo snapshots over the confirmation window are still missing.

### F5 archive/resolver/backend regression follow-up — 2026-11-03

Ran a focused backend suite covering archive evaluation, F5 read-only research-summary routes, daily forecast repository, preview service, and trusted evidence resolver. With the project and WebUI virtualenv paths set explicitly: **44 passed, 2 subtests passed**. The earlier attempt without the WebUI package path had two Robyn import setup errors; one attempt from the wrong working directory collected no tests. Those harness failures are retained and are not counted as code failures or passes.

The first correctly rooted backend run observed one cross-process identical-snapshot retry failure (`PermissionError` in a spawned Windows worker), while the other cases passed; it was a single transient failure without a captured stack at that time. The test worker now returns full traceback text on future failures. The exact concurrency test then passed once, passed **8 consecutive repeat iterations**, and the full focused backend suite passed. No repository production code was changed for this observation; retain the original failure and keep Windows cross-process locking as a watch item instead of claiming it never occurred.

This is focused backend regression evidence only. No Robyn server was started, no live market source was called, and no real archive was created. Formal prediction still fails closed without a configured trusted evidence resolver. F4 stays `not_confirmed` until licensed PIT universe/market evidence, contemporaneous archived Lumo forecasts, and mature labels are available and the preregistered confirmation interval is completed.

### F1 candidate snapshot browser acceptance refresh — 2026-11-03

Re-ran candidate and quote UI contract checks against the current development tree: `node tests/test_c6_candidate_pool_ui.cjs` — **6 scenarios passed**; `node tests/test_c6_quote_snapshot_ui.cjs` — **2 scenarios passed**. Offline pinned Chromium browser smoke against the current desktop template/CSS and extracted production screener handler — **8 scenarios passed**, including unauthenticated blocking, login/password clearing, authenticated full-denominator snapshot archival, XSS-safe history rendering, logout clearing, archive-failure messaging, and mobile overflow. APIs were intercepted synthetic fixtures; no live server or market source was used. Browser output is in `lab_tmp/c6_chromium_daily_20261103/candidate-run-13/`; result SHA-256 `97D2220E7975EC46CE3F076EF3A3F322636ADD743FDFD5523CE97EC807D1F9C0`.

Current hashes: `webui/static/lumo_c6_candidate_pool.js` `2B7CBC9F9943BC0692E560011B3734695A3B6F19151D0B01FAC62B04091EB42A`; `tests/browser_c6_candidate_snapshot_smoke.py` `BC453CFA5CFC72AF3B5922DCD40DACCD294EDACE94D4FCD9C09E9FA0A15C4386`; `tests/test_c6_candidate_pool_ui.cjs` `FE171F832574C7572E04E7AA3D9984BC28CDEC7218D2FAEA265DB8ED2604725C`; `tests/test_c6_quote_snapshot_ui.cjs` `3D4C8F52296750FBFD54549826B2D0DC0359520E07E4CED7DCFC1DEB0D6DB12D`.

This confirms browser behavior with synthetic APIs, not tenant isolation in a deployed Robyn session or authenticity of the candidate universe/source. Those remain separate acceptance gates.

### C6 Robyn authenticated route integration regression — 2026-11-03

Ran the focused HTTP-handler integration selection against Robyn `TestClient` with a temporary user-data root and fake auth/model/evidence services: `python -m pytest -q tests/test_robyn_app.py -k 'c6_auth or candidate_snapshot or daily_forecast or c6_model_load'` — **10 passed, 26 deselected**. Covered login/me/logout, authenticated candidate snapshot routes and account separation, forecast evaluation scoping, preview remaining unconfirmed/non-persistent, formal-run unauthenticated and missing-resolver fail-closed behavior, server resolver identity binding, and authenticated model-load profile restrictions. No Robyn production server was started and no live market data was read.

Current hashes: `webui/robyn_app.py` `5FF074D41DC545A438B6FDD46C815ACBB575360F055B88B302DE445FF4B968B`; `webui/services/c6_request_auth.py` `01091D9669449BBD5BEFCD77471B31E3195D73C8D6FF452B2E3BAA44D15DC4DD`; `webui/services/c6_daily_evidence_resolver.py` `3DC72FA831685AB73DCFE0F982848694F39920882BB28FDBB289FE8B1FF0095D`; `tests/test_robyn_app.py` `059716FBCFF30FC5E6ADCE8971C6D332130BCF6A97B0C139FCC9D794B3E3BCC7`; `tests/test_c6_daily_evidence_resolver.py` `9C9EF2C0BD0FA958D92197FFE03217974902C11F187E1CFF73B634826BAE660C`.

This closes the isolated handler/auth integration checks, not deployment-level verification. The formal route still correctly returns unavailable until an approved trusted evidence resolver is provisioned; candidate source provenance and cross-account browser behavior outside the test client remain unaccepted. F4 still lacks admissible PIT market history and contemporaneous Lumo forecasts with mature labels.

### F4 preregistration and confirmatory-gate regression — 2026-11-03

Ran the F4 preregistered-slot, confirmatory-statistics, extended Qlib/P3 replay, public-data verifier, and forecast-quality evaluator suite: **43 passed, 0 failed**. These tests exercise denominator preservation, maturity and missing-label states, paired confirmation rules, replay contracts, and explicit `not_confirmed`/`not_accepted` outcomes. The first command referenced a nonexistent test filename and collected no tests; the corrected command ran the full named suite. That command error is retained as a harness correction, not counted as a code failure.

Test hashes: `tests/test_c6_f4_preregistered_slots.py` `DFF91E019F9C1BC93B78A800D905A75EF419EA31B0C24AEA4BC3F36652665F74`; `tests/test_c6_f4_confirmatory_statistics.py` `7FF6EFFAA8E6CF1324B0DC83F7E045AFACE0F1BDE3D722EBC1F6C41F6C8D2DD7`; `tests/test_c6_f4_extended_qlib_eval_helpers.py` `D2EFCAEEB68A0DB557B23F2DEA3E8D9FA780A7966DB38694C176286A96C135BB`; `tests/test_c6_f4_extended_p3_replay.py` `E0AA5E2181ECD0E58429A364A3A2BF32E48BAFDF17BAE0A15B4C1A935FB999B1`; `tests/test_c6_f4_verify_public_data.py` `732510524DC98A7FF93C110B7EBA07BCBF8ACA2C492F2C48C0BA5FBD82611050`; `tests/test_c6_forecast_quality_eval.py` `7C827BE57D1CDB06C6813634C89672236AA23D2DDA111B83145AAB82A8B8AD89`.

This verifies the evaluation code's guards and calculations on test fixtures, not forecast accuracy. The currently pinned public sample still records `source_license_status=not_confirmed`, `pit_eligibility=not_proven`, and `acceptance_status=not_accepted`; its deterministic engineering sample cannot substitute for a point-in-time universe. The local source review also confirms that the software license of the GitHub collector does not grant rights to upstream market data. Do not enable the formal evidence resolver from this sample. No same-time historical Lumo forecasts or matured labels were found; the 252-session confirmatory clock has not started.

### F3 upstream license/source review refresh — 2026-11-03

Checked the upstream `noblechang/a-share-data` repository and its `DATA_SOURCE_DECISION.md` on GitHub. The repository describes the release as `FREE_DATA_v0`/`FREE_ONLY`, says it is for learning/research, and identifies BaoStock, Tencent (ETF), AKShare (audit), and exchange rules as upstreams. The visible repository file list has no dataset `LICENSE`; the repo's source decision is a collection-method note, not an explicit grant of rights from each upstream provider. Therefore this review does **not** upgrade `source_license_status=not_confirmed`, nor establish formal redistribution, caching, or application-use permission. The repository also has only one commit shown on the current page; release claims are not independent proof of PIT completeness. References: https://github.com/noblechang/a-share-data and https://github.com/noblechang/a-share-data/blob/main/DATA_SOURCE_DECISION.md .

This confirms why the sample remains exploratory and must not be loaded by the production resolver. The F4 suite above passed its contract/guard tests; actual accuracy remains unmeasured without contemporaneous Lumo forecasts and matured point-in-time outcome rows.

### F1 authenticated live-handler archive check — 2026-11-03

Rechecked the real Robyn `/api/screener/run` handler (not the browser-intercepted mock) with its persistence flag enabled. `tests/test_robyn_app.py::test_screener_query_persists_complete_matches_before_display_limit` — **1 passed**. The handler requires a valid C6 Bearer identity before screening when archival is requested, removes the private full-member handoff from the response, archives the entire 120-member decision denominator while returning only 10 display rows, and returns the snapshot ID/hash/denominator; the route test reads it back under the same account. No live screening providers were called; the test injected the screen result and a temporary user-data root.

Current hashes: `webui/robyn_app.py` `5FF074D41DC545A438B6FDD46C815ACBB575360F055B88B302DE445FF4B968B`; `webui/services/stock_screener_service.py` `636880B86BCB79F83CC8A290A874635F3E654BF2669785F74401810D5DD3ACC2`; `webui/services/c6_candidate_snapshot_service.py` `F973860317BCC262290FD2E6CBF3B88A3C85A69327E4AF998D5CE6008AADA607`; `tests/test_robyn_app.py` `059716FBCFF30FC5E6ADCE8971C6D332130BCF6A97B0C139FCC9D794B3E3BCC7`.

This proves the authenticated handler-to-archive path with injected screening output. It does not establish the screener's upstream market provenance, production browser session behavior, or a point-in-time full-market universe; those stay explicitly unverified.

### F3/F4 listing-calendar coverage diagnostic — 2026-11-03

A reproducible read-only DuckDB reconciliation now compares the dataset's own declared `security_master.list_date`/`delist_date` with each `trade_calendar.is_trading_day=1` and the corresponding `bars` key. DuckDB was limited to 512 MB and one thread. Of 14,496,385 expected listing-session keys, 14,496,343 had a bar row and 42 were absent. Thirty-nine gaps fall exactly on each security's declared delisting date (2025-05-22 through 2026-07-17); their no-trade/suspension meaning remains unverified. Three additional gaps, across three securities, are unexplained and all fall on 2012-09-10. The yearly breakdown and exact reproducible query are recorded in `lab_tmp/c6_public_data_intake_20261103/listing_calendar_audit_20261103/README.md`, `audit_listing_calendar_coverage.py`, and `result.json`.

This narrows a structural coverage question but does not establish authoritative PIT membership, source lineage/license, delisting-date semantics, corporate-action knowledge time, feature availability time, independent market-source agreement, or forecast accuracy. Acceptance stays `not_accepted`; the existing `partial_not_proven` PIT and `formal_license_not_confirmed` statuses are unchanged. The three 2012 gaps require source reconciliation before any stronger completeness claim.

### F3 PIT code-alias reconciliation follow-up — 2026-11-03

The apparent `CN:SZSE:302132` missing key on 2012-09-10 is explained at issuer level: the same day exists under `CN:SZSE:300114`. Shenzhen Stock Exchange's implementation notice states code 300114 changes to 302132 effective 2025-02-17; the local `security_master` instead gives both code IDs a 2010-08-27 list date and stores overlapping price history. The series overlap on 3,510 dates, with 81 differing full price/volume rows; provider lineage/adjustment semantics are not established. Consequently, the earlier “42 missing security-code days” means 39 declared delist-date endpoint gaps, 2 still-unexplained issuer-day gaps (001872 and 001914 on 2012-09-10), plus one code-alias artifact. The dataset requires dated symbol aliases and source reconciliation before PIT use. Detailed read-only evidence and reproducible script are in `lab_tmp/c6_public_data_intake_20261103/listing_calendar_audit_20261103/CODE_ALIAS_FOLLOWUP.md` and `audit_code_alias_history.py`. F3/F4 remain not accepted; no source/license/PIT/forecast-effect gate is upgraded.

### F3/F4 correction: 2012-09-10 gaps are code-alias artifacts — 2026-11-03

A BaoStock single-day API cross-check and local DuckDB comparison supersedes the earlier statement that 001872 and 001914 on 2012-09-10 were unexplained issuer-day gaps. The API returned records for 000022, 000043, and 300114 respectively, and no rows for their successor symbols 001872, 001914, and 302132; the local DuckDB has the same old-code rows. Exchange/issuer evidence gives effective transitions 000022→001872 (2018-12-26), 000043→001914 (2019-12-16), and 300114→302132 (2025-02-17). Thus all three apparent 2012 missing new-code keys are explained by symbol aliases at issuer-day level. However, local `security_master` gives both sides the same historical list date and stores overlapping histories with 293, 688, and 81 differing rows for the respective pairs. A source-consistent effective-dated alias transform and broader crosswalk are still required. The BaoStock query confirms declared-provider lineage only, not an independent source. The other 39 raw-key gaps on declared delist dates remain unresolved; license/PIT/source authenticity and true forecast effect remain unconfirmed. Evidence: `lab_tmp/c6_public_data_intake_20261103/listing_calendar_audit_20261103/CODE_ALIAS_CORRECTION_02.md` and `code_alias_provider_crosscheck.json`.

### F3 declared delisting-date gap recheck — 2026-11-03
The 39 raw-key gaps on declared delisting dates were queried individually through the same BaoStock daily-K API: 39/39 successful API calls, 0 rows. A follow-up dated `query_all_stock(day)` membership/status check was attempted across 31 distinct dates but the service timed out after initial responses; no complete membership classification exists. Provider documentation says suspended daily bars are emitted as unchanged OHLC/zero volume, so the no-row result alone cannot be labelled a suspension. Keep all 39 gaps unresolved; do not upgrade source completeness, PIT, license, or forecast-effect status. Full audit and hashes: `lab_tmp/c6_public_data_intake_20261103/delist_gap_audit_20261103/DELIST_DAY_RECHECK_20261103.md`.

### F3/F4 declared delisting boundary correction — 2026-11-03
A read-only DuckDB follow-up shows all 39 initially reported declared-date absent keys have a bar on the immediately preceding exchange session and no bars after the declared `delist_date` (39/39 each). They are not unexplained interior holes; they are unresolved membership endpoint semantics. BaoStock docs label `outDate` as a delisting date without specifying inclusivity; another collector's schema defines its own `delist_date` as the final listed session inclusive, which illustrates incompatible contracts but does not prove this database's semantics. Dated stock-list query timed out; no authoritative classification is available. Keep the database PIT/source acceptance unchanged and do not rewrite rows. Evidence: `lab_tmp/c6_public_data_intake_20261103/delist_gap_audit_20261103/delist_boundary_reconciliation.json` (SHA-256 `E0ACC515B7116135D14A494941232440A16F53936F7B8AD50D269C69CE8466EA`) and script `reconcile_delist_boundary.py`.

### P2/F5 pinned Kronos formal-route and archive integration smoke — 2026-11-03

Added `tests/c6_kronos_daily_api_archive_smoke.py`. It loads the repository's locally pinned Kronos-mini/tokenizer through the actual authenticated Robyn model-load route, then posts to the actual formal daily-forecast route and read-only evaluation route. The actual application service invokes the actual Kronos daily predictor on 64 deterministic synthetic daily OHLCV rows, writes the forecast into a temporary account-scoped archive, and the smoke reads the snapshot back and checks the stored identity hash. Only the evidence resolver, market-input reader and DB connection are injected with a server-side synthetic test fixture; this does not exercise the production Linux signer/resolver or admit real market data.

Result: model-load HTTP 200, formal forecast HTTP 201, evaluation HTTP 200; three horizon outputs archived and read back; P3/F2 structural version fields are present; `forecast_accuracy_confirmed=false`, evaluation `effect_status=not_confirmed`; 0 non-loopback Python socket attempts. Model SHA-256 `eb654743c847176651d643be10fee06795123c8f2eac77852e5b78558bdb2a08`, tokenizer SHA-256 `2cc932c0c789aedd310cfbd3f3ad04b501157895bc7a4220df15118784547419`. Result `lab_tmp/c6_kronos_daily_api_archive_smoke_20261103/run-204734/result.json`, SHA-256 `8555CEEF14CEE0BAF7E577F238D9395E54E591D4BFB269DCB60B41C04E55904B`; harness SHA-256 `63B15DCF18D1A9A6C2B5262E8F8EF7D78E3FCB9A67C9781F6225DA63C0464B72`; full process log `lab_tmp/c6_kronos_daily_api_archive_smoke_20261103/final-run.log`, SHA-256 `E3195DEF08FEC9A861FDE2CB2913A199D81B644254BBA9D5C3497617F6B4936D`.

The base `.venv-webui` was not modified. `safetensors==0.7.0` was installed from the already downloaded, hash-verified wheel into `lab_tmp/c6_kronos_daily_api_archive_smoke_20261103/env-01/isolated-site-packages` only. One earlier smoke attempt completed inference and archive creation but its test assertion expected a nonexistent `snapshot_sha256` field on the repository's archive receipt; the repository returns `idempotency_hash`. The assertion was corrected to the actual repository contract and the final smoke passed; the failed attempt is retained at `lab_tmp/c6_kronos_daily_api_archive_smoke_20261103/attempt-01.log`.

This closes a local P2 model-to-formal-route-to-account-archive integration gap with synthetic evidence. It does not replace signed resolver acceptance, trusted source/data provenance, candidate/PIT completeness, or F4 true forecast-effect confirmation; the five-item plan and `not_confirmed` status remain in force.

### F4 development regression closeout
On E:\lumo-trade, the seven files matching tests/test_c6_f4_*.py and tests/test_c6_forecast_quality_eval.py ran using the intraday venv with pytest -q -p no:cacheprovider. Result: 46 passed in 10.25s, exit 0. Development files already contain this evaluator. The directory has no Git metadata, so there is no merge commit for this run.

The delisting audit identified two concrete label hazards: 600190 and 600462 have four post-final-trade rows each before removal, all with tradestatus=0 and NULL volume. These rows cannot serve as traded-price endpoints. No admitted confirmation cohort exists, so impact on formal metrics cannot yet be measured. Remaining individual notice checks are deferred unless the rows enter the evaluation scope. The outstanding effect gates are an admitted PIT source, contemporaneous Lumo forecasts, and the preregistered 252-session confirmation window with matured labels. Effect stays not_confirmed.

### F2 Linux signed-evidence resolver runtime check — 2026-11-03

The signed daily-evidence resolver now has a real Linux runtime smoke, not only mocked Windows unit tests. A pinned Python container with network disabled and read-only source/root mounts created an ephemeral Ed25519 key and synthetic-only evidence bundle, installed exact root-owned 0444 evidence files, then dropped to uid/gid 65534. The actual resolver/OpenSSL verification accepted the valid bundle and rejected out-of-scope identity, expiry, signature mismatch, weak evidence-file mode, and a group-writable parent: **6/6 checks passed**. Final Docker receipt is `lab_tmp/c6_daily_evidence_linux_smoke_20261103/run-02/docker.log`; pre-fix attempt history is `run-01/attempt-history.md`; smoke code is `tests/c6_daily_evidence_linux_smoke.py`.

This found and fixed a Linux path-policy defect: the resolver previously rejected every root-owned 0755 parent because it disallowed owner-write bits. It now rejects only group/world-writable parents while retaining root ownership, symlink rejection, and exact 0444 evidence-file mode. Adjacent Windows regression is **35 passed + 2 subtests**, and Python compilation passed. This advances implementation verification only: no real source bundle is provisioned, public data remains unlicensed/unaccepted, PIT/corporate-action completeness is unproven, and F3/F4 remain `not_accepted` / `not_confirmed`.

### Latest F2/P2 Linux application-service integration update — 2026-11-03

`tests/c6_daily_formal_forecast_linux_smoke.py` now covers the actual signed resolver, persisted source-aware SQLite reader, formal application service, hash-pinned local Kronos-mini inference, and immutable account-scoped archive in one offline Linux container. The final run passed **10/10**; its generated rows and signed evidence are synthetic, and the report explicitly retains `forecast_accuracy_confirmed=false`. This integration found and fixed the text calendar-reference normalization defect in `webui/services/daily_forecast_application_service.py`; focused Windows regressions passed **42 tests + 2 subtests**. All unsuccessful iterations remain in `lab_tmp/c6_daily_formal_forecast_linux_smoke_20261103/run-01` through `run-05`; final receipt is `run-06/docker.log`.

This closes a local code-wiring gap only. It does not satisfy the external F3/F4 evidence gates: source license and point-in-time completeness remain unaccepted, synchronized historical Lumo forecasts and mature outcome labels are absent, and the 252-session confirmation period has not started. F3 stays `not_accepted`; F4 effect stays `not_confirmed`.

### Robyn HTTP formal-route isolation rerun — 2026-11-03

`tests/c6_daily_formal_forecast_robyn_linux_smoke.py` was rerun after explicitly overriding all image-baked database, result, config, project and model-cache paths to `/tmp/c6-robyn-daily-route`. Final Docker run `lab_tmp/c6_daily_formal_forecast_robyn_linux_smoke_20261103/run-02/docker.log` passed **13/13** with network disabled, read-only source/root, and only in-memory synthetic SQLite data. It covers actual Robyn request handlers, trusted signed-bundle scope, account path selection, no unauthenticated/out-of-scope DB access, no fixture DB mutation, forecast archive readback and the required `not_confirmed` effect status. Log SHA-256 `6551040AAAD9A998C3F0785D1C540007C7AB3AF003B1FC44C70C7F5883C1C88E`; harness SHA-256 `9F96B43DB383A0A2D3153693BA300322C699E57BC9B2BD7FDA56A98D323ACDB6`.

The earlier run-01 remains preserved and excluded because it logged the image's default `/data/user` path and declared 10 expected checks despite executing 12. The rerun has no `/data/user` path and reports 13 expected/13 passed. This is a local synthetic route/isolation regression only; it does not lift F3 source/PIT/license acceptance or F4 effect confirmation.

#### Non-root route execution follow-up

Run-03 keeps root only for staging the synthetic root-owned evidence bundle, then drops to UID/GID `65534:65534` before the Robyn `TestClient` requests. It passed **14/14**, including the unprivileged identity assertion, signed-scope admission, unauthenticated/out-of-scope no-DB checks, isolated account path, read-only fixture, three horizons and archive readback. Docker remained network-disabled with read-only source/root and tmpfs-only writes; no image-default `/data/user` path appeared. Harness SHA-256 `9C0506EF34A01D5EF90F3A143FE9ECCDE4E84CE15C42429CBDE043B06D49B936`; log SHA-256 `295F51D41A9DDFBB45AD606D6FAA0FECDB4BE6E31E2F6A6054F653818D23B979`.

This closes the local synthetic Linux app-identity gap. It does not establish real market-data license/PIT completeness, forecast effect, or the 252-session confirmation period; F3 remains `not_accepted`, F4 remains `not_confirmed`.

### F3 GitHub membership-source follow-up and bounded assembly — 2026-11-03

A newer candidate was pinned and assembled: `9zqzh/BDC-XGB` commit `f59c6bb67e385fcbce8aaac01d8434edb9ecee14`, file `app/model/data/hs300_membership_2018_2026.csv` (38,100 intervals; SHA-256 `61aa846a62177955e93ee0e95a30b7911ed1a08f49fd839b237222ebf509d5d5`). It was expanded over the existing local calendar and left-joined to the local market database with DuckDB read-only, 384 MB memory, one thread. The lab_tmp output contains 636,000 membership-session rows for 564 symbols across 2,120 sessions (2018-01-02 to 2026-09-24); 4 rows have no bar and 3,328 are marked `tradestatus=0`. An independent read-only Parquet denominator recheck matched the manifest. Reproducer, source hashes and output: `lab_tmp/c6_public_data_intake_20261103/9zqzh-bdc-xgb-20261103/`; review: `docs/research/c6/C6_F3_BDC_XGB_MEMBERSHIP_ASSEMBLY_AUDIT_20261103.md`.

The candidate has zero interval overlaps, zero source codes unmatched to the local security master, and zero membership starts before listing. One interval for 600837 ends 2025-03-07 while the local security master says delist date 2025-03-04. Its exact-date membership matches a separate CSI-labelled GitHub snapshot 300/300 on 2026-04-30 and 2026-06-15, then 299/300 on 2026-10-19 (601059 vs 002294). Neither mirror independently authenticates the other. The source repository has no root LICENSE in its pinned tree and the CSV has no publication/knowledge timestamps; underlying data rights and as-known-time remain unconfirmed. Source intervals also extend into 2026-12, beyond current retrieval date; no market rows beyond the local database end date were generated.

A second monthly source, `yfiua/index-constituents`, was fetched as 73 dated archive files and audited in `lab_tmp/c6_public_data_intake_20261103/yfiua-monthly-snapshots-20261103/`. Its CSI 300 lists have 300 valid symbols, but 19/33 CSI 500 months from 2025-04 contain 145–167 malformed `.HK.SZ` symbols and only 409–419 valid A-share symbols. Same-month comparisons also show large source conflicts. See `docs/research/c6/C6_F3_YFIUA_MONTHLY_SNAPSHOT_AUDIT_20261103.md`.

These artifacts are retained only as internal exploratory/source-reconciliation data and negative/parser fixtures. Neither source is promoted to the signed F3 resolver or product runtime. F3 data admission remains `not_accepted`; the prior 396-row real-market Qlib execution remains a plumbing smoke on an unaccepted source. F4 remains `not_confirmed`: no GitHub source can provide contemporaneous immutable Lumo forecasts and their mature linked outcomes.

## F3 public-data batch collector preparation — 2026-11-04

Added an isolated standard-library Tushare REST collector under `lab_tmp/c6_public_data_intake_20261104/tushare_batch/`. It is date-partitioned, bounded to one trading session per market-data response, rate-limited, resumable only from hash-verified gzip partitions, and writes request receipts with observed time and explicit unresolved source-rights/PIT fields. It covers calendar, listing-status catalog, unadjusted daily bars, adjustment factors, and suspensions. A 9-case offline regression passed for receipts/hashes, verified resume, tamper/orphan rejection, row-ceiling rejection, token redaction, missing-token fail-closed behavior, and output path confinement. A first test-launch command failed before test collection due to cross-drive unittest path normalization; the direct invocation passed and the attempt is preserved.

No Tushare request was sent because no token is configured in the development environment. The collector implementation is prepared; data acquisition remains awaiting a locally configured Tushare token or a slower public BaoStock crawl. Even a completed market-data pull cannot by itself prove historic PIT universe membership, source knowledge time, license/retention rights, or F4 outcome accuracy. Status remains F3 `not_accepted`, F4 true effect `not_confirmed`; do not move this intake bundle into the trusted resolver or product path.

Artifacts and SHA-256:
- collector `lab_tmp/c6_public_data_intake_20261104/tushare_batch/tushare_batch_crawler.py`: `E07B1AADDC7C0F010A53A911D84B3EF89FEB50799230DE09F3828DAB3E8E9047`
- README `lab_tmp/c6_public_data_intake_20261104/tushare_batch/README.md`: `83B2AE9D1362CE4E2D0BBB57713AB6980F7C5205B681F2CAF4C3F4D572A2E788`
- offline regression `lab_tmp/c6_public_data_intake_20261104/tushare_batch/test_tushare_batch_crawler.py`: `7C1EB1384E6CABD50153CC060FBFD56EF66E2BBADBC3686C6E6521BA6D944560`
- test log `lab_tmp/c6_public_data_intake_20261104/tushare_batch/offline-tests-01.log`: `61EEB261D8A35E396ED337C9B5743097D99E09737D05DA1AAC8E73864E7455C3`
- report `docs/research/c6/C6_TUSHARE_BATCH_CRAWLER_PREPARATION_20261104.md`: see its Integrity section.
### F3 batch collector pacing hardening — 2026-11-04

Tightened the Tushare collector CLI so the request interval cannot be reduced below 1.35 seconds, matching its documented conservative pacing. Added an offline test for the floor. Latest suite: **10 passed**; the prior 9/9 suite and log are retained. No network call was made and no token is configured.

Latest hashes:
- collector: `8AA0E5205A86D3997A4E504B58937C1CDC7B19856367331AEDD95B0A3DF7CBD0`
- README: `7F91542802FD66E6890774A186B90D6F04356DE2F0C02A6AFCDE304E0FA26876`
- test file: `09A0612DEB2960BFC7920259ED1FB31CBA5B19AB88FD82ADF35BBCBC596242CE`
- test log: `58D6F4C38B2DFFD644FBB3467B4DEBFCAC7956D376BCA9053893336594128676`
- preparation report: see `C6_TUSHARE_BATCH_CRAWLER_PREPARATION_20261104.md`

External status remains unchanged: Tushare data acquisition awaits a token; F3 source admission remains `not_accepted`, and F4 real-effect confirmation remains `not_confirmed`.

### BaoStock no-token continuation and independent receipt-v2 check — 2026-11-04

No Tushare token was available, so no Tushare request was sent. The public BaoStock collector completed a bounded one-session smoke (5 serial calls, 5 artifacts, 1 bar, one selected SH symbol) and the independent audit passed all five artifact hashes, row counts, CSV headers, and v2 transform/dependency lineage. The October selected-scope output was also re-audited: 39/39 artifacts and 170 bars passed structural checks; all 17 v1 universe receipt lineage gaps are explicitly retained. The v2 collector's offline lineage tests passed 2/2.

Full details, run ID, output paths, limits and hashes are in `C6_F3_BAOSTOCK_RECEIPT_V2_SMOKE_20261104.md`. This does not admit BaoStock to the formal resolver or product runtime: data-use rights, source knowledge timestamps, PIT completeness and corporate-action history remain unproven, and both collected scopes returned zero adjustment-factor rows. F3 stays `not_accepted`; F4 stays `not_confirmed`.

### BaoStock streamed exploratory bundle audit — 2026-11-04

The development adapter `research/c6_baostock_intake.py` streamed the isolated raw files into separate JSONL bar and complete coverage-denominator bundles. Both the one-day v2 smoke (1/1 expected bar) and October selected sample (170/170 expected bars; 10 securities × 17 sessions) passed the independent prepared-bundle audit. The October audit retains 17 old v1 universe-receipt lineage gaps. The focused receipt/adapter/F3 regression suite passed **23/23**; compilation passed. This adds a reusable, bounded conversion and audit path, not formal data admission: the files remain in `lab_tmp`, rights and PIT eligibility are unproven, adjustment factors are empty, and no forecast outcomes were assessed. F3 remains `not_accepted`; F4 remains `not_confirmed`. See `C6_F3_BAOSTOCK_EXPLORATORY_BUNDLE_AUDIT_20261104.md` for artifacts and hashes.

An official BaoStock API example was rechecked: this Python path uses `bs.login()` with no Tushare-style token. The inspected API documentation does not grant redistribution or product-use rights, so the collector can continue for bounded exploratory work but the rights gate stays `not_independently_confirmed`. The official-doc distinction is recorded in `C6_F3_BAOSTOCK_EXPLORATORY_BUNDLE_AUDIT_20261104.md`.

### Phase 3 quote snapshot trust hardening — 2026-11-04

The quote card no longer trusts an upstream `post_close_verified=true` boolean: it always labels the session/post-close property `未核验` until an independently verifiable server-side attestation contract exists. The displayed price remains presentation-only; forecast-input isolation remains covered by the preview tests. A forged provider payload claiming `post_close_verified=true`, `market_session_status=verified`, and `forecast_input_allowed=true` is rejected by the service normalization test. Results: quote UI **3 scenarios**, full Kline service **18 passed**, full daily forecast preview **8 passed**. One preliminary pytest invocation applied a `-k` selector across multiple files and deselected the preview file; that attempt is retained and excluded, and the complete files were rerun separately. Detailed hashes and logs: `C6_QUOTE_TO_PREVIEW_ISOLATION_REGRESSION_20261103.md` and `lab_tmp/c6_quote_snapshot_hardening_20261104/`.

This hardens the display boundary only. No post-close provider attestation exists, so Stage 3 source acceptance remains open; no forecast accuracy status changes.

### F3 reproducible no-token date-snapshot sample selection — 2026-11-04

The isolated BaoStock collector now supports a seed/date-bound deterministic sample from an exact completed date snapshot. A local-only run selected 100 codes from 5,223 explicitly classified SH/SZ equities in the existing 2026-10-30 snapshot; the selected list and source hashes are persisted in `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/prepared/sample-100-2026-10-30-seed-c6-internal-research-2026-10.json`, and details are in `C6_F3_BAOSTOCK_DETERMINISTIC_SAMPLE_20261104.md`. The added regression suite passed 7/7 and the collector compiles. A duplicate network attempt was stopped after 8 requests when the observed rate was about 20 seconds/request; only 5/17 universe snapshots completed, and no bars/factors were fetched. The incomplete attempt and its artifacts are preserved. This improves sample reproducibility, not data acceptance: rights and provider date-snapshot/PIT completeness remain unproven; F3 is still `not_accepted`, F4 is still `not_confirmed`.

### BaoStock deterministic 100-code sample and prepared-bundle audit — 2026-11-04

No API token was needed: the BaoStock Python collector uses `bs.login()` without a token; Tushare was not called. Reused the already hash-verified 17 October universe snapshots, selected 100 codes deterministically from the 2026-10-30 provider-returned snapshot, and collected October daily bars and adjustment-factor responses in one serialized, resumable process. The data pull completed 17/17 universe snapshots, 100/100 bar files, 100/100 factor response files, and 200 total API calls across the 10-code pilot and 100-code expansion. The prepared bundle has 100 securities × 17 open sessions = 1,700 expected rows; all 1,700 bars were observed, with zero missing selected-member bars and zero bars outside the selected provider snapshots. The factor endpoint returned 8 rows total across 100 files; this is retained as a coverage limitation, not proof of corporate-action completeness.

The development intake adapter now verifies and preserves the deterministic sample's seed/date/code list and binds it to the exact date-snapshot data and receipt hashes. Its focused regression is 10/10 passed; independent prepared-bundle audit is `passed_for_selected_exploratory_scope`. Bundle manifest SHA-256 is `EF345DCD3C543549BD81C1B42AD8B6D810090A6E31E4844ED2B3D008B2A56F59`; audit JSON SHA-256 is `E9F00614491E004B6260E9E486185120F01DA04EC610B716C277EF2E53ADD4A8`. Full denominator, hashes, paths, logs and audit limits are in `C6_F3_BAOSTOCK_RANDOM100_PREPARED_AUDIT_20261104.md`.

This closes a reproducible no-token exploratory acquisition and structural-preparation increment only. The source-use basis/redistribution rights, provider knowledge timestamps, historical PIT completeness and full corporate-action lineage remain unproven. Do not load the bundle into the trusted resolver or product path. F3 remains `not_accepted`; F4 remains `not_confirmed`, because no contemporaneous Lumo forecast snapshots or matured outcomes were joined and one month of market data cannot satisfy the registered 252-session prospective confirmation period.

### Candidate snapshot / forecast archive / UI regression closeout — 2026-11-04

Ran the targeted development regression sequentially after preserving an initial environment-sensitive attempt. The first combined invocation used `.venv-intraday` without `.venv-webui\Lib\site-packages` on `PYTHONPATH`, so the real Robyn `Headers` check failed to import `robyn`; a cross-process label append also surfaced a Windows `PermissionError` once under the parallel invocation. Neither failure was discarded. Re-running the auth module with the existing Robyn package path passed **5/5**; the concurrency case alone passed **1/1**. The test worker now includes child traceback text in any surfaced concurrency failure to improve future diagnosis.

Final sequential run: candidate snapshot service, request auth, P3 adapter, daily forecast repository, application service and preview service — **45 passed**; Robyn candidate-snapshot/daily-evaluation routes — **3 passed, 33 deselected**; candidate-pool UI — **6 scenarios**; quote snapshot UI — **3 scenarios**; daily-forecast UI — **10 scenarios**. No product service was started and no external market request was made. This is a local route/storage/UI contract regression, not real forecast-effect evidence.

Evidence under `lab_tmp/c6_current_goal_validation_20261104/regression-02/`:
- `python-core.log` SHA-256 `8D1FDA6B1558885017CC1557E28C7B139EA3D477499EC79B6618C3B022DFF34D`
- `robyn-routes.log` SHA-256 `E8BD12745F233EAE2B0052C9867A079FEBAEE583F0A3D061E5390AE879D3FAD2`
- `ui-candidate-pool.log` SHA-256 `BAE22B67689FAD6EFBEFDB4E7846AD6A00C9EC1143CDE8791ABB799AD246379B`
- `ui-quote-snapshot.log` SHA-256 `0BFBA6500813BE604A5C8804DA3AF201AC39259C4D4EB051EC13A1085F077FD5`
- `ui-daily-forecast.log` SHA-256 `E55714AB5584206BE697353ECBFF25709C7F483FB35E128F2A13DFD1246C100D`
- initial combined failure log: `lab_tmp/c6_current_goal_validation_20261104/core-01.log`, SHA-256 `A88CF652A349D0C7A37245DB8D616610EF811ACF035124AEF5045E8CD09FA721`
- focused auth rerun: `auth-robyn-env-01.log`, SHA-256 `27703F0A948EC1B90CE550E7E5D0564948852C0A0C4D3E94F75FA15AAF13A466`
- focused concurrency rerun: `concurrency-diagnostic-01.log`, SHA-256 `3F6755CF71491DE8F16DAA1729D98831C3971FC9E033CC7AF70B327D170B4819`

Relevant source hashes at closeout: `research/c6_baostock_intake.py` `056D018D97693A4F3BF07A69450ADA4C410FDC08829E615EE818FA13342D3B43`; `tests/test_c6_baostock_intake.py` `EB4ECF18815C02AD64414A7CBC043486A2F930AC8C4C5CC81B0F421DB1C6F8F0`; `data_store/daily_forecast_repo.py` `7EF45F26AB60F08867C9A938326D1FB7BB941FEEAAF9CB31F6BBFA91F194CABF`; `tests/test_daily_forecast_repo.py` `F038887D00FE25C8C97AE845CE9EDBFCF84CA2F306A816917F381A01528279CF`; `webui/services/c6_request_auth.py` `01091D9669449BBD5BEFCD77471B31E3195D73C8D6FF452B2E3BAA44D15DC4DD`; `tests/test_c6_request_auth.py` `D2488D1A395F3193974C916FE47935B13ED54EC67D9FD77212F6775BC6A752ED`; `research/c6_p3_adapter.py` `3C7219BFB7F2159926D38A5F77B82DD70492DB0034FCC098D14C82657675DB64`; `tests/test_c6_p3_adapter.py` `F659D260AA2B8071D82FC6E840A6BF685F7D2D4028E89DD60AE447A7BE0767EC`.

These results do not change acceptance: F3 data admission remains `not_accepted`, and F4 real effect remains `not_confirmed` pending admissible source/PIT and rights evidence, contemporaneous Lumo forecast snapshots, mature outcomes and the registered prospective confirmation period.

### BaoStock-to-Qlib input preparation adapter — 2026-11-04

Added `research/c6_baostock_qlib_adapter.py` and `tests/test_c6_baostock_qlib_adapter.py` for the pinned 100-security exploratory bundle. The adapter joins bar and coverage files by `(security_id, session)` instead of assuming matching line order; it keeps bars streaming, bounds the coverage index to the frozen 1,700-row denominator, verifies the source bundle hashes during reads, requires complete security/session groups, preserves the one-session embargo, and leaves forecast labels null. The real bundle converted to 1,000 train, 200 validation, 400 unlabeled forecast, 100 embargo-excluded rows, with 1,700 full-coverage records. Targeted adapter tests passed **5/5**; log and output hashes are in `lab_tmp/c6_public_data_intake_20261104/baostock_qlib_inputs/C6_F3_BAOSTOCK_QLIB_INPUT_PREPARATION_20261104.md`.

This adapter creates an exploratory intermediate JSONL profile, not Qlib-native provider binaries, and did not train or evaluate a model. Source-use rights, PIT completeness, source publication times, and full corporate-action coverage remain unresolved. F3 is still `not_accepted`; F4 is still `not_confirmed`. The next implementation step is a separately hash-pinned, offline Docker conversion/runner profile and fresh run-specific approval; no earlier signature may be reused.

### Separate BaoStock offline Qlib runner implemented — 2026-11-04

The BaoStock-specific host runner, container entrypoint, and Dockerfile are now implemented separately from the earlier DuckDB/2024 runner. The profile pins the exact prepared input hashes, full 1,700-row coverage denominator, date split, 1,000/200/400 train/validation/forecast counts, 100-row embargo, existing local Qlib lock, source hashes, and built Linux image ID `sha256:ce37889b3ff36bd00bef14a71da1252539e490ad63c7439105d5531d81434d18`. The image was built with `--pull=false --network=none`; it runs non-root and has no network, writable root filesystem, host output mount, or trading artifact path.

The adapter plus BaoStock runner target suite passed **10/10** in `lab_tmp/c6_public_data_intake_20261104/baostock_qlib_runner/validation-run-07/pytest-f3-bundle.log`. The final host verifier requires an exact result-key whitelist and rejects unexpected trading/order fields. The single-snapshot membership field is explicitly not treated as historical PIT membership. Independent read-only review passed for the final runner/test hashes. A fresh one-use approval was signed and the offline runner completed for run `bd8a9ab4-5f78-4a4a-b3b5-2b235d04cb60`: Qlib 0.9.7 executed, the host verified the container result, and 400 exploratory forecast rows were produced. Receipt SHA-256 is `5b2f0d1aa75b53af17d25bf200aeb57d228f2b48d880040d18a201fcad3666ea`; result SHA-256 is `804a95401cdc59d32140fca913dcc0d1622c1db54fa451b64996de403b75aa26`. The complete run record, approval/signature hashes, and logs are in `C6_F3_BAOSTOCK_QLIB_RUNNER_IMPLEMENTATION_20261104.md`. Qlib compatibility is confirmed only for this pinned exploratory bundle/profile; no forecast accuracy is measured.

No API token was needed: the run used the pinned local data bundle and network-disabled Docker container. F3 data admission remains `not_accepted` because rights, historical PIT membership, publication/knowledge times, and complete corporate-action coverage are not independently established. F4 remains `not_confirmed`; the 400 outputs are forecasts without mature, independently admissible labels and are not an accuracy result.

### F3 raw universe membership and transform re-audit — 2026-11-04

Extended the read-only prepared-bundle auditor to stream each original provider-returned universe snapshot and compare raw membership against all 1,700 prepared coverage claims. It now also verifies the 9,030-row `security_basic.csv.gz` dependency and independently recomputes both derived universe fields for all 126,432 rows across the 17 snapshots. The selected sample matched the raw provider snapshots and transform dependency with zero mismatches; the older v1 receipt omissions remain explicitly counted and were not rewritten as v2 evidence.

Focused regression: **6/6 passed**. The re-audit artifact reports 17 snapshots, 126,432 raw universe rows, 1,700 membership comparisons, 1,700 observed bars, and 0 membership mismatches. Details and exact artifact/log hashes are in `C6_F3_RAW_UNIVERSE_MEMBERSHIP_REAUDIT_20261104.md` and `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/bundle-random100-lineage2-raw-transform-audit-20261104.json`.

This closes a structural lineage cross-check for this exploratory sample only. It does not establish historical point-in-time completeness, provider knowledge timestamps, data-use/redistribution rights, or full corporate-action coverage. F3 remains `not_accepted`; F4 remains `not_confirmed` and no accuracy claim is made.

The current source-rights check found no explicit reuse/redistribution grant in the official BaoStock API/access pages reviewed. The local CNEquity source-policy mirror independently keeps BaoStock use/cache/redistribution terms `unknown`; its Apache-2.0 software license does not grant rights to the upstream data. The official access page does specify a 50,000-call daily cap and no concurrent connections; the collector is serial and configured below that cap. Rate-limit compliance is not data-use authorization. See the linked sources in `C6_F3_RAW_UNIVERSE_MEMBERSHIP_REAUDIT_20261104.md`; do not promote the bundle to trusted input.

### Bounded daily-input reader — 2026-11-04

Hardened `data_store/daily_forecast_input_reader.py` for long or malformed request ranges. Database result consumption now uses `fetchmany(256)` instead of `fetchall()`. Formal input admission stops before reading when the persisted range claims more than 5,000 daily bars, rejects an actual observation overflow even if the persisted count understates it, and caps the fetch-attempt denominator at 1,000 rows. This bounds the row materialization used by a single forecast request; admitted rows are still retained in memory because the current predictor and immutable archive consume the complete single-security sequence.

Verification: `test_daily_forecast_input_reader.py` **17/17 passed**; `test_daily_forecast_application_service.py` **7/7 passed**; `test_c6_daily_input_admission.py` **9/9 passed**; `py_compile` passed. The first reader-suite attempt was **16 passed, 1 failed** because the overflow fixture's second row fell outside its requested date range; the fixture was corrected to place the duplicate observation within the requested range, then the full suite passed. The initial failure is retained in the turn log; the final denominator-bearing logs are in `lab_tmp/c6_daily_input_reader_bounded_20261104/`.

Source and test hashes:

| File | SHA-256 |
|---|---|
| `data_store/daily_forecast_input_reader.py` | `58235368679B4991A9F81784A0C4CC595C7BFCFE5FB5757D2C3F759A6C5AE4DA` |
| `tests/test_daily_forecast_input_reader.py` | `A81393E3724085CB86C247127794E4165F6BA10E654D3052AEDDD78E7F6D8078` |

Final log hashes:

| Log | SHA-256 |
|---|---|
| `input-reader.log` | `0876B09EAA9752B6CE3396CEF951C6E3F247378EB6C69ACC6B81D772819399D4` |
| `application-service.log` | `166ED95CC84E38F732A8DED4C6F548DAAC90040F6B77F73E7FB10D2EB2992FA7` |
| `input-admission.log` | `3AFCF799482CFFC5902F6F7BE509C6DAA376D73A3FAF969223A45A621007DCEA` |

This is a bounded-memory/code-integrity improvement for the existing daily forecast path. It does not admit the exploratory BaoStock bundle, verify source-use rights, establish complete PIT or corporate-action history, or confirm prediction accuracy. F3 remains `not_accepted`; F4 remains `not_confirmed`.

### F4 prospective JSONL slot-index memory reduction — 2026-11-04

`research/c6_prospective_forecast_contract.py` already required streamed rows to be strictly increasing by `(security_id, prediction_session, horizon_sessions)`, but also retained a set containing every streamed slot. Removed that redundant per-row set for JSONL inputs: equality with the previous key fails as `duplicate_row_slot`; descending keys fail as `stream_rows_not_strictly_sorted`; exact denominator conservation plus membership validation establishes completeness. Sequence-based callers keep the order-independent set/digest behavior. This removes the validator's additional O(row-count) slot index for streaming input; the manifest and membership lookup remain O(requested slots), and this is not a constant-memory claim for the full validator.

Verification: `test_c6_prospective_forecast_contract.py` **28/28 passed**, including sequence/stream digest equivalence, an adjacent duplicate in sorted JSONL, out-of-order rejection, and full denominator checks. Python compilation passed. The complete output is `lab_tmp/c6_prospective_stream_memory_20261104/contract-stream.log`.

| File | SHA-256 |
|---|---|
| `research/c6_prospective_forecast_contract.py` | `5A755987E685A84BADE36BED4283AA5D6B44F8A4E82B8EAEA95F2B40014006C3` |
| `tests/test_c6_prospective_forecast_contract.py` | `28A079BA95E9DCFDDB7E712E4A48CE0D5049DCDF776154DA8ED3ED39DA7E3EEA` |
| `contract-stream.log` | `6E195BFB78893093726C78E7B1B5244E865A390862EABB6BFC0DD2BFBA860B39` |

This is an evaluator memory improvement only. It supplies no missing historical point-in-time universe, admissible source-use rights, synchronized Lumo forecasts, matured outcome labels, or prospective confirmation sessions; F3 remains `not_accepted`, F4 remains `not_confirmed`.

### F4 JSONL row-size guard — 2026-11-04

Added `MAX_JSONL_ROW_CHARS=1,048,576` to the prospective-contract JSONL validator. File-like sources are consumed via `readline(limit + 1)`, so an oversized record is rejected after a bounded read rather than allowing an arbitrarily large single line to be materialized by normal iteration. Generic iterable callers are also rejected before JSON decoding when a supplied line exceeds the same ceiling. The contract returns `jsonl_row_too_large` with the offending line number. This bounds per-row parsing, while manifest and membership-index memory still scales with the requested denominator.

Verification: `test_c6_prospective_forecast_contract.py` **30/30 passed**; Python compilation passed. Tests cover the bounded `readline` request and oversized generic iterable rejection, in addition to the slot-index and denominator contracts. Final log: `lab_tmp/c6_prospective_stream_memory_20261104/contract-stream.log`.

| File | SHA-256 |
|---|---|
| `research/c6_prospective_forecast_contract.py` | `5298946A2CC2BA6FC4B03552E4DDC5943A249B637E4393A75C37729991B4698E` |
| `tests/test_c6_prospective_forecast_contract.py` | `5DAA2BCCA6FCCF1DDFD1843B076BE33D97E8456F8934F1788F8B0DE06DD6F1CF` |
| `contract-stream.log` | `5830F9EF9AD06E5216F1FFD0948BD71AED94389E330EEA18A2DE48A4C9689FD1` |

The external-data and effect gates are unchanged: F3 remains `not_accepted`, F4 accuracy remains `not_confirmed`.

### F1 candidate archive list memory bound — 2026-11-04

Changed `C6CandidateSnapshotService.list_queries()` from materializing and sorting every archived path to `heapq.nlargest(limit, ...)`, retaining at most the requested 1–200 entries while scanning history. Metadata is obtained with `lstat()` so list ordering does not follow a planted symlink; selected paths still pass `_read_one()`'s regular-file/no-symlink and content-hash checks. Time complexity remains O(total archive files); path-selection memory is O(limit).

Verification: candidate snapshot service **8 passed**; focused Robyn route integration **3 passed** for automatic full-denominator archive before display truncation, authentication requirement, and account isolation. Initial service-suite run was **7 passed, 1 failed** because the test fixture used nanosecond timestamps that the Windows filesystem rounded to the same value; the fixture now uses timestamps separated by one second, and the complete rerun passed. This was a test-fixture precision issue, not a service failure.

| File | SHA-256 |
|---|---|
| `webui/services/c6_candidate_snapshot_service.py` | `7D3BE93B6953EBE01D527605627EF9F4B7B489DC5257BACCC1A7DB9E3C61115A` |
| `tests/test_c6_candidate_snapshot_service.py` | `69315EE5E3E64B3E7E9732825F21B4A6B6F8B3F8E0C4B60F3825CB3859F3980C` |
| `candidate-snapshot-service.log` | `03CB0A2810E11BEEF539A844CAE622D3104ED2EAD6ADCB76DA4C9E7A03A47058` |
| `candidate-snapshot-routes.log` | `E17864116D08FBA38C8DB1CAF248F27A3A9C6D2130A40BA477308CB3C7D60DCA` |

Logs are stored in `lab_tmp/c6_candidate_snapshot_bounded_list_20261104/`. Candidate snapshots remain immutable and account-scoped. This change does not authenticate the screener's upstream universe provenance; it remains `caller_declared_unverified` until independent source/PIT evidence is available.

### F1 candidate query stale-session response guard — 2026-11-04

The candidate-pool browser now binds each in-flight screener query to the current in-memory bearer session generation. Logging out or changing sessions while a query is pending invalidates that generation; when the response arrives, the UI discards it and reports `authorization_context_changed` instead of rendering an old account's result into the current page. The logout action also updates the query status immediately. The server request is not claimed to be cancelled: if the server already accepted it, its immutable snapshot remains scoped to the bearer account that authorized that request.

Verification: `node tests/test_c6_candidate_pool_ui.cjs` passed **7 scenarios**, including login-gated query, full-denominator archive, account archive display, logout clearing, and a deferred query that returns after logout. First run failed at a cross-VM `deepStrictEqual` assertion even though both fields matched; replaced that assertion with field-by-field checks and retained the failed log. No server, account database, or market-data source was used.

| File | SHA-256 |
|---|---|
| `webui/static/lumo_c6_candidate_pool.js` | `29C2BF8822067816DE572AB2D7A31219332FFEA4D66565E83A009639DE3E2FC5` |
| `tests/test_c6_candidate_pool_ui.cjs` | `5B2D2188514A51AF50EC6D614372EAE984CFDE09E299B695B8E79F611F65C357` |
| `candidate-pool-ui.log` (initial failed assertion) | `A64D4E002EF595DF05496026DA273F744309388FC495F1C4BE6116EE20D18220` |
| `candidate-pool-ui-02.log` (final 7/7) | `DE5C1C70ED060968D7E854DB05FEFC663B57F7DA58BBDCFAAE3E5E86102D7993` |

Logs: `lab_tmp/c6_candidate_query_session_race_20261104/`. This strengthens client-side account-context isolation; it does not establish upstream candidate-universe provenance or make F3/F4 data evidence eligible.

### F1 candidate logout revocation-result reporting — 2026-11-04

Logout continues to clear the in-page bearer immediately and invalidate the session generation, but now inspects the server response and catches transport errors. The UI reports successful revocation only after an HTTP-success response. For non-success responses or network errors it says the page token is cleared while server-side revocation is unconfirmed and the old server session may remain valid; candidate queries remain blocked locally until a fresh login. The UI does not retry automatically or restore the old token.

Verification: `node tests/test_c6_candidate_pool_ui.cjs` passed **9 scenarios**, covering confirmed logout, HTTP 503, network failure, local bearer clearing, denied post-logout query, and the prior stale-response guard. This is client-side session UX/security evidence only; it does not prove remote session revocation when the logout request fails.

| File | SHA-256 |
|---|---|
| `webui/static/lumo_c6_candidate_pool.js` | `BBA30998F78B31B5B449476FA375773D9ACF9139B476249C6F02FE83D2D24838` |
| `tests/test_c6_candidate_pool_ui.cjs` | `8A2D58A745FCDD0947BE7EF9042FA73537FC2A06EA92DCB3B48F2FC1EFF5CAE5` |
| `candidate-pool-ui-01.log` | `B345685B6D3B0963BB524223E6DC126F8456DA9311A62ACF53C24C160263A93F` |

Log: `lab_tmp/c6_candidate_logout_revoke_status_20261104/candidate-pool-ui-01.log`.

### BaoStock no-token dividend supplement — 2026-11-04

Confirmed from BaoStock's API documentation and installed SDK that `bs.login()` uses anonymous defaults and needs no API token. Added an optional bounded `dividends` phase to the isolated crawler, then acquired 300 code-year artifacts (100 seeded 2026-10-30 snapshot codes × 2024–2026) with 262 rows. The integrity audit verified all 300 hashes, sidecars, headers, request parameters, row counts, and the source sample hash. Initial three `MemoryError` attempts and their unreceipted 142-byte files were preserved; the files were quarantined, and a fresh process fetched only the three missing artifacts. Collector tests passed 9/9.

Evidence and limitations: `docs/research/c6/C6_F3_BAOSTOCK_DIVIDEND_SUPPLEMENT_20261104.md`. The supplement improves exploratory event coverage but does not establish complete corporate actions, provider rights, PIT membership or knowledge-time history. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.

### Two-year BaoStock sample history and cross-source action audit — 2026-11-04

Using the same no-token 100-code sample and the existing receipt-bound 2026-10-30 universe snapshot, fetched daily unadjusted bars and adjustment factors for 2024-11-04 through 2026-11-03. Both phases completed 100/100 artifacts with no fetch failures. A streaming read-only audit verified all sidecar/manifest hashes, code/date/request scopes, row counts, and cross-bound the sample hash to the 2024–2026 dividend package. It found 47,439 bars on 485 observed dates, 194 factor rows, and no duplicate bars or invalid numeric values.

The initial cross-reconciliation found 183 common unique (code, operation_date) keys, 11 factor-only dates, and no dividend-only dates. A dated external reconciliation now explains the 11 date mismatches as 5 IPO listing dates and 6 corporate actions (five cash distributions and one restructuring share transfer). This reconciles event type/date only; factor values and corporate-action completeness remain unproven. Five sampled current securities have fewer rows than the union of observed dates, and the panel is survivorship-conditioned because the sample was selected from a 2026 snapshot. Details and hashes: docs/research/c6/C6_F3_BAOSTOCK_TWO_YEAR_HISTORY_CROSS_AUDIT_20261104.md (final SHA-256 52E23B33D1DA480B064906CFE20FC818B542BD5883C6047B4CAE1FC9CC46A007).

This improves the exploratory F3 data package but does not clear rights, historical PIT, publication-time, or complete corporate-action gates. F3 remains `not_accepted`; F4 remains `not_confirmed` because no contemporaneous Lumo forecasts or matured labels were joined.

### F3 factor-date event reconciliation — 2026-11-04

The external source review reconciled all 11 factor-only dates in the 100-security history sample: 5 align with IPO listing dates and 6 with separately evidenced corporate actions. The latter comprise five cash distributions (including the corrected 301187 2025-04-18 special cash distribution) and one 300093 court-restructuring capital-reserve share transfer. A tokenless BaoStock yearType=report request for each corresponding code/year returned 9 rows across 11 successful requests and zero exact target-date rows; this confirms that the sampled dividend endpoint does not provide a same-date row for those events, not that its feed or adjustment factors are complete.

External notices and exchange listing notices are itemized in the cross-audit addendum; its final SHA-256 is 52E23B33D1DA480B064906CFE20FC818B542BD5883C6047B4CAE1FC9CC46A007. Supplemental BaoStock report-query manifest SHA-256: eb6ebb4df9c61140b9bfe56c203a8b6a4ecf4e8be2cbd924c5c32357610af3f0.

This closes the date-classification follow-up only. Source-use/redistribution rights, historical point-in-time universe completeness, provider publication/knowledge times, factor numerical correctness, full action coverage, synchronized Lumo forecasts, and matured labels remain open. F3 remains not_accepted; F4 remains not_confirmed. No code tests were run for this documentation-only update.
### BaoStock tokenless historical membership probe — 2026-11-04

A bounded no-token `bs.login()` / `query_all_stock(day=...)` probe succeeded. Raw returned row counts ranged from 6,529 (2024-01-02) to 6,845 (2025-06-20); the counts include indexes/other security types. For three issuer-confirmed IPOs, the response omitted the code on the prior trading day and included it on listing day: `sz.301275` (2025-03-10/11), `sz.301629` (2025-03-21/24), and `sz.301678` (2025-06-19/20). A Sunday query returned a successful empty response and is not treated as a valid pre-listing comparison. The initial 2025-03-21 process attempt failed locally before output; the unbuffered retry succeeded and the failure is retained in the probe report. Detailed observations and limitations: `docs/research/c6/C6_F3_BAOSTOCK_TOKENLESS_HISTORICAL_MEMBERSHIP_PROBE_20261104.md`. This is limited endpoint behavior evidence only: no full raw snapshots were persisted, rights and historical completeness are unresolved, so F3 remains `not_accepted` and F4 remains `not_confirmed`.


### BaoStock historical universe window and independent audit — 2026-11-04

Collected receipt-bound `query_all_stock(day=...)` snapshots for 70 trading sessions from 2025-03-10 through 2025-06-20, plus calendar and current security master (72 artifacts total); no OHLC or production data was fetched. The independent read-only audit passed all manifest/sidecar/hash/size/header/row-count checks, exact 70-session snapshot coverage, within-day duplicate checks, and 3/3 sampled IPO listing boundaries. It counted 476,761 raw universe rows and 360,125 SH/SZ stock rows classified via the current security master. This is bounded exploratory evidence only; historical completeness, delisted transitions, historical classification, provider knowledge time, and source rights remain unproven. F3 remains not_accepted and F4 remains not_confirmed. Full hashes and acceptance limits: `docs/research/c6/C6_F3_BAOSTOCK_HISTORICAL_UNIVERSE_WINDOW_20261104.md`.

### BaoStock delisting-boundary cross-audit — 2026-11-04

Cross-checked three receipt-verified date snapshots against issuer/exchange delisting notices. `sz.300117` remained in the 2025-04-30 snapshot with `tradeStatus=0`; `sz.300630` was present and tradable on 2025-05-21 and absent on its 2025-05-22 delisting date; `sz.300108` was suspended but present 2025-05-28 and absent on its 2025-05-29 delisting date. These checks reinforce that membership and tradability are separate, and that final trading date may precede the removal date. They are only three boundary examples and do not prove complete PIT history. Evidence and hashes: `docs/research/c6/C6_F3_BAOSTOCK_DELISTING_BOUNDARY_CROSS_AUDIT_20261104.md`. F3 remains not_accepted; F4 remains not_confirmed.

### F4 suspended-row target withholding regression — 2026-11-04

Added a focused synthetic contract regression for exchange-suspended members. It verifies the suspended row remains in the denominator with exchange-status evidence, is rejected if the status hash is missing, and cannot carry a target value. The full `test_c6_prospective_forecast_contract.py` file passed **31/31**. Evidence and source hashes: `docs/research/c6/C6_F4_SUSPENDED_ROW_CONTRACT_REGRESSION_20261104.md`. This closes a code-contract edge case only; F3 remains not_accepted and F4 effect remains not_confirmed.

### F3 runner unit/contract regression — 2026-11-04

Ran the four focused BaoStock/Qlib runner, generic Linux Docker isolation, and public-market sample parser suites: **38 passed, 3 subtests passed**. The test doubles verify pinned inputs, exact denominator/result checks, approval binding, and offline/read-only/non-root Docker arguments. No Docker container or network data request was executed by this test command. Full command, output log, and before-run source/test hashes: `docs/research/c6/C6_F3_RUNNER_ISOLATED_TESTS_20261104.md`. This advances the engineering gate only; it does not resolve BaoStock use rights, historical point-in-time completeness or publication times. F3 remains not_accepted; F4 effect remains not_confirmed.

### F3 public-source candidate audit — 2026-11-04

Reviewed GSAS, Zenodo, Hugging Face, CNEquity, and BaoStock documentation. GSAS is the most promising historical research candidate (DailyBar plus dividend and halt history), but the linked directory returned HTTP 403 and the public page does not specify a data license or PIT publication-time guarantees. Other packages either have no dataset license, expose only limited fields, or distinguish code license from upstream data rights. No source was admitted. Candidate-by-candidate coverage, retrieval result and required follow-up: `docs/research/c6/C6_F3_PUBLIC_SOURCE_CANDIDATE_AUDIT_20261104.md`. F3 remains not_accepted; F4 true effect remains not_confirmed.

### F3 GitHub release candidate structural recheck — 2026-11-04

Re-downloaded GitHub release `noblechang/a-share-data@FREE_DATA_v0`'s `ashare_pit.duckdb` to an isolated candidate directory using a 1 MiB streaming buffer. Downloaded size was 1,001,402,368 bytes and SHA-256 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`, matching the publisher's `SHA256SUMS.txt`. The pre-existing 2026-11-03 database has the same hash and size, so the new download adds no independent data evidence.

A read-only DuckDB 1.5.6 inspection (external access disabled, one thread, 512 MB DuckDB memory limit) confirmed 14,496,343 daily bars over 5,495 ids and 4,064 sessions (2010-01-04..2026-09-24), 5,559 security-master rows, 337 with delisting dates, and seven expected tables. It found zero duplicate security/date groups and zero bars outside the declared list/delist interval; three null-OHLC rows are suspended (`tradestatus=0`); 64 master ids have no bars. The schema has no provider publication/knowledge-time or revision-history fields.

The repository's research-only statement and its data-source list are recorded, but no explicit data license/source-specific written reuse grant was found in the visible repository. Exact file integrity and schema are useful for isolated engineering tests; source rights, PIT completeness, publication time, adjustment correctness, and full corporate-action coverage remain unproven. `F3=not_accepted`, `F4=not_confirmed`. No test suite or Qlib run was repeated. Details: `docs/research/c6/C6_F3_GITHUB_RELEASE_CANDIDATE_STRUCTURAL_RECHECK_20261104.md`.
### F3 bounded-memory row-key audit follow-up — 2026-11-04

The initial `COUNT(DISTINCT (security_id, trade_date))` scan OOMed; the failure log was preserved. Replaced it with a grouped duplicate-key scan returning scalar counts. The retry completed read-only with external access disabled, one thread, and a 512 MiB DuckDB memory limit: **14,496,343 rows, 0 duplicate groups, 0 duplicate excess rows**. Focused regression passed **5/5**. Evidence, failure/retry logs, JSON result, and source/test SHA-256 values are recorded in `C6_F3_GITHUB_RELEASE_CANDIDATE_STRUCTURAL_RECHECK_20261104.md` and `lab_tmp/c6_duckdb_audit_memory_fix_20261104/`.

The source bundle remains exploratory only; this code/test improvement does not clear source-use rights, PIT completeness, publication/knowledge-time, or corporate-action evidence. `F3=not_accepted`; `F4=not_confirmed`.

### F4 archive evaluator disk spool — 2026-11-04

Moved archive-scale observed-slot/security indexes and scored rows to a disposable SQLite spool with an 8 MiB page cache; rank calculation materializes only one daily cross-section. Focused archive evaluator, preregistration, and confirmatory-statistics suites passed **30/30**; py_compile passed. First attempts were retained and documented after OpenBLAS thread-memory allocation failures; the passing retry capped BLAS/OpenMP threads. Details, exact hashes, and limits: `C6_F4_ARCHIVE_EVALUATOR_DISK_SPOOL_20261104.md`. F3 remains `not_accepted`; F4 effect remains `not_confirmed`.
### F3 audit-window compatibility — 2026-11-04

Updated the independent BaoStock universe auditor so predeclared IPO checks run only when both dates are inside the audited calendar; out-of-window and partial checks are explicitly recorded as not checked. Regression **4/4 passed**; compatibility rerun on the original 70-session bundle verified 72/72 artifacts and preserved its 3/3 IPO checks. The in-progress 2025-10..2026-11 crawl still requires its own final audit. Details and hashes: `C6_F3_UNIVERSE_AUDIT_WINDOW_ADAPTATION_20261104.md`. Provider access rules confirm serial/no-concurrent use and a 50,000/day limit, but do not establish data rights. F3 remains `not_accepted`; F4 remains `not_confirmed`.

The current crawl then stopped at 221/261 sessions; its exact missing-session list, stale-lock check, artifact hashes, and guarded resume state are recorded in `C6_F3_BAOSTOCK_CRAWL_INTERRUPTION_CHECKPOINT_20261104.md`. A guarded helper is available at `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/resume_universe_crawl.ps1` (PowerShell parser check passed; SHA-256 `EDF6D7F49F7528B6BD4C23187F4FAC2A448E2082CFF39B9CAFA88642A926C16C`). No API token is required. The manifest and summary remain stale until the collector resumes and rebuilds them.

### F3 BaoStock universe crawl recovery and audit — 2026-11-04

The prior 221/261 stop described above was recovered in five serial, bounded login rounds. Current receipt counts are 261/261 universe dates and 263/263 artifacts; 33 historical provider-login errors are retained, while all date receipts now exist. The 2026-11-04 artifact is empty (0 rows) because collection occurred during that session, so only 260 dates currently contain populated membership rows. The independent audit passed file/manifest integrity (`passed_integrity_no_in_window_ipo_samples`); manifest SHA-256 `8113816ABB2E1AEC6B2EE27FC5F121E6DDE0A62E8FE6E73F0121AD2EB12909C9`, audit JSON SHA-256 `E4606881AE3E77C9B1A58837A915407E646DED1329418C02B176388EC55AA30C`. Detailed historical failures, five round logs, and hashes are preserved in `C6_F3_BAOSTOCK_CRAWL_INTERRUPTION_CHECKPOINT_20261104.md` and `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/`. This integrity pass does not establish reuse rights, point-in-time completeness, publication/knowledge time, delisting-boundary coverage, or full corporate-action evidence. `F3=not_accepted`; `F4=not_confirmed`.

### F4 model identity grouping correction — 2026-11-04

The read-only archive evaluator previously used `model_id@version` as its internal grouping key. Delimiter characters in either field could merge distinct model groups and their requested denominators. It now uses a canonical JSON tuple key and emits separate `model_id`, `model_version`, and `model_label` fields; the daily forecast UI reads the new label while retaining compatibility with older payloads. Collision regression, evaluator suite (**15 passed, 5 subtests**), daily forecast UI (**10 scenarios**), authenticated account-scoped evaluation route (**1 passed, 35 deselected**), and py_compile passed. Exact current file hashes and the scope boundary are recorded in `C6_F4_MODEL_IDENTITY_GROUP_KEY_FIX_20261104.md`. Market-source authenticity, PIT membership, archive-time authenticity, and mature labels remain unverified; `F4=not_confirmed`.

### F3 native Qlib provider runner closeout — 2026-11-04

The latest F3 technical runner now writes a temporary native Qlib day provider from the pinned exploratory BaoStock bundle, reads back the calendar/catalog/features/labels through Qlib, then trains and emits the full 400-row forecast denominator in an offline Linux Docker container. Approved run `9c73c780-cf8d-48fc-b6d6-1f88397e34bd` completed with exit code 0; focused regression: **45 passed, 3 subtests passed**. Independent read-only review found no critical defect in this technical path. Full hashes and the preserved earlier verifier failure are recorded in `lab_tmp/c6_public_data_intake_20261104/baostock_qlib_runner/C6_F3_BAOSTOCK_QLIB_RUNNER_IMPLEMENTATION_20261104.md`.

This closes only the Qlib runner plumbing check. F3 data/source acceptance remains `not_accepted`: reuse rights are unconfirmed, historical PIT membership/source knowledge time are unproven, and corporate-action/adjustment coverage is incomplete. F4 effectiveness remains `not_confirmed`; these outputs are not accuracy results and do not start the 252-session confirmation period.


### Current five-capability focused regression — 2026-11-04

The current development tree passed **217 Python tests + 10 subtests** and **22 Node UI scenarios** across candidate snapshots, authenticated API/account scope, P3/C6 contracts, quote isolation, F3/F4 evidence plumbing, and forecast archive evaluation. Complete test inputs and source/test hashes: `docs/research/c6/C6_CURRENT_CROSS_PHASE_REGRESSION_20261104.md`. This confirms current code contracts only; it does not change F3 data/source acceptance (`not_accepted`) or F4 true-effect status (`not_confirmed`). The first run's missing-Robyn environment errors remain preserved in `lab_tmp/c6_end_to_end_focused_regression_20261104/run-01/`; no dependency was installed.
### F5 isolated Chromium browser smoke — 2026-11-04

Current daily-forecast template/CSS/client rendered in installed Chrome headless using a loopback-only isolated static harness. Synthetic interaction flow passed nine checks for pre-login disabled state, login enabling/clearing password, fixed `not_confirmed / not_accepted` rendering, GET method, Bearer session propagation, and synthetic archive denominator. Desktop screenshot and DOM dump hashes, exact source hashes, and scope limits are in `docs/research/c6/C6_F5_CHROMIUM_ISOLATED_BROWSER_SMOKE_20261104.md`. This is not a live Robyn/user-session integration or F5 full acceptance. A nominal 390px screenshot had a measured 512px CSS viewport and is excluded as mobile evidence. F5 remains incomplete; F3 remains `not_accepted`; F4 remains `not_confirmed`.
### F1 current-source Chromium browser smoke — 2026-11-04

Re-ran the existing candidate-snapshot Chromium harness against the current candidate JS and desktop template/CSS with installed Chrome and current source hashes. **8 scenarios passed**, with no page errors or document horizontal overflow at 1280×900 and 390×844; screenshots were visually inspected. All API calls were intercepted with synthetic data. Exact source/artifact hashes and limitations: `docs/research/c6/C6_F1_CURRENT_CHROMIUM_BROWSER_SMOKE_20261104.md`. This does not prove live Robyn/account isolation or source authenticity/completeness. F1 code/UI contract remains pass; real source acceptance remains a separate gate.

### Current-source daily forecast and after-close quote Chromium smoke — 2026-11-04

The prior attempt stopped before browser launch because the isolated harness used Windows' default text encoding to read the UTF-8 template (`UnicodeDecodeError`). That failure is retained in `lab_tmp/c6_chromium_current_20261104/daily/run.log`. The harness was corrected to read UTF-8; no product source was changed for this correction.

Installed Chrome 156.0.8078.80 then exercised the current template fragment, `lumo_c6_daily_forecast.js`, and `lumo_c6_quote_snapshot.js` with synthetic, intercepted API responses only. **14/14 assertions passed**, including quote HTML escaping and forecast-input isolation; login, account evaluation, pinned model loading, fail-closed formal forecast without trusted source; logout revocation while a model-load response is delayed; no browser token storage; and no page errors or document/status overflow at desktop 1280×900 and mobile 390×844. Screenshots were visually inspected. The evaluated output continues to state `not_confirmed` / `not_accepted`.

Reproducible artifacts and complete hashes are in `lab_tmp/c6_chromium_current_20261104/daily/run-manifest.json` (SHA-256 `4DD765DBA6198CA9393A43E3AEF4AFC39EE8CFEBF924E63821A671B828B2032C`). The desktop screenshot is 1280×900 and the mobile screenshot 390×844.

This adds current-source isolated browser evidence for the component and quote UI only. APIs were mocked; no live Robyn app, production API, actual account, real quote provider, or forecast model was used. It does not establish full F5 integration or forecast-effect acceptance. `F5` remains incomplete, `F3=not_accepted`, and `F4=not_confirmed`.

### Current-source full-page Chromium-to-Robyn integration — 2026-11-04

Re-ran the complete `stock_analysis_home.html` page in installed Chrome against the current development sources and actual Robyn route handlers via `robyn.testing.TestClient`. All required API paths were exercised: K-line, C6 preview, login, account archive evaluation, model load, formal forecast and logout. The isolated K-line provider, credentials and model runtime were synthetic. The formal forecast correctly returned **503** with the trusted evidence resolver disabled; no forecast was archived, and the page continued to report `not_confirmed` / `not_accepted`.

Desktop and mobile screenshots were visually inspected (1280×900 viewport, 390×844 viewport); no document horizontal overflow or browser page errors were observed. The Python socket guard recorded **0 non-loopback attempts**; browser requests were intercepted and non-local DNS was denied. The app was exercised only through `TestClient`, not a production or listening service. Its temporary user/database root was under the run directory.

The initial harness run log includes import-time Robyn route-registration messages and a temporary test SQLite path; it does not represent a production database or service. This run has 12 intercepted page API requests, including isolated dashboard stubs. Full result, route list, exact hashes and screenshot dimensions: `lab_tmp/c6_chromium_current_20261104/daily/robyn-integration-manifest.json` (SHA-256 `989112BC76C7B90AB855AC0AA8D8B535D117EFDDAB6AEB6682BC7AEA2917F2E6`). The associated result is under `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-153900/`.

This verifies current F5 product-page-to-handler wiring and fail-closed behavior using synthetic inputs. It does not verify a deployed authenticated browser session, real source resolver, real after-close quote provider, or forecast accuracy; F5 remains incomplete, F3 remains `not_accepted`, and F4 remains `not_confirmed`.

### Current-source candidate snapshot Chromium-to-Robyn integration — 2026-11-04

Ran installed Chrome against the current screener template/CSS/client and actual Robyn login, screener, snapshot-save/list/detail, and logout handlers through `robyn.testing.TestClient`. Candidate membership was a synthetic 120-row fixture; the API response displayed 10 rows and archived the full requested denominator (42 included, 78 excluded, 0 not evaluated) into the real snapshot service and a disposable per-run account store. The test checked login gating, query filters/sort/limit, archive intent, complete detail/hash fields, no private member list in the screener response, logout cleanup and no browser storage of the token. It passed with **5 API route requests, 0 page errors, and 0 non-loopback Python socket attempts**. Desktop/mobile screenshots were visually inspected at 1280×900 and 390×844; document horizontal-overflow checks passed.

Full JSON, API transcript, screenshot dimensions, and exact current source/test SHA-256 values are in `lab_tmp/c6_chromium_current_20261104/candidate-robyn-integration-manifest.json` (SHA-256 `078A94A320302F4CB5259215ADB46C325F1DE9CB470A29D35D6A110A4A838D9D`). Run artifacts are under `lab_tmp/c6_candidate_robyn_browser_e2e_20261103/run-154738/`.

The real persistence and Robyn routes are exercised, but the screening results themselves are injected synthetic data with `caller_declared_unverified` provenance. This does not verify real candidate-source authenticity, full point-in-time coverage, deployed session identity, or market data. F1 code/UI integration is verified for this synthetic path; source acceptance remains separate. F3 stays `not_accepted`; F4 stays `not_confirmed`.

### F3 public-data license and evidence audit — 2026-11-04

A read-only review of five alternatives found no new data package meeting the complete F3 bar. The Hugging Face `zcxi/suju` card declares CC BY 4.0 but identifies no upstream provider or capture/revision times and has no PIT membership or corporate-action ledger; the Zenodo candidates either leave the license field blank or provide close-only fields; the GitHub daily OHLC repositories reviewed show no explicit dataset grant and do not provide historical PIT membership; CNEquity's Apache license covers its code while its README says source data remains governed by upstream licenses and is not bundled. Candidate-level scope, exact URLs and dispositions are recorded in `docs/research/c6/C6_F3_PUBLIC_DATA_LICENSE_AND_EVIDENCE_AUDIT_20261104.md`.

This search adds no accepted data source. F3 remains `not_accepted`; F4 true effect remains `not_confirmed`. No dataset was downloaded or test run for this documentation-only audit.


### R02 pre-bars integrity audit — corrected 2026-11-04

This replaces the malformed insertion below this heading that contained unexpanded PowerShell variables and control-character damage. The prior reported statuses remain, but any missing placeholder hashes in that insertion were not evidence.

The independent read-only audit JSON reports `passed_integrity_no_in_window_ipo_samples`: 263/263 manifest artifacts checked, 261/261 universe dates present, 1,869,679 raw universe rows and 1,348,284 SH/SZ rows classified using the **current** security master. No predeclared IPO boundary sample fell within this date window, so that finding is not a historical PIT check. `crawl_summary.json`'s `total_rows=1,879,109` includes the 1,869,679 universe rows plus the calendar (400) and security master (9,030); it is not a conflicting universe count.

Verified artifact hashes:

- Audit JSON `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/r02-pre-bars-integrity-20261104.json`: `B3B0168869D788FE854BB43110307E2FC6951A2364479D9AAF6A04DB21508CD4`.
- Audit script `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/audit_baostock_universe_window.py`: `2C4F15870076546E576129B1B132F26654159E7365C29555B16540588DC649C8`.
- R02 manifest `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/output/universe-252ish-2025-10-01_2026-11-04-roundrobin-r02/manifest.jsonl`: `8113816ABB2E1AEC6B2EE27FC5F121E6DDE0A62E8FE6E73F0121AD2EB12909C9`.
- R02 crawl summary at this checkpoint: `0F592D8E7D72C9C82E21003156AC3ECFE05D87FC4A2AB481F1E340A29EDCF95D`; 261 universe snapshots, 0 bars, 0 request-identity mismatches; local-day API count reached 1,000.
- R01 summary: `E9160F0115864CACE46BDDDBF3836FA11146727C9FF70973639959E1B882727B`; it contains 703 completed bar artifacts with 703 identity mismatches and remains excluded from evaluation.
- R02 bar-resume wrapper `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/resume_roundrobin_bars.ps1`: `9B991025786D76941CEC55797230B9802317DAB8631FBF70C6668510105158B3`.

The R02 audit verifies artifact integrity and exact calendar coverage only. It does not establish historical point-in-time stock classification, provider publication/knowledge time, data-use rights, delisted transitions, or corporate-action completeness. F3 remains `not_accepted`; F4 remains `not_confirmed`. The crawl summary records the daily API cap as exhausted; no resume collection is authorized by this audit.

### BaoStock resume-identity regression — rerun with retained evidence (2026-11-04)

Ran the complete offline `test_baostock_receipt_lineage.py` file on Python 3.11.5: **10/10 passed**, exit code 0. The tests use temporary fixtures/fake provider results; no live BaoStock call, production service, or database was used. Test and crawler hashes were unchanged across the run.

- Test file: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/test_baostock_receipt_lineage.py`, SHA-256 `EAF53EE6CE0AFD8EAD468A8BCD1D46C03C9FEF811AE6AC4D71356198F081F8B5`.
- Crawler: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/baostock_pit_crawler.py`, SHA-256 before and after `1C017CA7DF490C3BCEAF763EC337528767ABF47C9C350BC5D96CC1B7C86299B1`.
- Raw output: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/resume-identity-regression-20261104-run-01/unittest.log`, SHA-256 `659B1919BBE6526F314DE71FEC4FBD5706EBAE970D4270D80D9155CA1668567F`.
- Run manifest: `lab_tmp/c6_public_data_intake_20261104/baostock_crawl/audits/resume-identity-regression-20261104-run-01/run-manifest.json`, SHA-256 `3C43575062020E84930E2886BA2FF6F182645B414CEBE2DB2EC807408E135D8E`.

This confirms the resume-identity guard only. It does not admit BaoStock data to F3, establish PIT or provider rights, or confirm F4 forecast effect.
## 2026-11-04 addendum — AlphaDojo intake and F3 regression

- Added the optional read-only AlphaDojo Parquet structural auditor at `research/c6_alphadojo_parquet_audit.py` (SHA-256 `2eb690c9bb46ad4b10fa455fe287a4c23e3555bf7ea1970729c13f08e7f4e669`) with focused tests at `tests/test_c6_alphadojo_parquet_audit.py` (SHA-256 `f2ea6242bc7538234b7bfdc57cb3687a573ac9f362eeeef6243ddb79e89eba1c`). It reads 32,768-row PyArrow batches and uses a temporary SQLite key spool; the full table is not retained in process memory. The report preserves `not_accepted` / `not_confirmed` statuses.
- F3-focused regression across the AlphaDojo auditor, F3 real-market/BaoStock/Linux runner contracts, and public-data streaming/audit tests: **67 passed, 1 skipped, 3 subtests passed**. `test_c6_public_parquet_audit.py` was skipped because DuckDB is absent from `.venv-intraday`; no package was installed for this run. This suite did not execute Docker on the AlphaDojo data.
- Full AlphaDojo scan: `lab_tmp/c6_public_data_intake_20261104/audit/alphadojo-global-key-audit-v3-20261104.json` (SHA-256 `f3ad972904097d9f6c944a86f14d00659b685a126d33d995eb59dd468ee905c3`). It confirms 3,071,000 globally unique A-share-suffix `(symbol, date)` keys, but not underlying rights, stock-only instrument type, historical PIT membership, or action knowledge-time. F3 remains `not_accepted`; F4 remains `not_confirmed`.
- A fresh Docker check found Docker Desktop processes present but `com.docker.service` stopped; `docker info` timed out and this execution context could not open the service to start it. No container was started and no prior signature was reused. Existing approvals bind older runner and input hashes, not the AlphaDojo file.
- Next local gate for an AlphaDojo Qlib plumbing run: start the Docker Desktop service from an elevated Windows PowerShell session, then freeze and review a new hash-bound run request. Even if it passes, the result will remain exploratory and will not prove F4 accuracy.
Correction — runner compatibility: the current `research/c6_f3_real_market_runner.py` and its container entrypoint are frozen to the earlier BaoStock-derived sample, including fixed input hashes and denominators. They cannot consume the AlphaDojo file directly. Before requesting a fresh signature, implement and test a separate AlphaDojo-to-Qlib adapter/entrypoint (or an explicitly versioned generalization), then freeze its hashes. Docker daemon recovery is also required before creating a request that binds the local image ID.
## F3 AlphaDojo R03 update — 2026-11-04

The one-use offline Qlib model-API smoke completed as run c6-alphadojo-20261104-r03. The launcher returned exit code 0; Qlib 0.9.7 produced 2,839 forecast rows from 13,234 input rows. An independent Windows-side check matched every output (code, session) key to the complete input forecast split, verified uniqueness, finite predictions, all bound input hashes and the output receipt hash. The smoke scope is LGBModel fit/predict through a custom DataFrame adapter; it does not use the native Qlib provider.

The result is recorded in docs/research/c6/C6_F3_ALPHADOJO_R03_QLIB_SMOKE_20261104.md (SHA-256 6ee496fefbb51dfba4746fbd7be6f4fc09359282d2bc806f10a279d31260eb39). Its signed run payload and approval are one-use and consumed. The preceding R02 interruption remains preserved in C6_F3_ALPHADOJO_R02_INCOMPLETE_RUN_20261104.md.

This closes the approved Qlib model-API smoke step only. F3 full data-source acceptance remains not_accepted: source-use rights, authoritative point-in-time membership, instrument/corporate-action/calendar semantics and feature-availability lineage remain unproven. F4 true Lumo forecast effect remains not_confirmed; the R03 retrospective model run is not a contemporaneous Lumo forecast evaluation and does not count toward the preregistered 252-session confirmation period. Forecast-only scope and trading_artifacts_allowed=false remain unchanged.
## C6 expanded all-unit regression — 2026-11-04 run-02

Ran all 36 top-level Python test modules matching tests/test_c6_*.py and tests/test_daily_forecast_*.py, followed by all 3 matching C6/daily-forecast Node UI contract files. Python result: **288 passed, 0 skipped, 10 subtests passed, 0 failures/errors**, exit 0. Node result: **22/22 scenarios passed**, exit 0. Test source hashes were recorded before and after and no test source changed.

The earlier run-01 had 3 skips because this host's existing .venv-intraday and .venv-webui lack PyArrow and DuckDB. For run-02, downloaded only binary wheels from official PyPI and verified both wheel SHA-256 values against the corresponding official PyPI JSON metadata. Installed offline with --no-deps and --require-hashes into a run-local temporary target; neither project virtual environment nor product dependency files were changed.

- Run directory: lab_tmp/c6_all_unit_regression_20261104/run-02/
- Manifest SHA-256: E34E6AFED83EDB17C620FB121099F2BBF385BACB5F5077C92C5D9B72DEF6503A
- Python log SHA-256: C8FF61C48D2BDC783E210AA02AF9A1E7ECA69D79FAF4771565009A8C9167188F
- Node log SHA-256: E08F2A35B5AD32FEAB7628207F59B803A0D96F040EB90BC04BA03A0DAB65EA25
- Optional dependency lock SHA-256: 41CB2CD3E09134CC1F7ADF071CB70D6599AD7B641E25EBF710D65B24ED6B12D7
- Dependency intake receipt SHA-256: 41C60FC747EE0DA9B261E4807B2825333C25B0878BA5C8C3819B6B62EAE81C9D
- PyArrow 26.0.0 wheel SHA-256: 13B0972A3DC71B642050D1BC72664A3916E14F59C943D8C1368154D6E4B0C2D5
- DuckDB 2.0.0 wheel SHA-256: A387D4907B535A4BD82BA8AEDE6809D0BF023DFBB21362832F3C9848AEA7743C

This closes the optional Parquet/DuckDB unit-test skips for the selected C6 unit set. It does not turn the unit suite into a full repository regression and does not prove data-source rights, PIT completeness, live deployment/session behavior, or real forecast effectiveness. F3 remains not_accepted; F4 remains not_confirmed; forecast-only scope remains unchanged.
