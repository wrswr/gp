# Lumo Trade 交付级提速、非阻塞与界面优化验收报告

- **验收日期**：2026-12-13
- **验收范围**：单股研判提速与 `/api/jobs` 非阻塞优化、东方财富 502 快速熔断、辅助数据链路排查与工具脚本、页面表格 0px 横向溢出与采集桥说明折叠
- **改动文件**：
  - `webui/services/job_store.py` & `webui/job_store.py`：`PRAGMA busy_timeout=30000`、`PRAGMA synchronous=NORMAL`，将 `PRAGMA journal_mode=...` 移至 `_init_schema()` 仅初始化执行一次，消除 309 MB `webui_jobs.sqlite` 在 Docker NTFS 挂载下逐条日志 fsync 导致的阻塞与超时。
  - `analysis/sector_api.py`：在 `get_all_sectors()` 增加 5 分钟东方财富失败熔断（`_EASTMONEY_SECTOR_LIST_DOWN_UNTIL`）并将超时/重试收敛为 `2 次 × 4s`，不可达时立即回退新浪板块列表。
  - `webui/templates/stock_analysis_home.html`：将 `.quick-result-table` 与 `.quick-review-stock-table` 的 `min-width` 改为 `0`，主表第 9 列操作栏增宽至 `12%` 并紧凑化按钮尺寸；将平安客户端 PowerShell 采集桥说明折叠入 `details.bridge-help-details`。
  - `scripts/refresh_daily_basic.py`：新增可复用全市场 `daily_basic` 刷新脚本（尊重 TuShare 1 次/小时频控）。

---

## 一、三轮深度自测结果

### 第 1 轮：单股端到端耗时与 `/api/jobs` 并发非阻塞实测（`002242` 九阳股份）
- **任务 ID**：`10d0e4c6336b`
- **结果**：**PASS**
  - 端到端耗时 **`31.6s`**（优化前冷启动 122.44s / 热启动 37.86s）；
  - 任务运行期间 30 次 `/api/jobs/10d0e4c6336b` 轮询 **0 超时**，平均延迟 **`0.079s`（79ms）**，最大 `0.729s`；
  - `status='finished'`，`short_term_data_driven.input_data.status='available'`（486 根至 `2026-12-11`），`forecast_status='available'`。

### 第 2 轮：熔断生效复测（`000001` 平安银行）与 SQLite 状态检查
- **任务 ID**：`6b3e21d4ce7e`
- **结果**：**PASS**
  - 东方财富 502 熔断生效，端到端耗时降至 **`21.6s`**；
  - 21 次 `/api/jobs/6b3e21d4ce7e` 轮询 **0 超时**，平均延迟 **`0.069s`（69ms）**，最大 `0.640s`；
  - `status='finished'`，`short_term_data_driven.input_data.status='available'`（486 根至 `2026-12-11`），`forecast_status='available'`；
  - `webui_jobs.sqlite` 保持 `journal_mode='delete'`，`wal_exists=False`，`shm_exists=False`，0 `disk I/O error`。
  - 前端回归脚本 `tests/review_home_regression.cjs` 与 `tests/quick_review_processing_error.cjs` 全部通过。

### 第 3 轮：用户视角实时浏览器全页面验收（`http://127.0.0.1:7070/`，`1440×900`）
- **实测任务 ID**：`e0e104bb7a2e`（`002242` 九阳股份）
- **结果**：**PASS**
  - **三日基线槽位表（Table 0）**：`wrap.width = 1232.67px`，`table.width = 1231.33px`，横向溢出 **`0px`**（优化前 `+125.75px`）。
  - **9 列主研判表（Table 1）与第 9 列按钮**：`wrap.width = 1262.00px`，`table.width = 1260.67px`，横向溢出 **`0px`**（优化前 `+15.71px`）；第 9 列全部 4 个按钮（`研判链`、`依据`、`报告`、`平台观点`）右边界均小于 `wrapRight (1343.33px)`，余量 `11.67px ~ 97.67px`。
  - **采集桥说明折叠**：`details.bridge-help-details` 默认折叠（`open === false`），PowerShell 启动命令不再直接裸露在主界面。
  - **页面健康度**：Console 报错 `0`，HTTP >= 400 请求 `0`，`NaN` / `undefined` 均为 `0`。

---

## 二、已知真实边界（如实披露）
1. **TuShare `daily_basic` 频控**：当前账号免费/基础额度对 `daily_basic` 限制 **1 次/小时**，已提供 `scripts/refresh_daily_basic.py` 供盘后或限频恢复后一键补齐最新交易日全市场 5,579 只个股基本面。
2. **TuShare `moneyflow_dc` 权限**：当前账号返回 `40203`（无 `moneyflow_dc` 接口权限），且容器网络对东方财富 `push2` 返回 HTTP 502，个股资金流仍受数据源权限边界限制。
3. **AI 方向预测模型**：Kronos 未加载、T4 候选模型未配置，当前正式预测仍为 `zero-return-b0-v1` 零漂移基线。

---

## 三、验收报告独立回测
经独立查询实时 `/api/jobs/10d0e4c6336b`、`/api/jobs/6b3e21d4ce7e`、`/api/jobs/e0e104bb7a2e` 及 `webui_jobs.sqlite`、`lumo_data.sqlite`，报告中所有任务终态、数据条数、日期血缘与数据库模式均与线上实际状态 100% 一致。
