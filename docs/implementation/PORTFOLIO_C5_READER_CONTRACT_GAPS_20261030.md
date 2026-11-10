# C5 Reader 接线缺口与只读落地合同（2026-10-30）

## 范围与结论

本文件基于 working 树源码静态核对，解释 C5 的 candidate/account/price reader 当前为何留空，记录最小只读接线设计、证据边界、分包关闭条件和需主管确认的合同。本次只新增本文件；没有改 C1/C4、reader、路由或认证/测试源码，没有导入模块、运行测试/服务、读取生产数据或做真实取数。以下所称“只读”是目标 reader 对既有 tenant 数据的访问合同，不代表当前请求路径已经做到绝对零文件系统写入。

结论分三层：

1. 有可实现的 tenant-scoped 本地只读路径。论文账户来自用户的模拟账户 SQLite；行情最有 provenance 的存储是不可变 OHLCV observation ledger。
2. 当前 W4 账本能自洽验证一个已持久化 roster 的行数、代码集合和哈希，但只代表 `candidate_pool`，不能证明全市场完整，也不能认证供应商来源。当前 producer 输入字段还使它必然 non-evaluable。
3. 即使把三个 callback 接上，当前价格 C1 仍要求 `basis=quote` 与时区明确的 `price_at` / `received_at`；OHLCV close 的当前 schema 无法无歧义提供全部语义。未决合同前，预期状态应保持 blocked/data_incomplete，不得合成 ready。

源码行号以本文件编写时的 working 树为准。

## 一、接线口、tenant root 与禁止副作用

- `webui/robyn_app.py:1384-1397` 的 `_portfolio_service_for(root)` 创建 `PortfolioSnapshotService(candidate_reader=None, account_reader=None, price_reader=None)`，并把 C5 snapshot repository 置于 `root/data/portfolio_c5`。
- `webui/services/portfolio_snapshot_service.py:18-27, 58-83, 117-168` 定义回调接口：candidate `(source_id, source_kind)`，account `()`，price `(codes, as_of)`；`capture()` 只调用每个已配置 reader 一次。Candidate callback 没有 `as_of` 参数。`PortfolioService.build()` 在 `webui/services/portfolio_service.py:452-492` 把 `source_id/source_kind/as_of` 交给 C1 capture。
- `_run_portfolio_build` 在 `webui/robyn_app.py:1409-1433` 拥有可信 `current_user_id()` 和后台 job 参数，因此最小接线点是从此处将 server-validated uid、trusted root、请求 `source_id/source_kind/as_of` 作为闭包上下文传给 build 专用 factory；不要让 reader 从请求中接收文件路径，也不要自动选“最新记录”。按用户确认，初始来源改为一个显式已保存的 query-and-save history id：`source_id=query-save:<safe-history-id>`、`source_kind=batch`。W4 是可选来源，不作 fallback。Legacy history 缺 roster/version envelope 时必须 incomplete。
- Tenant root 当前由 `webui/core.py:6549-6552` 调用 `tenant_root()`；`webui/services/user_context.py:17-23` 对 root 执行 `mkdir(parents=True, exist_ok=True)`。所以严格“无文件系统写入”要求先用不创建目录的路径解析，并在 root 不存在时 fail closed；不能在首次请求时靠 `_account_root()` 补建目录。
- 用户 scoped DB 路径是 `<trusted-root>/data/lumo_data.sqlite`，见 `data_store/connection.py:41-78`。不能用 `data_store.connection.get_conn()`：`data_store/connection.py:82-106` 会创建 parent、连接/建库、迁移 schema；`db_path()` 还可能复制 legacy DB。也不能用 `data_coverage_repo.load_observation_batch/load_observation_for_event()`：`data_store/data_coverage_repo.py:494-532` 调 `_ensure_tables()`，包含 CREATE/ALTER/trigger DDL。
- 只读实现应先要求 `<trusted-root>` 和 DB 文件已存在，然后打开 SQLite read-only URI，并由 account/price 两 reader 共用一个只读 transaction/connection。只读 transaction 结束后关闭连接。所有路径都由认证后的 uid/root 派生，不接受用户路径；missing file/table 不创建、不迁移，直接回报缺失证据。

## 二、Candidate：本地有 W4 roster，缺 assessment 与来源完成性证据

### 存储与当前分母

- W4 写入器为 `data_store/decision_snapshot_repo.py:77-171`：每个 `run_id` 写入 `manifest.jsonl`、`candidates.jsonl`、`outcomes.jsonl`、`events.jsonl`；manifest 自带 `roster_count`、eligible/ineligible/unknown 计数和 `universe_snapshot_hash`；每条 row 带 `run_id` 与 `record_sha256`。同一 run id 不允许不同内容覆盖。租户路径来自 `webui/core.py:6554-6613` 的 per-user service construction（stock-push state 在 `root/data`）和 `webui/services/stock_push_service.py:132-146`（ledger root 为 state path 的祖父目录下 `runtime/research_ledger`）。
- 现有 reader 的确只读固定路径：`webui/services/portfolio_w4_candidate_reader.py:178-198, 252-260`，并检查 manifest 一条、roster 行数、唯一代码、row hash、universe hash 及 requested roster 一致性（`285-306, 362-387`）。此处 `roster_count` 是“被写入的该次 roster 的精确分母”，不是自动证明上游 universe 的全量分母。
- 现有生产创建逻辑明确把 R5 定义为“bounded pre-filter candidate pool”：`webui/core.py:926-966` 从 `sh_sz_rows` 建 roster，再补显式扫描输入；`974-986` 的 `r5_screen_meta` 记录 `requested_snapshot_limit=6000`、`provider_raw_source_hash=None`、`provider_first_available_at=None`、`full_market_coverage="unknown"`。完成的 W4 snapshot 又写 `universe_coverage="candidate_pool"`、空 `input_refs`（`webui/core.py:5450-5510`）。因此可报告并使用的分母最多是“该次完整持久化 candidate pool”；不得标为全市场。
- `DecisionSnapshotService` 需要 `universe_coverage == "full"` 和非空 `input_refs` 才能消除相应 non-evaluable reasons（`analysis/decision_snapshot_service.py:49-88`）；它把 snapshot 级 `received_at` 和 `received_at_origin` 复制到行上，缺失时 origin 变 `unknown`（`154-161, 236-247`）。当前 core snapshot 未提供这两个字段，来源 meta 又没有 source hash/first-available time；逐股 R5 member 初始字段只有 code/scope/screen 状态等（`webui/core.py:945-964`）。它们不能被事后改称 assessment receipt。
- W4 protocol pin 也未接通：reader 要求构造时传 deployment-pinned `expected_protocol_id` 和 SHA-256，并核对 manifest 中 `protocol_id/protocol_hash`（`webui/services/portfolio_w4_candidate_reader.py:181-189, 297-302`）；当前 core 写 `protocol_id` 但 `protocol_hash=None`（`webui/core.py:5492-5505`）。不能从 W4 自身 hash 推断 deployment pin。
- 当前 `PortfolioW4CandidateReader` 还无条件记入 `source_origin_not_independently_authenticated` 与 `w4_candidate_assessment_timestamp_semantics_unverified`（`webui/services/portfolio_w4_candidate_reader.py:359-360`）。它要求逐股 `assessment_ref`、`score`/`decision_score`、`score_validation_status`、row `received_at` 和 `first_available_at`（`404-430`），但当前 producer 未写可信逐股 assessment ref/receipt；score validation 明确是 `research_only`，类型是 `heuristic_ranking_not_forecast`（`439-445`）。即使 hash 和 count 都匹配，当前记录仍不会完整 ready。

### 最小 candidate 接线与 producer 补充

1. Candidate factory 根据 `source_id=w4:<run-id>` 定位 tenant root 的固定 W4 目录；拒绝任意路径与隐式 latest。`source_total` 取同一 run manifest `roster_count`；`requested_codes`、实际 `records` 应从同一 `candidates.jsonl` 完整读取结果生成，count/unique/hash/roster identity 全部验证。当前 reader 的 constructor 需要外部 `requested_codes`（`178-190`），而 C5 payload 没有代码 roster；建议把 W4 manifest+roster 定为唯一 cohort source，在 reader 内单次读取后生成 requested set，避免客户端必须上传数千个代码，也避免双读不一致。
2. 只有当 `len(rows) == roster_count`、代码唯一、universe hash匹配、source 表示该候选池完整且没有截断时，才允许 `complete=True`。未做个股 assessment 的 member 仍须保留为 failed/missing denominator member，不能删掉后把剩余行冒充完整。
3. W4 producer 至少需为每个被评估 member 持久化可追溯的 assessment record/reference、record content hash、实际 score、assessment status、assessment capture/receipt time、`received_at_origin`、`first_available_at` 及所依据输入的 refs；其 hash 必须在生成时由可信 server writer 从实际 assessment bytes 计算。缺字段成员留在分母但阻断 candidate snapshot readiness。
4. `source_total`/manifest roster 证明 stored-pool completeness；只有另外有被接受的上游 universe identity、完整水位、无截断证据时，才可宣称全市场。R5 当前 metadata 不满足这个条件。

### 不可替代的数据

- `webui/services/screener_candidate_snapshot.py:120-203, 211-346` 是纯函数，不读写持久层。它规定 `source_total` 是完整匹配分母，漏填/截断就阻断；输入 hash 只作 integrity，并明确来源/用户/ref 是 caller-asserted（`191-203, 241-242`）。代码注释明确 `opp_score` 不映射成 `score`（`1-7`）。
- `webui/services/stock_screener_service.py:413-455, 711-737` 返回 filtered screen rows；`limit=0` 才不由该服务截断，并同时返回 `total_matched`/`returned`。行上 `opp_score` 是机会排行字段，不包含 C1 所需逐股 assessment contract。返回全 screen 结果仍不等于评估全 universe。
- `webui/core.py:5686-5696` 的 `stocks_truncated` 标记批量结果展示/历史列表是否截断，不能用该展示名单作为全逐股分母。Opportunity 表 `data_store/schema.py:343-382` 记录一次 run 和 `opportunity_item` 的排名/score/scores/signals 投影；`data_store/opportunity_prices.py:117-165` 做入选后的收益回算。这两者都不是完整可认证的当前 C1 candidate assessment。

## 三、Account：只读模拟账户可接，缺历史快照与锁定数量口径

- 用户 root 的本地库表定义在 `data_store/schema.py:260-300`：`paper_account(id, initial_cash, cash, created_at, updated_at)`；`paper_position(ts_code, name, qty, avg_cost, opened_at, updated_at)`。它是每用户 `id=1` 的模拟账户，不是历史时点账户账本。
- 最小 SQL adapter 只查现存 `paper_account WHERE id=1` 与 `paper_position WHERE qty>0 ORDER BY ts_code`。映射为 `source_id=paper_account_sqlite_v1`、`account_id=paper:1`、`source_kind=paper`、`cash=paper_account.cash`、positions 的 `code=ts_code, qty, avg_cost`。`reported_equity` 不存在则省略，不能用 `initial_cash` 冒充 cash 或 equity。账户行不存在时返回 no-account，不插入默认账户。
- C1 `build_account_snapshot()` 要求 account `account_id/source_kind/cash/valuation_at`，positions 的 `qty/available_qty/locked_qty` 且 `available_qty + locked_qty == qty`；持仓价值只能使用可用 C1 price snapshot 中的 quote（`analysis/portfolio/contracts.py:554-567, 590-633`）。`paper_position` 没有可卖/冻结数量字段，不能凭空证明 `available_qty=qty`、`locked_qty=0`。
- `PaperTradingService.ensure_account()` 会在缺行时 insert（`webui/services/paper_trading_service.py:196-206`）；`account_summary()` 会调用它（`227-230`）；`positions()` 调用 `_quotes()` 并以 avg cost 回退报价（`257-282`）。不得用它们做 C1 adapter，也不得用 avg cost 伪装 quote。
- `created_at/updated_at` 是状态创建/变更时间，不是历史估值快照。没有按 `as_of` 回放现金与持仓的 ledger。最小合同只支持当前 server capture：server 生成 `as_of` 并在同一只读 DB snapshot 读账户/持仓/价格；请求较早 `as_of` 时拒绝纸面账户 source，除非未来实现历史账户快照。可否把模拟账户所有 `qty` 当 fully available 是明确的主管决策，不能由 adapter 默认。

## 四、Price：优先 observation ledger；日线 close 不自动等于 quote

### 可验证到哪里

- `market_daily` schema（`data_store/schema.py:120-128`）只有 ts_code/trade_date/OHLCV 与变化字段；canonical `ohlcv`（`20-32`）只有 code/frequency/ts/OHLCV。两表无 row-level source、received_at 或 payload hash，不能单独重建 C1 的来源与接收时间。
- 更好的本地证据是 `ohlcv_observation_batch` / `ohlcv_observation_bar`（`data_store/data_coverage_repo.py:122-160`）：batch 存 `source`、adjustment contract/status、requested/observed range、`received_at`、row_count、`payload_sha256`、`fetch_status`、`persist_status`、`recorded_at`、provider contract version/completeness/published time；bar 存 batch_id、ts 与 OHLCV。`record_observation_and_merge()` 计算 payload hash，记录 source/contract 和 batch（`231-339`）。实时 fetcher `ohlcv_fetch.py:680-715` 生成 `received_at` 为本地 UTC fetch 时间并记录 source/adjustment metadata；data_coverage writer 将其规范化，并另存数据库写入时间 `recorded_at`（`data_coverage_repo.py:213-228, 231-279`）。这能在可信 app-writer 边界下证明“本地 app 在该时间记录了这些字节”，不证明 provider 对 payload 做了签名，也不等同 provider publication time。
- observation schema 不单独保存 `received_at_origin`；`_received_at_text(None)` 会填当前 UTC（`data_coverage_repo.py:213-228`），所以只能在 trusted writer path 保证时间由 fetcher 生成时解释为 app receipt。用户直接提交一条同字段 JSON，不能取得相同信任等级。
- `data_coverage_repo.load_observation_batch/load_observation_for_event` 会走 `_ensure_tables()`（`494-532`）；C5 read adapter 应在已存在 DB 上直接 read-only query batch/bar，不调用它们。`load_observation_for_event` 自己还明确提示单条 bar 不证明范围完整，须另查 provider completeness watermark 并过 W0 rights gate（`514-521`）。对单代码估值无需宣称全历史区间完整，但仍须验证批次行数/hash/source/复权合同与时点。
- `data_store/source_rights_gate.py:168-223, 225-462` 是用途级权利门：evidence metadata 要列 `evidence_type/ref/hash`、terms version/hash、verified_by/at、effective dates，以及 source/product/contract/dataset/purpose/licensee/frequency/environment；允许的 evidence type 包含 signed contract、provider written confirmation、exchange license、licensed data package。registered purpose 必须精确匹配 source × dataset × frequency × purpose × licensee/environment/product/contract version；未登记/待证据 fail closed。代码校验字段、格式、scope 和有效时间，但只校验 sha256 文本格式及登记值匹配，不从 `evidence_ref` 获取/核验原文签章。因此它是可审计的使用权准入决策，不是供应商数据真实性证明或法律文件独立鉴定。`ohlcv_fetch.py:821-845` 展示 cache read 仍应按 exact source、dataset、purpose 检查。

### 最小 price reader

1. 对 capture 请求的 codes，用同一只读 SQLite transaction 查询 observation batches 与 bars；按明确 `as_of` 筛 `received_at <= as_of`、bar event time `<= as_of`，只选 `fetch_status=success`、非错误批次、通过指定复权/source 状态的行；按交易代码解决重复/冲突，缺一代码即保留 missing outcome，不以另一表静默兜底。
2. 记录映射包括 `code`、value、`price_at`（bar event time）、`received_at`（batch app receipt）、`source_id`（source + batch identity）、basis、payload hash/ref、frequency 与 adjustment contract identity。C1 `build_price_snapshot()` 校验 `price_at/received_at` 为带时区时间、二者不晚于 as_of、price 不 stale，并目前只接受 quote/cost basis（`analysis/portfolio/contracts.py:326-373`）。
3. OHLCV `ts` 的标准化将已有 timezone 的输入转为 UTC 后去掉 tz；无 timezone 输入则原样保留（`data_store/data_coverage_repo.py:46-54`）。当前存储值无法仅靠字段判断其原先时区。需以 source contract/version 明确 bar timestamp timezone/meaning；否则不得自行把 naive `ts` 补为 UTC 或 Asia/Shanghai。
4. OHLCV bar 是日线收盘/历史行情，不是 watchlist 实时报价。若作为组合估值，C1 basis 应明文增加如 `daily_close`，并固定交易日/时区、复权口径、最大年龄、停牌/节假日处理和 as_of 规则。若不修改 C1 contract，则必须使用具备持久化 quote_at + 本地 received_at 的真实 quote store；working 源码中未发现这种本地持久 store。
5. `WatchlistService.quotes()` 走 Eastmoney/Tencent 外部 HTTP（`webui/services/watchlist_service.py:442-555`），不符合本次 no-network；`PaperTradingService.positions()` 调它；`opportunity_prices.post_selection_returns()` 用 `market_daily/ohlcv` 做事后持有收益并调用可建库连接（`data_store/opportunity_prices.py:117-165`），都不作为 C5 price adapter。

## 五、信任边界：服务端本地捕获与用户提交材料

“没有供应商数字签名”不等于本地材料必然不能用于任何研究；关键是明确要证明的命题和信任边界。working 源码可支持的判断：

| 证据类型 | 可支持的命题 | 不能单独支持的命题 |
|---|---|---|
| tenant user context + 路径约束 | 当前认证用户只能选择其 server-derived tenant root（`webui/robyn_app.py:1375-1381`; `user_context.py:17-23`） | 本地文件未被拥有该目录权限的用户/管理员改写 |
| W4 manifest/record/universe SHA-256 | bytes 与同一文件内声明 hash 一致、行数/代码集合内部一致；有助检测损坏和 run 混淆（`decision_snapshot_repo.py:77-171`; `portfolio_w4_candidate_reader.py:285-387`） | hash 的声明者真实、供应商来源真实、上游 universe 未截断；self-hash 不认证自身 |
| app 内部 OHLCV fetch + batch hash + received_at + source policy | 在受控 app writer 前提下可证明本地记录的 payload、接收事件和 source adapter；W0 registry 可按登记的书面证据元数据/范围作使用权准入判断（`ohlcv_fetch.py:680-715`; `data_coverage_repo.py:231-339`; `source_rights_gate.py:168-223, 225-462`） | provider 对 payload 的签名、provider 全量覆盖或数据内容必然正确；rights gate 不独立校验 evidence_ref 指向的文书字节 |
| 已认证 tenant 内的 paper-account DB row | 该账户本地模拟器保存的 cash/position state；不需供应商签名 | 任意历史 as_of 的 account state、未持久化的 lock/available 数量 |
| HTTP 用户/客户端提交的 candidate JSON 与自报 hash/ref/time | 服务端可记录“该用户在接收时提交了这些 bytes”，可用 C1 结构校验 | 未经独立核验的 assessment 真实、用户声明的 received_at/source_total 全真或市场全集完整 |

W4 与 OHLCV 本地 writer 的哈希是可验证的**内部完整性**证据。若主管接受“本地受控服务捕获”作为研究级 source attestation，可采用本地 app capture receipt，而不必假称 vendor signed。该信任声明必须写明：producer identity/version、tenant、server capture time、source adapter/version、原始 payload hash/ref、分母/截断事实、assessment identity/time 与读取路径；writer 路径须受应用权限约束。若需要抵抗 tenant 文件所有者/管理员篡改，应使用不存放于 tenant 可写目录的签名/MAC 密钥或独立审计存储；仅增加另一份同目录 self-hash 没有增强认证。

用户上传材料即使带自己的 SHA-256，也仍是用户断言。服务端为上传时记录 envelope hash 与 authenticated uid，只能证明“谁在何时提交了什么”，不能将它升级为供应商来源证据或完整 roster。两类材料必须保留不同 `attestation_kind` / trust status，禁止通过同一 `received_at` 字段混同。

## 六、建议逐包落地与关闭条件

### Package 0 — tenant 只读 plumbing 与 run selection

**范围：** 为 build worker 增加只读 reader context；引入不建目录的 tenant-root resolver；固定 `source_id=w4:<run_id>` grammar、`source_kind=screen`；预先存在 DB 才用 SQLite read-only URI，account/price 共用只读 transaction。读不到 root/DB/table 就阻断。`get_portfolio` 和 review 路径无需 reader。

**可验证关闭条件：** 空用户 root/不存在 DB 请求后没有新文件或目录；跨 uid root 不能读；source_id 不能注入路径或选 latest；sqlite 文件不存在时不创建；只读连接无法写；candidate/account/price callbacks 的 uid/as_of 绑定来自 worker trusted context；C5 receipt 记录读取 path/source ids。

**外部门槛：** tenant root 创建由何处负责、C5 是否只允许已有账户；本地用户是否能直接改 tenant DB/ledger；需不需要抵抗同机 owner/admin。

### Package 1 — candidate pool 与逐股 assessment provenance

**范围：** W4 reader 从一个 immutable run 内生成 full stored-roster denominator；保留每个 ineligible/unknown/missing assessment 成员；由 trusted analysis writer 写逐股 assessment refs/hash/status/score/assessment receipt/first-available time 与 source refs。记录 universe scope=`candidate_pool`，不要改标 full。

**可验证关闭条件：** manifest roster count = JSONL row count = unique code count；行 hash、universe hash、run identity 全部匹配；所有 row 有 disposition；`complete=true` 仅在源 enumeration complete、无截断且所有 requested members/accounted rows 对齐时；任何漏行/hash mismatch/无评估成员都保持 blocked；snapshot 的 `source_total` 与 manifest count 一致；`received_at` 能追溯到可信 server write event 而非客户端字段。

**外部门槛：** 主管批准此 C5 输入是 bounded candidate pool 还是全市场；如做全市场声明，须有独立 universe definition、供应商/交易所覆盖和完整水位证据。明确研究分 `decision_score` 是否可作 C1 score，以及 `assessment_ref` 的真实被引用对象。源数据使用权须符合 W0 对具体 source/dataset/purpose 的书面门槛。

### Package 2 — paper account reader

**范围：** 只读读取 `paper_account id=1` 与非零 `paper_position`，不调用 ensure/quotes/default account；对 no-account、旧 schema、坏行返回显式状态；不做 market value fallback。

**可验证关闭条件：** DB read-only；cash/qty/cost 与 raw row 可回溯；缺账户不会插入；位置异常/重复会留计数并阻断；所有持仓必须能从 C1 price snapshot 得到有效 quote basis 才能 ready；transaction capture 时点写入 snapshot。

**外部门槛：** 批准 `source_kind=paper`、`account_id=paper:1`、模拟账户估值时间只代表当前 server capture；批准 `available_qty=qty, locked_qty=0` 的模拟盘假设，或先修改 account schema 明确存这两项。旧 `as_of` 需拒绝或新增历史账户 snapshot ledger。

### Package 3 — 本地价格 reader 与 basis 合同

**范围：** 只读查询 observation batch/bar；关联 source, batch, payload hash, adjustment contract, received/recorded/published times；不读 canonical/market_daily 作为可信兜底；无合法来源/时点/新鲜价的 code 留 missing。

**可验证关闭条件：** 每条价格可重算 payload hash 或指向已验证 immutable batch；source-specific rights gate 按准确用途通过；event time 明确 timezone 且 `price_at <= received_at <= as_of`；freshness、重复/冲突、停牌/缺价都由 C1 audit 明示；无外网调用、无 schema migration、无 DB 建立。

**外部门槛：** 逐 source 批准 `source × ohlcv:1d × cache_read/portfolio valuation purpose × product/environment × contract version`；批准 daily close 是否能作为 C1 market valuation，并决定扩展 basis、时区和最大年龄规则。无该批准时继续 blocked，不将 OHLCV close 写成 quote。

### Package 4 — C5 factory 接线与 staged closure

**范围：** 经主管批准 Package 0-3 后，build worker 按当前 authenticated uid/run/as_of 构造 reader closures，注入 C1；capture 持久快照时保存每个 stage 的完整 raw/normalized evidence、分母、reader diagnostics 与 trust status。不要改 C4 的证据含义来弥补 C1 缺口。

**可验证关闭条件：** 一次 capture 仅读一个显式 W4 run、一份 tenant DB snapshot；candidate 的 `source_id` 和三个 callback 的 `as_of/user_id` 上下文绑定一致；任何缺源/拒权/过期/错账户/hash mismatch/来源不完整都无法生成 C1 ready；ready snapshot 可按已有 source evidence 完整重放并复算 hash。

**外部门槛：** W0 source-rights evidence、candidate-pool/score semantics、paper account quantity/time semantics、daily-close valuation contract 均已由指定主管书面批准。关闭前，C5 的正确结果仍是 data_incomplete/blocked。

## 七、决策项汇总

1. 接受的候选范围：限定 `candidate_pool`，还是将来要求全市场证明？建议先按 bounded pool 严格标记。
2. W4 `decision_score` 的用途：研究排序输入是否足够，还是需验证/校准后才进组合选择？谁/什么产出 `assessment_ref`？
3. 本地 trusted writer receipt 的证明力：允许作为内部研究级来源认证，还是须在 tenant 目录外做签名/审计？用户提交内容必须继续标为 caller-supplied。
4. Paper account 的可用数量与时间：是否有 `locked_qty=0` 假设；请求 `as_of` 是否收敛为 server 当前 capture；否则历史账户状态从何取得？
5. 行情估值口径：明确批准哪些 OHLCV sources/purposes 与本地缓存用途；daily close 是估值价还是必须持久化 quote feed？若 daily close，可接受的时区和 staleness policy 是什么？

这些决策可分别授权逐包实现。当前不需要把 reader 改成“能返回 ready”；先建立真实、分层且可审计的数据合同。
