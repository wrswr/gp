# W0–W7 外部验收门与本地实现收尾记录

日期：2026-10-26（Asia/Shanghai）  
范围：收尾 W1 供应商总截止的最后一个本地事务缺口，并把 W0–W7 当前无法由本地代码证明的外部验收条件逐项登记。代码仅在隔离工作副本；生产目录未修改。无真实行情/模型请求、常驻任务、数据库迁移或部署。

## 本轮结论

- **本地缺口：已修复并通过相关离线回归。** 截止预算在 OHLCV 写入与 canonical merge 共用的 SQLite 事务提交前再次校验；若准备写入期间预算耗尽，事务回滚，不留下 observation batch 或行情行。新回归用例覆盖这条路径。
- **截止语义仍是协作式，不是硬杀请求。** 各传输超时受剩余预算限制，截止后不启动后续 provider、不返回本轮迟到结果；但已发出的 HTTP 和 efinance daemon worker 无法被当前同步适配器强制杀死。SQLite commit 自身若在最终校验之后发生异常长阻塞，也不是本实现可保证的墙钟中止。代码不得把“120 秒”宣传成可强制中止的 SLA。
- **外部验收门：证据清单已闭环，验收本身未通过。** 没有供应商书面授权、真实受控运行与成熟业务结果，不能将代码/单股探针/模拟成交算成生产验收。

## 本地缺口：W1 持久化跨截止线

此前 provider 返回后、进入持久化前虽有截止检查，但 repository 在事务内部完成观察记录和 canonical upsert 后直接提交。如果事务准备过程跨过截止，调用方后来虽然会拒绝返回结果，迟到行仍可能已经写入。

修复在 `data_store/data_coverage_repo.py` 增加可选 `before_commit` guard，guard 抛错时由同一事务回滚 observation 与 canonical 行；`data_store/ohlcv_fetch.py` 传入本轮 deadline guard，并将截止异常转换为 fail-closed 的 `DailyRangeUnavailableError`。`record_observation_only` 也透传该可选 guard。测试模拟 canonical upsert 完成前预算过期，并断言 observation batch 与 canonical 表均为 0 行。

验证命令（一个隔离 pytest invocation；测试 SQLite/basetemp 都在 `lab_tmp`；TUSHARE_TOKEN 为空）：

```powershell
python -m pytest -q --basetemp lab_tmp/pytest-w0w1-deadline-final-20261026 tests/test_ohlcv_deadline_contract.py tests/test_ohlcv_source_coverage_contract.py tests/test_ohlcv_staleness_refresh.py tests/test_ohlcv_repo.py tests/test_bar_timeline_adapter.py tests/test_kline_service.py tests/test_kline_frozen_bar_overlay.py tests/test_data_ensure_jobs.py tests/test_job_store.py tests/test_robyn_app.py tests/test_capital_rankings_source_rights_boundary.py tests/test_research_collectors_source_rights_boundary.py tests/test_sector_api_source_rights_boundary.py tests/test_intraday_kline_availability_contract.py tests/test_import_ohlcv_manifest_contract.py
```

结果：**156 passed, 1 skipped，11.46 秒**；定向 deadline 套件单独 **8 passed，1.63 秒**。跳过项是已安装处理后不再运行的 baseline-only characterization。全部测试使用 mocks/隔离临时 SQLite；没有预测标签，准确率分母 N=0。完整 W0/W1 先前整合日志的 143 passed/1 skipped 是不同的旧测试集合，不与本轮 156 项相加为独立预测结果。

## 外部验收门台账

| 工作包 | 当前不能由代码证明的门 | 已核对证据/现状 | 清除门槛与责任材料 |
|---|---|---|---|
| W0 来源权利 | 行情、资讯及衍生输出的访问/存储/展示许可、用途、配额 | `config/source_rights_registry.json` 共 108 个 source×dataset×frequency×purpose scope；108 pending，书面 evidence 0，条款哈希 0 | 项目数据/合规负责人提供针对具体 provider/product、账户主体、端点、用途（实时/历史/分析展示/存储保留/衍生输出/训练/共享）及速率/配额的书面合同或许可；登记版本和文档 SHA-256 后逐 scope 复核。用户允许联网不等于供应商商业数据授权。 |
| W1 日线/分钟线真实源契约 | 线上新鲜度、bar 时间语义、逐证券交易/停牌时间轴、分钟范围能力 | Sina `sh600000` 单日 48/48 槽位样本只证明一次结构对齐；不是权威时间合同或跨股票覆盖。efinance 0.5.9 审计显示 OHLCV 实际走 Eastmoney，且单个客户端调用可能产生多个底层 HTTP 请求；MIT 包许可不等于行情权利 | 在 W0 授权来源下，供应商/数据所有者书面确认时区、bar end/start、发布时间/接收时间、水位、停牌日历、精确区间/分页和配额；以获批账户在受控窗口对固定证券做脱敏实测。没有这些能力就继续返回 `unknown` 并停止当前研判，不得称完整。 |
| W2 200 股与连续 5 交易日 | 实际容量、真实采集覆盖、重启恢复、运维指标 | 目前只有隔离模拟/离线工程验收；没有获批数据源下冻结的 200 股池和五个真实交易日清单 | 数据/运维负责人先给许可来源、staging 账户与窗口、冻结 200 股名单、进程重启/恢复条件。连续 5 个交易日记录每股每槽分母、覆盖/准时覆盖、持久化成功、错误分类、延迟分位数、重复与 fencing 旧写 0、跨日恢复；达到原方案门槛后复核。不得用离线 32/32 或短探针替代。 |
| W3 预测与标签 | 有效的方向/概率效果 | 目前无冻结且成熟的独立确认标签，成熟预测分母 N=0 | 研究负责人提供预注册标签定义、预测输入快照/发布时间、成熟日期区块与未见确认窗；冻结后才按明确分母报告 precision/recall、方向/拒判率与校准。 |
| W4 多日研判 | 无幸存者偏差的点时全市场/证券池与比较 | 现有 roster 是候选池，不等于历史全市场；缺点时可得时间/完整历史成员 | 数据负责人提供带生效时点的历史证券池/上市退市、行业与风险状态；或者冻结未来前瞻样本，再与同日同池基准比较。没有该输入不得宣称历史样本外有效。 |
| W6 退出/成本后效用 | 真实委托、成交、费用、滑点和信号/库存关联 | 模拟 FIFO/T+1 工程测试通过不构成真实成交证据 | 执行/券商负责人提供授权且脱敏的委托/撤单/成交/费用/滑点记录及信号、持仓批次、可卖量关联；无法提供时只能报告模拟结果。 |
| W7 正式交付 | 正式仓库合并、迁移/回滚、构建和部署验收 | 隔离候选有实现；未合并进生产，未运行迁移或部署 | release owner 批准变更窗口，完成正式仓库 review、备份/迁移演练、回滚验证、构建与 staging QA 后才可评估发布。 |

### 外部证据的可追溯文件

- Sina 单股/单日有限探针：`lab_tmp/onsite_acceptance/sina_timestamp_contract_600000/W2_SINA_TIMESTAMP_RESULT_20261024.md`。记录 48/48 槽位；文件 SHA-256 `4634FC9BCAEA369A505292A9F4EC40DFC4B272AB438324C1AC788256F72121F3`。
- efinance/Eastmoney 路径与许可审计：`lab_tmp/onsite_acceptance/efinance_package_audit/W2_EFINANCE_059_ENDPOINT_AUDIT_20261024.md`。文件 SHA-256 `DA87324A594655DE0A0AE2AD8987411213F423E94E5EA9C002006D6B16BB5895`。审计明确 0.5.9 wheel 的 MIT 许可只覆盖客户端软件；所查 Eastmoney 条款要求相关市场数据使用/传播另行取得书面同意。
- 权利登记表：`config/source_rights_registry.json`，SHA-256 `2CDA0A08A876DD095EC6183FD0F9F44045AC863CCC4256BC48EF3CFAFC8F99C0`。
- 本轮隔离回归日志：`lab_tmp/w0w1_deadline_final_20261026.log`；哈希列于 `docs/implementation/baselines/w1_deadline_transaction_20261026.sha256`。

## 状态边界

本轮关闭的是“W1 截止预算可能在 SQLite 提交前耗尽却仍落库”的一个本地工程缺口，并形成外部门的材料/责任/重审清单。它不表示 W0–W7 全部完成、真实行情验收通过、预测准确率提升或可以发布。外部门需要上述负责人提交真实证据；收到材料后逐 scope/逐日期块复核，不降低原方案标准。

## 2026-10-26 定向复核：授权待证时的线上补齐阻断

注册表复核为 108/108 个 source×dataset×frequency×purpose scope 仍处于 `pending_written_evidence`，证据记录 0、条款哈希 0（SHA-256：`2CDA0A08A876DD095EC6183FD0F9F44045AC863CCC4256BC48EF3CFAFC8F99C0`）。针对资金榜、研究采集器、板块 API、异步补齐任务和分钟线可用状态运行隔离回归，命令：

```powershell
python -m pytest -q --basetemp lab_tmp/rights-pending-fetch-guard-20261026 tests/test_capital_rankings_source_rights_boundary.py tests/test_research_collectors_source_rights_boundary.py tests/test_sector_api_source_rights_boundary.py tests/test_data_ensure_jobs.py tests/test_intraday_kline_availability_contract.py
```

结果 **33 passed，4.72 秒，单 runner**；空 Tushare token、隔离 SQLite/临时目录，无真实行情请求。日志 `lab_tmp/rights_pending_fetch_guard_20261026.log` SHA-256：`FB9B27C086811AD7FAA4BCCADBF13493E65E796A8F384A51E6AC685863AA6A2C`。这是授权 fail-closed 的工程行为验收，不证明线上源可用或预测有效；本轮未取数，成熟预测分母 N=0。

取数阻塞解除条件：数据/合规负责人提交具体 provider/product、许可主体与账户、端点、用途范围（实时/历史、分析展示、缓存保留、衍生输出/训练/共享）、配额/速率及书面条款；保存条款版本和 SHA-256 后逐 scope 审核并更新准入。用户允许联网不等于供应商数据许可。取得许可后再用获批账户进行受控取数和覆盖验证。
