# Lumo Trade「自选股定时研判」页面可控与默认开启修复验收报告

- **验收日期**：2026-12-13
- **验收环境**：Docker 容器 `lumo-trade`（`http://127.0.0.1:7070/`）

---

## 一、问题根因与修复内容

- **根因**：`compose.yaml` 设置了全局环境变量 `KRONOS_DISABLE_BACKGROUND_SCHEDULERS=1`，导致 `webui/robyn_app.py` 在启动及 `/api/settings/stock-push` 接口中强制将 `scheduler_enabled` 置为 `False` 且不启动 `stock-push-scheduler` 线程，页面开关无法真正生效（始终显示 `已暂停（仅保存配置）`）。
- **修复**（`webui/robyn_app.py`）：
  1. `startup_handler` 在非离线测试模式下默认启动 `webui_core.start_stock_push_scheduler()`（其他旧后台轮询仍受 `KRONOS_DISABLE_BACKGROUND_SCHEDULERS` 控制，不增加额外噪声与负载）。
  2. `GET /api/settings/stock-push` 与 `POST /api/settings/stock-push` 改为仅受 `KRONOS_OFFLINE_TEST_MODE` 限制；开启时即时确保调度线程运行，关闭时立即停止触发。
  3. 保持 `StockPushService` 默认配置 `enabled = True`（默认开启）。

---

## 二、三轮深度自测记录

1. **第 1 轮（核心主路径）**：容器重启后 `GET /api/settings/stock-push` 返回 `scheduler_enabled: true`、`stock_push.enabled: true`、`next_run_at: "2026-12-14 09:30"`。
2. **第 2 轮（双向切换边界）**：`POST /api/settings/stock-push` 切 `enabled: false` 返回 `next_run_at: null`；切回 `enabled: true` 恢复 `next_run_at: "2026-12-14 09:30"`。
3. **第 3 轮（真实浏览器页面巡检，`1440×900`）**：
   - 默认重载页面：`#stockPushRunBadge` 为绿色 **`运行中`**，`下次自动研判：2026-12-14 09:30（北京时间）`，`配置：开`。
   - 切换关闭 + 保存设置：徽章切换为 **`已关闭`**，`下次自动研判：已关闭`。
   - 切回开启 + 保存设置：徽章恢复绿色 **`运行中`**，`下次自动研判：2026-12-14 09:30（北京时间）`。
   - Console 报错 **0**、HTTP >= 400 **0**、`NaN/undefined` **0**、横向溢出 **0px**。
   - 截图证据：`final_step_469.png`。
