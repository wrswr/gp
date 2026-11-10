# 隔离副本清理目标（仅保留股票数据）

## 目标

迁移完成后，`E:\lumo-trade` 的 `dev` 成为唯一可运行代码目录。所有隔离副本只保留：

1. 股票/市场历史数据（OHLCV、日线/分钟线、已明确标注的行情衍生数据）；
2. 与这些数据一一对应的来源、时间范围、复权口径、授权状态、覆盖率、哈希和接收时间等不可变元数据。

隔离副本不得保留 Python/JS/脚本/配置、虚拟环境、wheel/site-packages、`__pycache__`、测试运行器、模型运行时、报告生成器或非股票业务数据。

## 清理门禁

在以下条件全部满足前，禁止删除隔离代码或依赖：

- `dev` 的研判、三日预测、分钟预测、PIT/来源契约和 UI 调用链已接入；
- 主目录离线回归通过，测试分母、`unknown`、失败和授权阻断均有证据；
- 所有隔离副本已由 `scripts/build_isolation_retention_manifest.py` 生成清单并复核；
- `stock_data_candidate` 每一项均有数据字段与来源证明；不明确的文件转为 `non_stock_artifact`，不得因扩展名保留；
- 清理后再次扫描，隔离副本代码/依赖计数为 0，股票数据和元数据哈希不变。

## 明确不迁移

量化买卖、模拟盘、纸面交易和交易回测保持主目录原样，不参与本次研判/预测逻辑迁移；它们既不从隔离副本复制，也不因清理研判隔离代码而改写。

## 2026-11-10 实证结果

- 主目录 `dev` 已承载两个实际工作树（`customer_api/working`、`intraday/working`）的研判、三日预测、分钟预测、PIT/来源契约、运行账本和验收夹具；源码路径核对未发现需再复制的非量化源码。仅量化 FIFO 测试保持原范围，不迁移。
- 主目录回归证据：日线/三日相关 `164 passed, 2 skipped, 2 subtests passed`；分钟全组 `114 passed, 1 skipped, 1 deselected, 9 subtests passed`；LLM 兼容性、股票评分、批处理审计等定向回归均通过；另有 1 个 Windows Job Object 用例因宿主启动器 PID 与子进程 PID 不同而未通过，属于宿主进程断言问题，未宣称全绿。
- 最终清单：`docs/implementation/ISOLATION_RETENTION_MANIFEST_ALL_20261110_FINAL.json`。隔离根共 `102258` 个文件，仅剩 `stock_data_candidate=93877`（`12,454,924,783` 字节）和 `provenance_metadata=8381`（`394,112,849` 字节）；`code_or_configuration=0`、`dependency=0`、`non_stock_artifact=0`。
- 最终清单 SHA-256：`562649D838E1523658B301C634AA7AA0B26E695D17B0C1404420A965D619EDCC`；清理器 `--plan-only` 复核 `eligible_files=0`、`eligible_dependency_dirs=0`、`eligible_bytes=0`。
- 独立扩展名复扫结果：Python/JS/TS/配置/脚本/二进制依赖扩展名文件 `0` 个；保留的数据和来源元数据未执行重写。
- 清理器已支持 Windows 只读属性、重叠依赖目录和幂等重跑；清理期间曾遇到的 `WinError 3/5` 均已通过重生成清单与精确重试闭环，不绕过保留分类。

清理完成后，隔离根只作为股票数据/来源档案存储，不再是可运行代码目录；未来如需重新开发，必须在 `dev` 派生分支建立新的隔离副本，并重新生成清单后才可写入。

## 2026-11-10 父级实验目录收尾

此前清理的是 `lab_tmp/coordinator_isolated_patch_20261023`；本次进一步审计并清理整个 `E:\lumo-trade-lab-20261022`。父目录 `lab_tmp` 之外的 503 个源码路径全部已存在于 `E:\lumo-trade`，50 个哈希差异为主目录迁移后的更新版本，无需回拷。全根清理后：

- 最终清单：`docs/implementation/ISOLATION_RETENTION_MANIFEST_LABROOT_20261110_FINAL.json`；SHA-256：`5EF699A5F35CF975B3ABD42266E28F76F7F4F1FDDC7F3FE8E826F9BD7CCF9E34`。
- 仅保留 `stock_data_candidate=12,997,758,078` 字节、`provenance_metadata=394,588,228` 字节。
- `code_or_configuration=0`、`dependency=0`、`non_stock_artifact=0`；代码/依赖扩展名独立扫描为 `0`。
- 清理器 `--plan-only` 返回 `eligible_files=0`、`eligible_dependency_dirs=0`、`eligible_bytes=0`。

因此 `E:\lumo-trade-lab-20261022` 现在是股票数据与来源档案目录，不再是第二个代码项目。
顶层仅剩 `lab_tmp` 数据目录、`docs` 中的 6 个档案元数据文件和 `LAB_BASELINE_SHA256.csv`；旧的空代码目录也已移除。
