# P3 JSONL 留档实施规格审查（Worker 3）

日期：2026-10-27  
范围：按正式 P3 任务卡，只读审身份/重试/版本语义及未来 P3b 存储可行性；当前检查点仅 P3a。本报告不代表 P3a 实施或验收。

## 结论

方案要求的日线预测命名空间 `daily-forecast-v1`、请求幂等、不可变原预测、pending 状态事件及成熟标签/修订链，在最初核对时没有完整的现成仓储。本次收到候选文件状态后只读核对发现两个候选模块已存在，但 service 与 P3a 任务卡有多项合同差距，repo 与 P3b 的身份冲突及提交原子性合同有差距，不能据文件存在宣称检查点通过。最接近的通用存储构件仍是 [decision_snapshot_repo.py](../../data_store/decision_snapshot_repo.py)：已实现规范 JSON、SHA-256、跨进程文件锁、JSONL fsync 追加、精确重放去重和冲突拒绝。但该模块是 `w4-decision-ledger-v1` 的领域仓储，不能直接把日线预测塞进 W4 决策账本或复用其业务身份字段。

正式任务卡将 P3a 纯服务和 P3b 仓储拆成连续门禁；在 P3a 实施/固定测试/主管验收前，不应创建 repo。P3b 可行：保持 `decision_snapshot_repo.py` 不变，在新 repo 独立 `daily-forecast-v1` 命名空间，按任务卡允许范围复用其 `canonical_json`、`sha256_json`、`_file_lock`（私有符号仅作不修改原文件的实现依赖）。不要复制出第二套通用 JSONL 锁/哈希层，也不要改 W4 净效用评分或账本语义。

## 方案合同核对

可行性方案 §8.3（[研究方案](../research/LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md) 第 214–220 行）已要求：使用独立 `daily-forecast-v1` 命名空间；原预测创建后不可变；pending 及成熟/修订状态另行留事件；请求按 `request_id + 输入/模型/目标合同哈希` 精确幂等；改变输入或模型版本则产生新 `forecast_id`。§8.2（第 200–212 行）要求每期至少保存 `target_horizon/target_at/point_return/point_price/interval/label_state`。P3 行（第 261 行）还要求 B0/B1 可复现、三期限不可变且目标与原预测可查。

正式任务卡 §5/§6 已消除了此前的 ID 歧义：`forecast_id` 由 `request_id + 输入/模型/目标合同的 canonical hash` 确定；哈希变化产生新 ID，因此同一 `request_id` 可以关联多个合同版本，不应规定“同 request_id 只准一个 hash”，也不需要单独 request-id 唯一索引。generated_at 不参与 forecast 身份；相同身份重试应返回首次生成的快照与时间。身份元数据与快照内容 hash 分开。

该规则逻辑一致，但 P3a 实施前须把 canonical identity projection 写成唯一、版本化字段集合，避免实现自行选择字段：至少纳入 `request_id`、完整 P1 `input_contract.input_hash`（P1 hash 已覆盖规范 code/frequency/source/adjustment 和有序行情 OHLCVA）、证券/交易所/anchor_date、`origin_mode`、model_ref 的模型/公式版本及实现 hash（若明确未提供则保留该状态，版本升级必须更名）、`target_definition_version` 与三期限目标结果/日历引用身份。`generated_at`、实际创建时间及易变展示信息排除在 identity hash 外。若 target 日期未确认，其确认状态/原因和所用 calendar ref 版本也应进入目标合同身份。

重试判定还需区分两类哈希：forecast_id 的 identity hash 仅判定输入/模型/目标身份；首次快照另存 snapshot/content hash。相同 ID 重试时可仅对 `generated_at` 做规范化忽略后比较内容并返回存档原值；预测点、区间、状态、输入引用或其他字段有差异必须冲突，不能以“身份相同”吞掉变化。首期B0/B1纯函数同输入/model_ref 应确定性输出；model_ref 缺少实现 hash 时，只能以冻结公式/模型版本名作临时身份并明示后续代码变更必须 bump version。

P3a 还要令输出 `forecast_id` 满足任务卡说的 64hex 或安全前缀并稳定跨进程；三个期限（含 unavailable point null）都属于同一快照，身份应含 `target_horizon`、`target_date`/null、target-resolution 与目标定义版本。仓储未来可按 ID 读取；卡片没有要求 request-id 查询API，除非后续调用场景需要回找同请求版本，否则不应为此加额外索引。

## 现有设施与可复用边界

### JSONL 快照仓储

在 [decision_snapshot_repo.py](../../data_store/decision_snapshot_repo.py)：

- 第 18–28 行定义 W4 命名空间、规范 JSON 与 `sha256_json`。序列化排序键、紧凑分隔符、拒绝 NaN，可按 P3 卡保持原文件不变地复用；不能抽改这份共享/领域文件。
- 第 31–58 行 `_file_lock(path)` 使用模块内 `RLock` 加 `.lock` 文件；Windows 用 `msvcrt.locking`，Unix 用 `fcntl.flock`，追加后再读取与写入处于同一文件锁内。
- 第 63–75 行把每个 `run_id` 放在 schema-version 子目录，校验 ID 并按单行 JSONL 编码。
- 第 77–171 行 `create_run` 冻结 manifest 和 roster、计算哈希，并用 `mkdir()` 原子占用 run 目录；相同内容重放返回 `duplicate_identical`，相同 ID 不同内容拒绝；创建的 manifest/roster/outcomes 使用 `xb`、flush、`fsync`。初始 `events.jsonl` 写入处（第 154–160 行）没有显式 flush/fsync。
- 第 173–195 行 `_append` 在锁内按领域键扫描：身份键相同且 hash 相同则幂等返回；身份相同内容不同则拒绝覆盖；否则追加、flush、fsync。第 197–220 行 outcome 键目前固定为 `decision_id/code/horizon_days/target_at/evaluation_role`，这是 W4 outcome 语义，不能直接拿来覆盖日线 forecast/label。
- 第 222–235 行 `append_event` 是锁保护的追加写，但不做重放去重；相同事件重复调用会追加多行。第 237–244 行读取仅允许固定四种 W4 流。

仓储没有抽成可注入 namespace 的通用工具（`rg -l 'jsonl|JSONL' data_store webui/services` 仅找到该 JSONL 仓储）。按 P3 卡，重用边界限定为既有 canonical/hash/lock 函数，原文件完全不改；`_append` 的 outcome 键与 `append_event` 的去重语义不满足新合同，P3b 仓储自己定义 `event_id`/label 版本的领域校验，但不复制成新的共享基础层。保持 W4 当前业务表、净效用评分路径与分数输出不变。

### 盘中预测快照及输入引用

- [intraday_forecast_journal.py](../../webui/services/intraday_forecast_journal.py) 第 57–156 行校验并规范盘中预测，再写 `intraday_forecast_snapshot`。第 141–149 行使用 `INSERT OR IGNORE`，唯一键在 [schema.py](../../data_store/schema.py) 第 730–747 行定义为 `(trade_date, code, anchor_bar_at, model_version)`。重复请求只返回已有 `id/created_at` 和 `duplicate`，不比较已有 payload 与新 payload 是否一致；因此不能满足方案要求的“同身份、不同输入/目标合同哈希必须拒绝或换新 forecast_id”。
- 盘中 journal 把预测 JSON 和 provenance hashes 放在 SQLite 行；读取冻结预测的查询见第 159–173 行。它可复用数据字段与查询模式，但 schema 的频率、锚点、期限均是分钟级。
- 同一 journal 第 525–527 行会把 `evaluation_json/evaluated_at` 更新回快照行。这对盘中复盘现状有效，但不满足“原预测与原始评分不随刷新变化”的日线追加留档要求；成熟标签和修订应新增 append-only 记录。
- [prediction_input_ref.py](../../data_store/prediction_input_ref.py) 第 98–142 行创建盘中 immutable input-ref 和 status-event SQLite 表；第 236–350 行按 `run_id` 比较所有冻结输入字段，完全一致重放返回 duplicate、不同内容拒绝。第 353–381 行用唯一键 `(run_id,horizon,state,event_at)` 插入状态事件；它是 SQLite 的盘中专属设施，不是 JSONL 库，也不含日线 forecast 的多版本标签修订接口。
- [connection.py](../../data_store/connection.py) 第 82–107 行使用 thread-local SQLite 连接、WAL、`busy_timeout=5000` 和惰性 schema migration。沿用盘中 SQLite 要新增 schema/迁移与新身份约束，与研究方案指定的 JSONL 快照设施不符；本次审查不建议把 P3 改为再加一套日线 SQLite 预测表。

## P3b 接口与文件可行性（仅规格审查，不实施）

```python
class DailyForecastRepository:
    def create_forecast(self, snapshot: dict) -> dict:
        """snapshot 已含由 request_id + canonical 合同 hash 算出的 ID；
        相同 ID/内容(忽略重试 generated_at)返回首次快照；其他差异冲突。"""

    def get_forecast(self, forecast_id: str) -> dict | None:
        """返回冻结 manifest、期限原预测及按序状态/标签事件。"""

    def append_status(self, forecast_id: str, event: dict) -> dict:
        """按稳定 event_id 追加；相同 ID 同内容幂等，不同内容冲突。"""

    def append_label(self, forecast_id: str, label: dict) -> dict:
        """标签版本/替代链只追加；成熟证据结构按任务卡验证。"""

    def list_events(self, forecast_id: str) -> list[dict]: ...
    def list_labels(self, forecast_id: str, horizon: int | None = None) -> list[dict]: ...
```

推荐最小流为 `daily-forecast-v1/{forecast_id}/snapshot.json`（初始完整快照原子落盘）加 `events.jsonl`、`labels.jsonl`；一个快照中包含三期限，以避免 manifest 与 horizons 分开写产生半个可见预测。snapshot 保存 `request_id`、`forecast_id`、identity hash、snapshot/content hash、input/model/target 引用、首次 `generated_at` 和三个期限。相同 request_id 的不同身份天然生成不同 forecast_id；不建全局 request_id 唯一表/索引。

创建用确定性 forecast_id 串行占位/锁后，在临时文件完整写、flush/fsync、同卷原子 replace，并以 commit 标记或等效可见性规则确保未完成写入读不到。相同 forecast_id 并发时只有一个快照获胜，等待方比较除 generated_at 外的完整内容：相同则返回 winner，预测/区间等其他字段不同则冲突。追加流使用 `event_id` 稳定身份并在同一 forecast 锁下检查再追加；相同 ID 内容不同必须拒绝。所有目录/文件名由安全 ID 校验并验证 root containment。记录安全目录不等于保证并发幂等，锁必须覆盖 check-and-write 整段。

## 候选实现的静态核对（只读）

本节先前核对过候选文件；本轮按身份单点审查要求只读核验 P3a service 最新冻结版，P3b 文件仍冻结。当前源码 SHA256：`analysis/daily_forecast_service.py` 为 `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`；`data_store/daily_forecast_repo.py` 为 `62384D09358084D07F4A10FF8992F40E2345E7C0A545102737F2FD3430AEA871`。

### P3a service 与任务卡的差距

新版已处理前一轮指出的大部分差距：接口第 566–574 行要求调用方传 `model_ref/generated_at/request_id`，只接受 `calendar_ref`，service 内无读钟/持久化调用；输入门第 188–340 行区分 prospective/reconstruction、要求 code/exchange/source/adjustment/anchor，并重算 P1 输入 hash；模型名/目标版本第 19–34、344–369 行已对齐任务卡；B1第 434–464 行按 11 根最小数据、返回 drift 与 sigma_band；日历第 372–431 行校验来源、版本、aware as_of、交易所、覆盖、完整性和升序 open_dates；区间第 663–700 行包含未校准声明；generated_at 早于锚点会拒绝（第 599–604 行）；非法输入/计算返回 unavailable 三期限（第 467–560、575–632 行）。这些是静态实现核对，不替代固定测试或主管验收。

仍有以下待审接口问题：

- **forecast_id 规范与有效路径总体一致。** 成功路径第 650–661 行的 identity 纳入 request_id、code/exchange、origin_mode、anchor、input_ref、model_ref 和 target_contract；generated_at 不入 identity。第 740 行使用 `dfv1-` 加完整 64 位哈希；相同 request_id 改变输入/模型/目标身份会得到新 ID，不限制 request_id 只能有一个版本。B0/B1均为确定性计算，模型 descriptor 显式记录实现 hash 或 `unavailable`。这满足卡的主要身份方向。
- **unavailable 身份漏洞已在本冻结版修正。** `_unavailable` 第 523–573 行规范保留 `origin_mode` 和安全的 P1 `input_ref`（包括 data_status/reason_codes/purpose/analysis_scope）；第 574–592 行 identity 同时纳入这些字段、model_ref、版本化目标合同、`_calendar_identity_ref` 投影及服务错误原因。日历投影包含交易所、来源、版本、覆盖区间、as_of、open_dates 和 complete（第 184–207 行）。因此影响该 unavailable 响应内容的准入与日历上下文不再共享同一个身份。
- **generated_at 未进入两条身份投影。** unavailable identity 是第 581–593 行字段集，成功 identity 是第 724–735 行字段集，二者都不包含 generated_at；首次时间只写在快照（第 602、819 行），content_hash 各自覆盖快照（第 630、830 行）。仅改变生成时间而输入、模型、目标/日历投影不变时 forecast_id 稳定，content_hash 会随记录时间变化；若 generated_at 改变了日历证据是否满足 `as_of <= generated_at`，目标 resolution/投影本身随之变化，属于目标合同变化而非直接把时间戳纳入 identity。
- **成功路径合同仍按原有效输入投影保持稳定。** 第 724–735 行仍以 request_id、证券/交易所、origin_mode、anchor、input_ref、model_ref 与 target_contract 生成 identity；P1 四个准入上下文现已包含在 input_ref（第 354–357 行），生成时间仍不参与。该结论只针对身份单点静态核对，未扩大到模型计算、仓储或标签范围。
- **当前快照不能直接接入 repo。** service 的成功及 unavailable snapshot 使用 `schema_version`（service 第 594–612、811–828 行），没有 repo 第 80–81 行强制的 `namespace`；P3a卡冻结的字段是 `schema_version=daily-forecast-v1`，P3b 应以该合同适配 repo，而不是暗改已验收 P3a。service 输出 `identity_hash`，repo 要 `idempotency_hash`（repo 第 84–86 行）；service `forecast_id` 是 `dfv1-`+64 hex（service 第 597、814 行），repo 正则只接受 `dfv1-`+32 hex（repo 第 21、67–71 行）。此外 service 期限字段是 `horizon_sessions/target_date`（service 第 613–628、763–775 行），repo 第 87–90 行验证 `target_horizon`；应在repo边界映射/校验成卡上 target_horizon/target_at。任务卡仓储 API 为 `create_forecast/get_forecast/append_status/append_label/list_events/labels`，repo 当前方法名是 `create_snapshot/get_snapshot/append_status_event/append_label_event/read_*`。不能直接把 P3a snapshot 传给当前仓储。
- **幂等只比身份字段，不验证内容冲突。** repo 第 94–99 行若已有 ID 且 `idempotency_hash` 一样就报 `duplicate_identical`，没有比较 snapshot 的其余字段，也不返回首次快照/首次 generated_at；同身份但 point/interval/准入上下文变化会被错误吞掉。service `content_hash`（第 630、830 行）含 generated_at，故 repo 应单独保留 identity hash 与首次 snapshot content hash：重试时仅允许 generated_at 不同，规范化后其余快照须相等，否则按 R02 冲突拒绝；还须验证 forecast_id 与完整 identity hash 的对应关系。

### P3b 冻结实现复核（service/repo 接合、幂等、原子性、标签修订）

本轮复核的 service SHA 为 `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`，repo SHA 为 `59195F88E8525534843126394A960E630B1A56167DE6678814BF1812AF0E57F9`。P3a service 未变；以下为 repo 新版代码只读核对，不替代组长 R01–R09 单 runner 结果。

- **接口接合已对齐。** repo `_validate_snapshot` 第 221–256 行接受 service 的 `schema_version=daily-forecast-v1`、`identity_hash`、`dfv1-`+64hex、`horizon_sessions` 及 `content_hash`；不再要求 service 未输出的 `namespace/idempotency_hash`，并检查 forecast_id 与 identity_hash 相等、快照 content hash 一致。service 的 `target_date` 字段由 label 路径直接使用。repo 提供任务卡的 `create_forecast/get_forecast/append_status/append_label/list_events/list_labels`（第 285、438、455、641、735、740 行），旧候选方法名仍作为兼容别名（第 769–786 行）。
- **幂等、时间重试与冲突拒绝已覆盖。** `_comparison_payload` 第 258–264 行只剔除 `generated_at/content_hash`；创建时完整验证输入 snapshot，并在已有目录时比较 identity 和其余快照字段（第 285–298 行）。相同身份且除 generated_at 外相同会返回首次存档快照，因此保留首次时间；同 ID 的 point/interval/准入上下文等其他字段不同会拒绝。forecast_id 必须等于完整 identity hash 的 `dfv1-` 前缀（第 229–234 行）。status 和 label event_id 也会对相同内容去重、对不同内容拒绝。
- **初始快照原子可见性与恢复检查已明显补强。** `create_forecast` 在 namespace 全局文件锁下完成 exists-check、临时 staging 写、每个文件 flush/fsync、COMMIT 标记生成、staging fsync、`os.replace` 到最终目录及 namespace fsync（第 285–336 行）。`_load_committed` 要求 marker 并验证 commit hash、快照 content hash、ID/identity 关联及 events/labels 行 hash 和修订链（第 404–436 行）；staging 残留不会成为最终 forecast 路径。status/label 写入和读取使用同一 namespace 锁，避免先前的多锁交错。
- **成熟标签与修订约束已覆盖主要任务合同。** `_validate_mature_label` 第 528–639 行要求已确认且完全匹配的 target date、source/version/aware observed_at/explicit complete、收盘水位日期不早于目标、证券代码/复权口径一致、正有限 close，并计算/校验 `actual_close/anchor-1`。未确认目标会被拒绝成熟。`append_label`/`_current_label_by_horizon` 第 641–733、497–522 行在同一全局锁内要求修订 supersede 当前有效同 horizon label、版本逐次递增；事件流校验链并提供全部标签及 latest view（第 735–767 行）。

剩余最小具体差距：

1. **pending 状态缺少原因码。** 初始 horizon pending 事件（第 303–320 行）和 `latest_labels` 尚无历史标签时的默认 pending 记录（第 756–766 行）没有 reason；`append_label` 只强制 unavailable/missing/ambiguous 带 reason_codes（第 657–660 行），允许新 pending label 没有原因。任务卡 §6 要求成熟前保持 pending/unavailable 并有原因，建议统一要求/填入稳定的 `awaiting_target_maturity` 或具体不成熟原因。
2. **label 证券交易所证据可缺省。** 成熟校验强制 source code 对上 forecast（第 587–598 行），但 source/event 都不提供 exchange 时仍接受，并以预测快照 exchange 补值（第 599–600、631–635 行）。若代码不能在数据源域内唯一标识证券，这不满足严格的“匹配证券”证据；P3b 应要求 exchange 明示，或由任务卡明确批准 code + forecast exchange 作为可接受匹配依据。
3. **落盘可见性是原子目录替换，目录持久性需以 R05 环境验收确认。** `_fsync_directory` 在 Windows 直接 no-op，非 Windows 对目录 fsync 错误也吞掉（第 121–134 行）；文件/marker 已 fsync 且 commit 可验证，故不影响静态内容校验，但断电后目录项持久性无法由代码证明，应以指定本机测试环境的固定验收/文档限定保证边界。

其余上一预置版差距（API字段、创建锁、半成品读取、哈希验证、版本链和 mature provenance）在当前冻结 hash 上已得到对应实现；结论以 R01–R09 固定验收通过为准。本轮不改源码，不跑测试；P3b验收前不进入 P4+。

## 核对边界

本次按 P3a 已验收后的原卡 P3b，静态只读核对 service SHA `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F` 与 repo SHA `62384D09358084D07F4A10FF8992F40E2345E7C0A545102737F2FD3430AEA871` 的接口接合、幂等/冲突、原子性与标签修订；未改源码/仓储/测试，未运行测试、迁移或真实数据/模型服务。此为 review 报告，不代表 P3b 实现或验收通过；P4+ 未启动。
