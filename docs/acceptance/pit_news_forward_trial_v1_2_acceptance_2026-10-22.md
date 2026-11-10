# PIT 新闻前瞻试验 SQL 合约 v1.2 验收

日期：2026-10-22  
范围：仅修订隔离实验区 SQL 规格和内存 SQLite 合成验证器。没有读取真实股票数据、没有调用网络数据源、没有改动生产目录。

## 变更前冻结

| 项目 | 结果 |
|---|---|
| v1.1 SQL | `lab_tmp/specs/pit_news_forward_trial_v1_1.sql` |
| 冻结 SHA-256 | `404BCBE500B42F7492035BD327E0939DC5EC2B798DC99E855DED435F25F8E3E7` |
| 冻结复核 | 变更后哈希仍一致，v1.1 未被覆盖 |
| v1.1 基线验证 | 37 项通过，Python 3.11.5，单进程，SQLite `:memory:` |
| 基线耗时 | 墙钟 0.3871 秒；Python CPU 0.09375 秒 |
| Python 跟踪堆峰值 | 1,895,631 字节（`tracemalloc`，不含 SQLite 原生分配） |

v1.1 文件保留不变，v1.2 是新文件。

## v1.2 合约改动

1. **权限未知时拒绝准入。** `rights_event` 分开记录 `unknown / verified / denied`。只有 `verified` 可以携带允许用途的权限位；每个捕获、正文、派生、训练、预测、股票关联和来源链接门都明确要求 verified。条款哈希、证据 URI 与哈希、授权主体、用途、审核人及审核时间为必填结构；空值、非十六进制和重复占位哈希会被挡住。
2. **补齐本地时间可见性。** `capture_event.received_at` 记录系统实际收到时间。预测输入要求本地 capture、receive、派生就绪、派生存储以及所依赖正文存储都不晚于 `feature_cutoff`；仅仅在 manifest 创建前存入不再够用。训练输入也按 `training_cutoff` 检查。
3. **派生就绪时间不能穿越来源。** `processing_ready_at` 必须晚于本地 capture 和 receive；使用正文时，还必须晚于正文存储。
4. **标签状态和标签类别正交存储。** `maturity_state` 与 `outcome_class` 分开；未成熟/来源不完整不能冒充方向类别。成熟标签需有目标结束时间、匹配预测期限的交易日序号、目标定义版本与哈希、覆盖目标结束的来源水位及其哈希、来源批次、标签哈希和实际成熟时间。成熟状态只允许从 pending 或 source-incomplete 追加转换，终态不可改写。`mature_direction_labels` 视图只含成熟的 up/neutral/down 标签。
5. **明确原始与规范化哈希语义。** 新闻 metadata 使用 `metadata_raw_sha256` 表示精确上游字节，`metadata_canonical_sha256` 表示 UTF-8 RFC 8785 JCS 字节，并固定规范版本。两种哈希不再共用一个含糊字段。

v1.2 SQL SHA-256：`648804F8E87185A838AE6854BEAA84EE3992B68FACE35C53B4807AF2954A7FFE`。v1.2 验证器 SHA-256：`C27DE4F094F73A95CF021FA8F81172D52326BED5221FC96874481DB132882B99`。

SQL 只能检查证据字段、哈希格式、事件时序和标签状态关系；它不能证明 URI 指向的授权文件真实有效，也不能独立证明来源水位完整。生产或研究任务使用前，必须由独立校验器读取并验证授权条款、原始字节、JCS 序列化和水位证明。

R2 的 OHLCV 专属 `bar_start/bar_end` 与 `interval_start/interval_end` 枚举映射不属于这份新闻合约；v1.2 没有伪称已解决该 5 分钟行情字段问题。

## 合成验证结果

| 版本 | 检查项 | 结果 | 墙钟 | Python CPU | Python 跟踪堆峰值 |
|---|---:|---|---:|---:|---:|
| v1.1 基线 | 37 | 全部通过 | 0.3871 秒 | 0.09375 秒 | 1,895,631 字节 |
| v1.2 | 58 | 全部通过 | 0.3519 秒 | 0.09375 秒 | 2,609,875 字节 |

v1.2 新增覆盖未知/占位授权拒绝、receipt 晚于 cutoff、派生或正文时间倒置、cutoff 后才存储、成熟水位和哈希缺失、状态追加转换、成熟 no-trade 与 missing-data 区分，以及方向指标视图排除未成熟/非方向结果。成熟记录可在完整证明已到达时首次入库；已有 pending/source-incomplete 记录只可追加成熟快照，成熟终态不能改写。全部只用虚构时间和虚构哈希。

### 复现命令

Python：`C:\Users\Admin123\AppData\Local\Programs\Python\Python311\python.exe`（3.11.5）

基线：

```powershell
python -B E:\lumo-trade-lab-20261022\lab_tmp\specs\verify_pit_news_forward_trial_v1_1.py
```

改后：

```powershell
python -B E:\lumo-trade-lab-20261022\lab_tmp\specs\verify_pit_news_forward_trial_v1_2.py
```

两次均串行运行，每次 1 个 Python 进程、1 个内存数据库；没有下载数据、写入行情库或触碰生产服务。计时由 PowerShell `Stopwatch` 记录；CPU 与 Python 跟踪堆由同进程包装器 `time.process_time()`、`tracemalloc.get_traced_memory()` 记录。堆峰值不含 SQLite C 扩展原生分配，因此不是进程 RSS。

## 验收结论与边界

**规格层合成验收通过；这不表示新闻选股、收益预测或真实数据授权已通过市场验证。** v1.2 有明显破坏性 schema 变更，不是可直接套用到既有数据库的迁移脚本。它仅为 lab 合约版本；真实数据试验前还需要授权证据外部核验、原始/规范化哈希重算、来源水位审计，以及独立时间段的 PIT 回放。

主要文件：

- SQL 合约：`lab_tmp/specs/pit_news_forward_trial_v1_2.sql`
- 合成验证器：`lab_tmp/specs/verify_pit_news_forward_trial_v1_2.py`
- 机器可读运行记录：`lab_tmp/results/pit_news_forward_trial_v1_2_acceptance_2026-10-22.json`
