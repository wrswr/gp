# Lumo Trade 第 2 阶段（P0-7 排雷严格 PIT + 第 10 项未知态与 RAW 低价线）修复与三轮回归验收报告

- **验收日期**：`2026-12-28`（上海时区）
- **最终运行镜像**：`lumo-trade:local`（镜像 ID：`97e14a92df19`）
- **验收范围**：[Lumo_Trade_P0修复清单_2026-12-28.md](file:///C:/Users/Admin123/Downloads/Lumo_Trade_P0修复清单_2026-12-28.md) 第 2 阶段（P0-7 排雷非 PIT 泄漏修复 + 第 10 项缺失第三态 `unknown=不可准入` 与未复权 RAW 低价线）及第 3 轮回归中抓出的内存上限 OOM 修复。

---

## 一、修复清单

| # | 修改文件 | 修复内容 |
|---|---|---|
| **P0-7** | [mine_sweeper.py](file:///e:/lumo-trade/analysis/mine_sweeper.py) | ① 历史 PIT 模式（传 `as_of_date` 或 `observation_cutoff_at`）彻底禁用 `ohlcv` 非 PIT 回退、禁用无 `received_at <= cutoff` 的财务/资讯读取；② 拒绝非法 `as_of_date`（抛 `ValueError`，不静默当最新）；③ 黑名单按 `created_at` 时点生效，今日拉黑不回溯剔除历史候选；④ 历史模式不读当前名称表防 ST 未来泄漏，且 `_NAME_CACHE` 增加 6 小时 TTL |
| **第 10 项** | [mine_sweeper.py](file:///e:/lumo-trade/analysis/mine_sweeper.py) | ① 新增第三态 `severity="unknown"` 与 `admissible: bool` / `evidence_complete: bool` / `missing_core_evidence`，核心证据缺失即不可准入；② 低价面值退市雷（`< 3.00 元`）优先读取未复权 RAW 收盘价（`market_daily` / `raw_close`），并披露 `face_value_price` 与 `face_value_price_basis`，避免高分红前复权低价误杀 |
| **回归抓出的内存修复** | [connection.py](file:///e:/lumo-trade/data_store/connection.py)、[forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py) | 第 3 轮浏览器回归发现 `/api/watchlist/samples` 偶发 `HTTP 503 (OSError: Errno 12 Cannot allocate memory)`，因 Docker VM 内存上限仅 `1.86 GiB`、原 `32MB/16MB` 单连接 SQLite 缓存偏大；立即调优至 `8MB/4MB`，`lumo-trade` 容器内存占用由 `874.3 MiB (45.88%)` 降至 **`398.9 MiB (20.94%)`** |

---

## 二、三轮不同视角深度自测记录

### 第 1 轮：单测验收与实盘库主路径验证
- **单测汇总**：[test_p0_1_2_3_catalyst_and_replay.py](file:///e:/lumo-trade/tests/test_p0_1_2_3_catalyst_and_replay.py) + [test_p0_7_and_item10_mine_sweeper.py](file:///e:/lumo-trade/tests/test_p0_7_and_item10_mine_sweeper.py) **7/7 PASS**（验证非法日期抛异常、今日拉黑与当前 `*ST` 不回溯污染历史、历史缺失核心证据判 `severity="unknown"` 且 `admissible=False`、高分红股前复权 `2.40` 但 RAW 价 `5.20` 不误杀）。
- **容器实盘库实测**：
  - `002269` 实时：`blocked=True`，`admissible=False`，`face_value_price=1.32`
  - `000538` 实时：`blocked=False`，`admissible=True`，`face_value_price=58.54`，`basis="raw_market_daily"`
  - `000538` 历史 PIT（`as_of_date="2026-12-15"` 无 cutoff）：`severity="unknown"`，`admissible=False`，`missing_core=['financial_evidence_status', 'identity_evidence_status']`
  - 非法日期 `as_of_date="bad-date"`：抛出 `ValueError: invalid_as_of_date:bad-date` — **PASS**

### 第 2 轮：并发性能、安全与内存压力验证
- 10 路并发 `forecast-track`：全部 `HTTP 200`，总耗时 `269.1ms`（`P50 = 174.9ms`，`Max = 252.9ms`） — **PASS**
- Caddy 伪造 `Host` / 跨源 `Origin` / 跨站 `Sec-Fetch-Site`：全部 `HTTP 403` — **PASS**

### 第 3 轮：全页面浏览器点击回归 + 缺陷修复复测
- **执行会话**：`9cd9bcf8-c54d-46b6-be0f-aef280d89b99`（真实访问 `http://127.0.0.1:7070/`）
- Console **0 报错**、`NaN`/`undefined` **0 个**；8 项巡检、`002269` & `000538` 研判个股、预测历史、数据检查、触发记录、36 只自选股全部实点通过。
- **抓出并修复的缺陷**：`/api/watchlist/samples` 偶发 `HTTP 503 (Errno 12 Cannot allocate memory)` -> 调优 SQLite 单连接缓存至 `8MB/4MB` 并重建镜像 `97e14a92df19` 后，`lumo-trade` 内存占用减半（`398.9 MiB / 1.861 GiB`），复测 `/api/watchlist/samples` 与 10 路并发 `forecast-track` 全部 `HTTP 200`、0 报错。

---

## 三、下一步排期
- 接下来进入 **第 3 阶段（P0-4 + P0-5 + P0-6 + 第 9 项：正式前瞻账本 `formal_validation_ledger.py` 内核重构）**。
