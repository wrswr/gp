# 评分线程与三日快照锁修复交付

日期：2026-11-16。范围：仅异步评分器、三日决策快照仓储及新回归测试；未操作运行数据库，未部署容器。

## 证据与结论

1. 对 Git HEAD 的原仓储函数，在内存数据库创建触发器，使第二个成员 INSERT 抛出 IntegrityError。旧版留下主记录 1 条、成员 1 条，而声明成员数为 2。已证实：autocommit 路径存在部分快照落盘缺陷。
2. 临时磁盘库 DELETE 默认模式中，让评分线程持有 BEGIN IMMEDIATE 后等待。30ms 等待超时后，线程仍运行，另一个连接 BEGIN IMMEDIATE 明确收到 database is locked。释放测试线程后，新包装器 close_conn 回滚未提交事务，其他连接立即可写。已证实：超时不等于线程退出，以及此类持锁路径能导致竞争。
3. **尚未证实线上 600460 的实际持锁者就是评分线程**。本次没有线上锁拥有者栈或跨容器事务证据，不能宣布整个页面问题已修好。

## 修改

- 评分线程独立资源包装：复制调用方 ContextVar（保持账户上下文），真实退出时关闭其线程本地连接，记录起止 PID/TID、耗时，以及发现的未提交事务。
- 真实工作线程完成前不释放其容量；超时只放弃结果，不将线程误认为空闲。容量耗尽返回显式 WorkerCapacityExceeded，不排队新增超时遗留工作，不返回假分数。
- Python 线程不能强杀：活动 I/O 在超时后仍可能继续，只有真实退出才清理。不同评分器实例的线程池仍独立，底层网络调用必须有有限超时；本修复不是强制终止机制，也不能保证所有下层自建线程均已退出。
- 快照 JSON 在写锁前序列化；主表及全部成员放进 SAVEPOINT。失败全部回滚；嵌套调用仅回滚自己的保存点，不提交/回滚调用者事务。
- 写入诊断输出数据库路径哈希别名、PID/TID、事务前后状态、SQL 错误码及总耗时。总耗时包含等待与写入，**不是精确持锁时长**；日志不输出原始数据或凭据。
- 锁异常继续抛出，不吞异常、不增大 busy_timeout、不修改 journal_mode、不清空/迁移数据。

## 可复验命令与结果

工作目录 E:\lumo-trade：

```powershell
.\.venv-intraday\Scripts\python.exe -m pytest tests/test_scoring_worker_and_snapshot_locks.py tests/test_multi_day_decision_repo.py tests/test_review_missing_score_and_input_reuse.py tests/test_connection_initialization_cleanup.py -q
git diff --check -- analysis/async_opportunity_scorer.py data_store/multi_day_decision_repo.py
```

最终 **19/19 passed，13.50 秒**；无跳过。新增 5 项覆盖部分写入回滚、外层事务归属、嵌套失败保留调用方修改、锁失败可见及释放后重试、线程超时/连接清理/账户上下文。既有 14 项回归通过。diff --check 通过，仅行尾转换提示。

## 交接验收

由负责部署的会话重建后单次页面测试 600460，关联 score_worker 与 snapshot_write 日志；若仍锁住，依据 PID/TID 和事务别名定位真正持锁路径。不能将采集成功或上述 19 项测试当作页面评分和预测通过，也不能将 blocked_data 自动归因于 SQLite。

补丁：SCORING_SNAPSHOT_LOCK_FIX_20261116.patch（两处源码；新增测试单独见文件）。未提交 Git，避免包含其他会话工作。

## SHA256

- `analysis/async_opportunity_scorer.py`: `b6847fc0fdee30bd07466c99045ec8309c5b156dad056527b103b96b1e6dfbd3`
- `data_store/multi_day_decision_repo.py`: `856a5e59a938a8affec9ca3dbeebc00fde8706dfabecf8b07eefd5700184a998`
- `tests/test_scoring_worker_and_snapshot_locks.py`: `ac623d47f25e8169bafa69accd035b3f32146793b22bcb1156716f71cd1216a4`
- patch: `15f26bd1af686c2abc6575bdbd1d34920821763083d25d3612dcefb652224292`
