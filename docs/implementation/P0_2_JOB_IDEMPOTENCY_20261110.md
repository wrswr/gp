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
  返回 `idempotency_conflict`。入口的快速查找也按当前账户 scope 过滤，避免在进入
  SQLite 原子路径前跨账户复用近期任务；匿名旧记录仅在匿名请求下兼容。
- `webui_jobs` 增加 `scope_id/owner/fence/lease_until`；worker 领取任务时在
  `BEGIN IMMEDIATE` 中递增 fence 并写入租约。只有仍持有相同 owner+fence 且租约未过期
  的 worker 才能发布进度、日志和结果；已过期任务可被新 worker 接管，旧 worker 的迟到
  更新被拒绝。带账户 scope 的请求只复用同一 scope；历史 NULL scope 仅按
  `anonymous` 兼容，不跨账户复用。
- 租约时长由 `LUMO_JOB_LEASE_SECONDS` 控制（60 秒至 24 小时，默认 1 小时）；worker
  生命周期内按 owner+fence 自动心跳续租，worker 退出后停止续租。心跳失败不会改写
  终态，旧 worker 仍不能绕过 fence 发布。
- 兼容适配器未提供该接口时保留旧 `start()` 路径，不能把轻量测试替身冒称跨进程保证。

## 边界

- 这是本地任务登记/幂等保证，不代表供应商请求“恰好一次”；worker 在远端已发出但
  未收到响应时仍须按原对账/不确定状态规则处理。
- 账户 scope、owner、fence 和租约只保护本地任务状态发布，不授予任何供应商或真实
  数据权限；远端授权、计费与请求去重仍保持 `pending/unknown`。
- `/api/data/ensure` 与 `/api/data/jobs/:job_id` 已绑定现有 C6 Bearer 账户上下文；
  JobStore 的任务详情、近期列表和状态列表按 scope 过滤，跨账户读取按不存在处理。
- 真实多进程、崩溃恢复、账户权限和供应商计费仍需统一回归与环境验收，当前不宣称
  P0.2 整包通过。
