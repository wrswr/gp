# 2026-12-15 P0 资格、解禁与预测标签整改记录

## 范围与约束

本批处理 P0-2/P0-3 正式推荐准入和证据门禁，完成解禁快照读取/盘后任务预检的离线接线，并修正 B0/B1/Kronos 页面区分。仅使用隔离测试和只读运行数据核对；没有启动采集、外呼 AI、写生产库、重启或部署。

## 已完成改动

### 1. 单股观察与正式推荐隔离

`webui/services/stock_push_service.py` 的准入规则版本升为 `kg-p0-t4-cross-sectional-admission-v2`。正式准入现在要求同一排名合同同时给出股票池、日期、模型版本、排名版本、候选证券代码、有效成员数、成员代码清单及由这些字段计算的 cohort SHA-256。排名成员至少两只，当前证券必须在清单中，成员不可重复，成员数量必须与 `eligible_count` 和 `effective_count` 一致；排名日期必须与冻结 QFQ 日期相同，模型标识必须与候选模型一致。仅有百分位或 `single_stock_exempt` 不再能通过。

单股查询仍可生成和显示本地研判。没有有效同池排名时 admission 返回 `single_review_observation`，标注“单股研判观察 · 无有效同池排名，不进入推荐”；`promote_assessed` 不会把它写入正式推荐位或待处理列表。已存推荐位和待处理项仍按当前准入重新核验。旧策略版本或配置下保存的通过数不再当成现行通过数，页面榜单回退为按当前有效名单计数。

目标日非 ST 身份现在是独立必需证据：证券代码、目标日、`verified_non_st`、来源、来源合同、证据 SHA-256 和时区明确的接收时间都必须匹配本轮截止。工作区未发现生产结果组装器实际传入这组身份材料，因此当前真实历史批次会被明确挡在正式推荐外，需后续接通目标日身份快照生产者；不能把代码范围判断冒充 PIT 身份证据。

### 2. 风险严重程度与证据有效性分开

`analysis/short_term_data_driven_engine.py` 的四个必需排雷项（短线热度、流动性、解禁、财务）增加独立 `evidence_status`。有数据支撑的普通风险 `warn` 保留为有效提醒，不会仅因 `warn` 被一律拦截；缺失/无效证据则即使风险状态只是 `warn`，也不能通过正式资格。低流动性、已核验的大额解禁、ST 仍按原有硬拦截处理，没有调整原阈值。

准入同时检查必需项目是否齐全、重复、未知、状态值无效、说明为空，以及 `blocked` 汇总和逐项 `block` 是否矛盾。缺任何一项、列表为空或旧记录没有证据状态时均 fail closed；不会因此中止页面上的其他风险观察。

### 3. 解禁历史时点与盘后接线

`data_store/unlock_schedule_repo.py` 统一以精确 `as_of_date` 和 `observation_cutoff_at` 本地只读解禁记录，拒绝接收时间晚于冻结点、旧格式无分页清单、来源/身份/哈希不符或比例单位没有证据的记录；最近一笔与全未来排期最大单笔分别输出。短线 2% 红线、既有 10% 提示和高级分析既有 60 日窗口保留在各自原范围。

盘后调度现有入口加入解禁适配器预检和结果记录。但当前权限注册表没有 Eastmoney `unlock_schedule` 数据集授权，也没有 `FREE_RATIO` 的来源单位合同，因此预检返回阻断，供应商请求数为 0；本次没有尝试采集，也没有改正常 EOD 任务权限。

### 4. 页面模型标签

`webui/static/lumo_c6_daily_forecast.js` 现在按服务端返回模型 ID 分开展示：B0 是零漂移控制点位基线（不判断涨跌）；B1 是趋势漂移研究对照（不表示已验证方向或优于 B0）；Kronos 是本地研究模型预览（未归档、未正式准入）。B0/B1 快照即使经服务端归档，文案也只称“快照已归档、效果未确认”，不暗示模型已校准或预测有效。

## 验收证据

### 自动化回归

执行：

```powershell
E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest -q --tb=short `
  tests/test_review_admission.py tests/test_review_evidence.py `
  tests/test_short_term_data_driven_engine.py tests/test_unlock_schedule_repo.py `
  tests/test_mine_sweeper.py tests/test_eod_scheduler_persistence.py
node tests/test_c6_daily_forecast_ui.cjs
```

结果：**79 passed，34 subtests passed**；C6 UI 返回 `C6_DAILY_FORECAST_UI_OK scenarios=12`。测试覆盖：缺同池排名时单股观察、单成员伪排名、日期/模型/证券身份不匹配、人数与成员清单不一致、无效 cohort 摘要、身份缺失或晚到、逐项缺失关键风险证据、有依据的普通预警、空/重复/未知红线、旧榜单计数重新核验、解禁无权限时零供应商请求及既有解禁时点回归、B0/B1/Kronos 显示区分。

### 只读旧批次核对

只读查询 `runtime/data/webui_jobs.sqlite` 的任务 `10249af1edac`：任务已完成、51 个唯一代码。将其旧结果交给当前工作区准入函数重核，**51/51 均不具备正式资格，正式通过 0**。主要失败原因：51 只均无目标日身份材料；51 只均无正式 KG 候选方向/冻结样本外晋升；51 只均无带完整成员清单的同池排名；旧红线项目均无 `evidence_status`。600460 另有短线热度硬拦截；600576 的旧版财务/解禁提醒缺证据完整性标志。旧任务数据未被改写。

只读检查也确认本地 `runtime/data/lumo_data.sqlite` 中仅见 600460 一条旧解禁快照（`as_of_date=2026-12-04`，`received_at=2026-12-04T22:12:44+00:00`）。按其声明的 12/04 冻结点读取会因接收晚于截止而拒绝；后续截止读取仍因旧格式无分页/单位证据合同而拒绝。旧记录保持不变。

## 未完成 / 未验收

1. 当前仓库没有找到正式横截面 rank 生产器；实现的是严格消费/拦截合同，不是排名生产。故真实批次 0 个正式通过是预期的 fail closed，不能据此宣称正式推荐链已经具备可通过样本。
2. 当前结果组装没有提供满足截止时点合同的 PIT 非 ST 身份证据；需接通可信目标日证券身份来源，并在隔离环境验收，再考虑任何线上启用。
3. 解禁数据因授权和比例单位合同缺失仍未采集。补全权限/单位证据前不会请求上游。
4. 没有启动服务做浏览器在线验收；没有重建或部署。上述 UI 验收仅为静态脚本测试。
5. 之前较宽的多目录回归组曾有 9 个与本批准入/解禁无关的基线失败（模板符号、来源优先级预期、预测快照 hash、HTTP 状态码、overlay 和启动 mock）。本次没有重跑全套，也没有把这些失败算成本批通过。

## 本批变更文件

- `webui/services/stock_push_service.py`
- `analysis/short_term_data_driven_engine.py`
- `data_store/unlock_schedule_repo.py`
- `analysis/mine_sweeper.py`
- `analysis/advanced_analysis.py`
- `webui/core.py`
- `webui/robyn_app.py`
- `scripts/eod_collector_scheduler.py`
- `webui/static/lumo_c6_daily_forecast.js`
- `tests/test_review_admission.py`
- `tests/test_review_evidence.py`
- `tests/test_short_term_data_driven_engine.py`
- `tests/test_unlock_schedule_repo.py`
- `tests/test_mine_sweeper.py`
- `tests/test_eod_scheduler_persistence.py`
- `tests/test_c6_daily_forecast_ui.cjs`
