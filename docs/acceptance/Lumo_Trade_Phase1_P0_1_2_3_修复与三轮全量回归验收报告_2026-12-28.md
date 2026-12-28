# Lumo Trade 第 1 阶段（P0-1 / P0-2 / P0-3）修复与三轮全量回归验收报告

- **验收日期**：`2026-12-28`（上海时区）
- **运行镜像**：`lumo-trade:local`（镜像 ID：`4edaa08f7d83`）
- **验收范围**：[Lumo_Trade_P0修复清单_2026-12-28.md](file:///C:/Users/Admin123/Downloads/Lumo_Trade_P0修复清单_2026-12-28.md) 第 1 阶段（P0-1 催化合同统一、P0-2 历史回填隔离、P0-3 次日 09:30 自用设计备注与收益口径标注）。

---

## 一、修复清单与设计边界说明

| 编号 | 修改文件 | 修复内容 |
|---|---|---|
| **P0-1** | [overnight_catalyst_service.py](file:///e:/lumo-trade/analysis/overnight_catalyst_service.py)、[forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py) | 统一催化合同 `CATALYST_SCHEMA_VERSION = "overnight-catalyst-v2"`，规范化强度档位 `强/中/弱` 与共享解析函数 `parse_catalyst_payload_for_code()`；读取缺失合同字段或异常时显式标记 `catalyst_status="unknown"` 并打 warning 日志，彻底消除静默 0 分 |
| **P0-2** | [forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py) | 历史无记录锚点改走 `historical_replay=True`（按锚点时点截断上下文、不读未来催化/外围及实时闸门），返回 `source="backfill_replay"` / `record_kind="replay"` / `is_valid_frozen=False` 且**不向 `stock_forecast_tracks` 写入假冻结行**；新增 `_is_valid_frozen_track()` 校验 `created_at`，复盘命中率/MAE 分母严格剔除历史污染样本并在 `stats.backfill_excluded_count` 中披露 |
| **P0-3** | [formal_validation_ledger.py](file:///e:/lumo-trade/analysis/formal_validation_ledger.py)、[forecast_track_service.py](file:///e:/lumo-trade/analysis/forecast_track_service.py) | **按用户自用需求明确保留次日 `09:30` 冻结窗口**，在两处代码添加 `DESIGN CHOICE (SELF-USE OVERNIGHT EVENT WINDOW — INTENTIONAL)` 备注说明需让隔夜/盘前突发情况参与研判，请专家跳过该纯盘后理论校验；预测线返回明确标示 `return_basis: "anchor_close_research_reference"` |

---

## 二、三轮不同视角深度自测记录

### 第 1 轮：核心主路径、单测验收与实盘库核验
- **新增单测** [test_p0_1_2_3_catalyst_and_replay.py](file:///e:/lumo-trade/tests/test_p0_1_2_3_catalyst_and_replay.py)：**3/3 PASS**
  - P0-1：强利好 `+0.025`、中利空 `-0.015`、缺合同字段返回 `unknown + catalyst_payload_missing_matches_list`、消融开/关 `target_1d` 产生真实差异 — **PASS**
  - P0-2：历史锚点 `2026-12-22` 回放不读取 `2026-12-28` 未来催化/外围、返回 `backfill_replay`、库表写入 `0` 行 — **PASS**
  - P0-3：次日 `09:12:35`（`< 09:30`）合法、次日 `09:35:00`（`>= 09:30`）拒绝 — **PASS**
- **实盘库 `runtime/data/lumo_data.sqlite` 实测**：
  - `2026-12-28` 缓存 6 条隔夜催化现已正常解析非 0 加减分（`600699 +0.015`、`002466 -0.015`、`000792 -0.015`） — **PASS**
  - `stock_forecast_tracks` 全部 257 行中精准识别出 `217` 条合法冻结样本与 `40` 条历史污染样本 — **PASS**

### 第 2 轮：边界条件、历史回放零污染、并发与安全隔离
- **实时 API 历史回放验证**（`GET /api/stock/forecast-track?code=600699&anchor_date=2026-12-15&days=15`）：
  - 返回 `record_kind="replay"`、`is_valid_frozen=False`、`return_basis="anchor_close_research_reference"`、`summary` 前缀 `[历史回放·非冻结]`；
  - 实查容器库 `SELECT COUNT(*) FROM stock_forecast_tracks WHERE code='600699' AND anchor_date='2026-12-15'` = **`0`**（零污染写入） — **PASS**
- **污染样本分母剔除验证**（`GET /api/stock/forecast-track?code=601800&days=15`）：
  - `evaluated_count=6`，`backfill_excluded_count=1`，`return_basis="anchor_close_research_reference"` — **PASS**
- **10 路并发 `forecast-track` 压测**：全部 `HTTP 200`，总耗时 `281.3ms`，`P50 = 179.7ms`，`Max = 252.7ms` — **PASS**
- **Caddy 安全校验**：伪造 `Host`、跨源 `Origin`、跨站 `Sec-Fetch-Site` 全部 `HTTP 403` — **PASS**

### 第 3 轮：用户视角全页面浏览器点击回归
- **执行会话**：`e6519666-3ebb-4dcd-b308-ce16a565aad6`（真实访问 `http://127.0.0.1:7070/`）
- **核心指标**：Console 报错 **0**、HTTP `>= 400` **0**（50 个请求）、`NaN`/`undefined` **0**、缺陷 **0**。
- **全功能实点**：研判巡检 8 项卡片（含第 5、8 项非 Bug 保护说明文案）、隔夜催化扫描（6 只）、`研判个股`（空校验 + `002269` 实测完成）、`预测历史`（`002269` / `000538` 结论卡与 SVG 图）、`数据检查` 抽屉、`触发记录`（0 条 `全市场筛股` 残留）、`我的自选股`（36 只）全部通过。

---

## 三、验收报告独立回测（实时容器 `4edaa08f7d83` 复核）

本报告交付前已再次对照实时接口与容器数据库逐项复核，全部通过项与数值 100% 一致。

## 四、已知边界与后续排期
- 本次完成第 1 阶段（P0-1 / P0-2 / P0-3）；第 2 阶段（P0-7 排雷严格 PIT + 第 10 项）、第 3 阶段（P0-4/5/6 + 第 9 项正式账本内核）、第 4 阶段（第 8、11 项管线接通）按既定排期后续推进。
- 盘后时段 `lumo-trade-eod-collector` 正按计划采集 `2026-12-28` 当日日线，采集完成后巡检第 2、3 项将自动转绿。
