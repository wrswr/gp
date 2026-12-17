# 前瞻账本同池冻结、重试与成熟回填验收

日期：2026-12-15  
范围：工作区代码修改与隔离验证；没有迁移生产库、启动采集/调度、重建或部署。

## 结论

工作区已补上前瞻账本的显式兼容迁移、同一冻结 EOD 批次写入、SQLite 忙锁重试和盘后成熟回填门禁。批次身份或 QFQ 证据不完整时保持阻断，不产生部分排名；忙锁只允许在同一交易日复用保存的冻结批次重试，跨日必须重新走当日采集。页面手动入口与 EOD 共用写入及成熟门禁。

生产环境尚不能据此宣称 M1 已形成可用的新同池账本：12 月 14 日两个原始 EOD manifest 都因身份状态未知而 `blocked_data`；其冻结时点的 51 股 QFQ 仅 0/51。22:40 后虽有 51/51 当日 QFQ，但这不能补写或改变更早冻结的 manifest，也没有解决身份合同缺口。

## 实施内容

### 1. 禁止页面或正常写入路径自动改旧表

`analysis/forward_ledger.py::ensure_ledger_schema()` 对已有账本只校验必要列；缺少 lineage/cohort 列会返回 `ledger_lineage_schema_unavailable`，不会隐式 `ALTER TABLE`。新账本仍可在显式写路径中创建。

新增 `scripts/migrate_forward_ledger_lineage.py`，提供只读 `--check` 和显式 `--apply`。升级只增加 15 个可空溯源列：输入/结果来源字段 12 个，以及 `observation_cutoff_at`、`pool_snapshot_id`、`pool_member_count`。不回填旧行；以事务完成，失败回滚；升级前后校验原行数与行摘要。页面和 EOD 不会调用该迁移。

### 2. EOD 与手动入口共用完整池写入门

`scripts/eod_collector_scheduler.py::record_forward_ledger_from_eod_result()` 是共同写入门。它核验 EOD 状态、目标日一致性、manifest 和 roster 摘要、官方日历、上海时间 15:05、身份记录逐股覆盖及接收时间不晚于冻结 cutoff、非 ST/主板范围，以及 QFQ 完整覆盖和同一冻结 cutoff。任何一项缺失均阻断，不将 RAW 误作 QFQ，也不从当前名单反推历史池。

通过后按整个非 ST 冻结池生成 B0/M1，所有成员共用同一 observation cutoff 和成员摘要。数据库写入采用单个 `BEGIN IMMEDIATE` 事务：整池成功才提交；无 `INSERT OR IGNORE` 拼接部分批次；相同完整批次重试为幂等 no-op；已有部分/冲突 cohort 保持阻断。失败不修改其他风险提示或风险记录。

EOD `run_once()` 在快照完成后调用同一 writer；`POST /api/forward-ledger/run` 只从已保存的 EOD 状态重用同一 manifest、名单、QFQ 覆盖和 cutoff，不重新采集，不自行改口径。

### 3. SQLite 忙锁重试和跨日保护

只把 SQLite `OperationalError` 中明确的 locked/busy 判为可重试；Schema 不兼容、已有 cohort 冲突、权限/合同问题和其他 SQLite 错误不进入忙锁重试。失败事务回滚，记录 0 行写入。

EOD 在 cohort 写入后重新计算并持久化综合 retry assessment。明确的忙锁重试分支复用上一轮持久化 EOD manifest、request params、roster、QFQ 覆盖和 cutoff，只重试账本写入，不重跑采集。重试选择同时校验 `attempt_day`、`last_attempt_trade_date`、冻结详情交易日及 manifest anchor 均等于当前交易日，并要求错误码为 `forward_cohort_sqlite_busy`。因此昨天耗尽的忙锁记录或今天认领后残留的昨天详情，不会跳过今天采集。

### 4. 前瞻结果成熟回填

新增共同门禁 `run_forward_ledger_maturity()`。仅当当前上海日期是官方已完成交易日且本地时间不早于 15:05，才调用 `backfill_matured_outcomes()`；盘中、周末/非交易日、日历未知时零回填。成熟截止使用实际调用时点，底层回填仍核验冻结输入引用、观测接收时点及已成熟的未来行情，不写未来标签。

EOD 盘后流程自动调用该门禁；手动 POST 也调用同一门禁，不再无条件直调底层回填。输出字段将 `forward_prediction_outcomes` 与 `daily_forecast_kg` 的 label maturity 分开记录。底层回填依靠 pending 条件实现重复调用幂等。

## 隔离验证

测试使用 `.venv-intraday`，命令：

```powershell
.\.venv-intraday\Scripts\python.exe -m pytest -q -p no:cacheprovider `
  tests/test_forward_ledger.py `
  tests/test_forward_ledger_lineage_migration.py `
  tests/test_eod_scheduler_persistence.py `
  tests/test_robyn_app.py::test_forward_ledger_manual_endpoint_uses_shared_frozen_writer_and_maturity_gate
```

结果：**50 passed**。覆盖旧账本不被运行时改表、显式迁移只增可空列/幂等/故障回滚、完整池原子写、重复运行幂等、目标日行情缺失时不写部分 cohort、SQLite `database is locked` 时整批回滚且标为可重试、同冻结批次仅重试写入、昨日忙锁/跨日认领崩溃后转为当日正常采集、盘中和非交易日不成熟标签、EOD 自动成熟入口与 KG 标签分离、手动 HTTP 路由共用两道门禁。

另外对 5 个 Python 文件进行内存编译检查，通过；目标文件 `git diff --check` 通过。测试没有启动真实 worker、采集器或外部 AI，也没有写入主库。

## 主库只读预检与真实覆盖

运行 `scripts/migrate_forward_ledger_lineage.py --check`，结果：

- `runtime/data/lumo_data.sqlite` 中账本现有 **68 行**，`user_version=0`。
- 发现 **15 个**待显式增加的可空列，`incompatible_columns=[]`。
- `status=ready_to_migrate`；仅预检，没有执行 `--apply`，68 条旧记录没有改动。

读取 `runtime/research/eod_roster/expected.json` 中 51 股主板名单，并以 SQLite 只读模式做目标日 QFQ 预检（`external_requests=0`）：

| 目标日 cutoff（上海时间） | 同目标日且同 QFQ 锚点覆盖 | 结果 |
| --- | ---: | --- |
| 2026-12-14 16:40:48 | 0/51 | 51 缺失 |
| 2026-12-14 17:10:32 | 0/51 | 51 缺失 |
| 2026-12-14 22:40:13 | 51/51 | QFQ 可读；身份与 manifest 未由此预检 |

实际 12 月 14 日 EOD manifest（16:40:48、17:10:32）均为 `blocked_data`，`source_contract_id=unverified`，coverage error 为 `unknown_or_undated_status`，expected roster 51。晚间 QFQ 补齐不使早先批次变为 ready；尚无可作为同池写入依据的有效身份快照。因此不能从当前结果生成或宣称 12 月 14 日完整 M1 排名。

## 显式迁移操作清单（未执行）

```powershell
.\.venv-intraday\Scripts\python.exe scripts\migrate_forward_ledger_lineage.py `
  --db runtime\data\lumo_data.sqlite --check

# 只有在单独安排的生产变更窗口明确执行后，才运行：
.\.venv-intraday\Scripts\python.exe scripts\migrate_forward_ledger_lineage.py `
  --db runtime\data\lumo_data.sqlite --apply
```

迁移后再用只读 QFQ 预检和新的有效 EOD manifest 运行后续盘后批次。当前 12 月 14 日批次不应重写或补造身份时点。生产合并、数据库迁移、项目构建和部署均未在本轮执行。

## 未完成及阻塞

1. 12 月 14 日历史 EOD 身份状态不完整；需要新盘后批次具有独立、同代码同日期且 cutoff 前收到的身份/ST 证据，不能用晚到数据改造旧批。
2. 账本主库需要单独显式运行迁移；本轮仅做预检，没有写主库。
3. 目前验证覆盖隔离数据库和 HTTP 路由桩测试，没有部署后页面/worker 端到端运行证据；也未重建镜像或发布。

## 本轮文件

- `analysis/forward_ledger.py`
- `scripts/eod_collector_scheduler.py`
- `webui/robyn_app.py`
- `scripts/migrate_forward_ledger_lineage.py`（新增）
- `scripts/preflight_forward_ledger_cohort.py`（新增）
- `tests/test_forward_ledger.py`
- `tests/test_forward_ledger_lineage_migration.py`（新增）
- `tests/test_eod_scheduler_persistence.py`
- `tests/test_robyn_app.py`
