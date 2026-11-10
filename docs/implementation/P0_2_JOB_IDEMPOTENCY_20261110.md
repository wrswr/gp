# P0.2 补数任务幂等边界（dev）

本次只把现有 `data_ensure` 的业务键接入主目录的持久 JobStore，不改变供应商、
研判评分或预测结果。

## 已落地

- `JobStore.create_or_get_idempotent()` 在 `BEGIN IMMEDIATE` 内扫描该任务类型的
  全量持久记录；相同业务键复用旧任务，不受 UI 最近 N 条限制。
- `BackgroundJobService.start_idempotent()` 只有事务真正新建任务时才启动 worker；
  复用任务不会重复发起远端调用。
- `JobStore` 的每次 SQLite 连接在提交/回滚后显式关闭，避免 WAL 文件句柄泄漏阻塞
  重启、清理和临时验收目录回收。
- `data_ensure_jobs.submit_data_ensure()` 已优先调用该接口；同键请求哈希不一致仍
  返回 `idempotency_conflict`。
- 兼容适配器未提供该接口时保留旧 `start()` 路径，不能把轻量测试替身冒称跨进程保证。

## 边界

- 这是本地任务登记/幂等保证，不代表供应商请求“恰好一次”；worker 在远端已发出但
  未收到响应时仍须按原对账/不确定状态规则处理。
- 真实多进程、崩溃恢复、账户权限和供应商计费仍需统一回归与环境验收，当前不宣称
  P0.2 整包通过。
