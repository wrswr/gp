# Lumo Trade P0（Kronos-mini 自动加载与实时 3 日推理）测试与验收报告

- **验收日期**：2026-12-13
- **验收目标**：接通本地 SHA-256 校验的 `Kronos-mini` 启动自动加载，并将实时 3 日推理接入 `/api/daily-forecast/preview` 与前端「查看走势」情景图（同日同股可复现，同时完整保留 `B0` 零漂移对照与透明“实验参考/效果待前瞻验证”口径）。
- **改动文件**：
  - `webui/robyn_app.py`：在 `startup_handler` 中新增非阻塞后台线程 `_auto_load_pinned_kronos()`（检测本地 `/data/user/models/c6-pinned/Kronos-mini` 后自动加载并校验 SHA-256）；在 `/api/daily-forecast/preview` 路由中为 `model="KRONOS"` 注入 `run_kronos_daily_bars` 推理器。
  - `webui/services/daily_forecast_preview_service.py`：支持 `model="KRONOS"` / `"KRONOS-MINI"`，基于官方交易日历解析未来 3 个有效交易日 ISO 日期，按 `(code, last_day, len(completed))` 固定 PyTorch 随机种子实现同日同股严格可复现，异常时优雅回退 B0。
  - `webui/templates/stock_analysis_home.html`：同步 `window._kronosModelLoaded` 状态；模型就绪时「查看走势」自动请求 `model: 'KRONOS'`；走势图下方统计标签与估算依据文案按实际返回模型动态切换为 `第 3 根 Kronos-mini 预测点位` 与真实 Kronos-mini 说明。

---

## 一、三轮深度自测与回归修复记录

### 第 1 轮：自动加载与 `KRONOS` vs `B0` 核心接口对照（`002242` 九阳股份）
- **自动加载**：`GET /api/model-status` 返回 `loaded=True, available=True, current_model={'name': 'Kronos', 'device': 'cpu'}`；日志确认 `C6 Kronos-mini loaded from verified local artifacts`（约 2.6s 完成，SHA-256 核验通过）。
- **实时推理 vs B0 对照**：
  - `POST /api/daily-forecast/preview`（`model='KRONOS'`）：耗时 `1.34s`，返回 `model_ref.model_id == 'NeoQuasar/Kronos-mini'` 与真实非零 3 日预测点位及完整 `input_feature_audit`；
  - `POST /api/daily-forecast/preview`（`model='B0'`）：保持 `zero-return-b0-v1`（3 日收益均为 `0.0`），100% 向后兼容。

### 第 2 轮：多股验证、同日同股可复现性与容错边界
- **多股推理验证**：`000001`（平安银行）调用 `model='KRONOS'` 返回 `NeoQuasar/Kronos-mini` 真实非零 3 日预测（`12.07 → 12.11 → 12.17`）。
- **可复现性验证**：对 `002242` 连续两次调用 `POST /api/daily-forecast/preview`（相同输入 240 根日线），两次结果逐位完全一致：`[(1, 37.5364, -0.003546), (2, 38.0353, 0.009698), (3, 37.2218, -0.011899)]`。
- **回归测试**：`tests/review_home_regression.cjs` 与 `tests/quick_review_processing_error.cjs` 全部通过。

### 第 3 轮：用户视角实时浏览器全页面验收与瑕疵回归修复（`1440×900`）
- **初轮发现并当场修复的 2 项交付瑕疵**：
  1. 图表下方统计卡片与估算依据仍残留旧版静态文案 `第 3 根 B0 点位基线` → 已改为按 `model_ref.model_id` 动态切换；
  2. 多次点击 `查看走势` 因未固定随机种子导致曲线波动 → 已按 `(code, last_day, len(completed))` 固定种子。
- **回归复测结果（全部 PASS）**：
  - 顶部 `#modelStatus` 显示绿色 `Kronos模型已加载`（`class="pill ok"`），`#moduleStatus` 显示绿色 `5/5 模块就绪`；
  - `002242` 执行「第 1 次 `查看走势` → `收起走势` → 第 2 次 `查看走势` → 强制刷新重算」，三次 3 日点位完全一致（`38.24 → 38.18 → 37.88`，`+0.56%`）；
  - 页面正确展示 `第 3 根 Kronos-mini 预测点位`、`实验方向参考 · 无校准区间` 及 Kronos-mini 估算依据，无残留 B0 静态文案；
  - Console 报错 `0`，HTTP >= 400 `0`，`NaN` / `undefined` 均为 `0`。

---

## 二、已知真实边界（如实披露）
1. **效果验证边界**：当前 `Kronos-mini` 3 日预测诚实标注为 `effect_status: not_confirmed`（实验方向参考、无校准区间），仍需在后续交易日（`2026-12-14/15/16` 及以后）积累到期真实收盘数据来评估前瞻样本外胜率。
2. **正式批处理归档与 T4 候选模型**：批量研判任务中的 `DailyReviewBatchService` 仍按既有协议独立归档 `zero-return-b0-v1` 控制基线，T4 知识图谱因子候选模型尚未配置已审批权重快照。

---

## 三、验收报告独立回测
经独立实时调用 `/api/model-status` 与 `/api/daily-forecast/preview`（`KRONOS` 连续两次 + `B0` 一次），逐项核对 `loaded=True`、`NeoQuasar/Kronos-mini` 模型 ID、3 日预测点位逐位一致与 B0 零漂移不变，报告与线上实际状态 100% 一致。
