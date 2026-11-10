# R6 盘中数据闸门报告

审计日期：2026-10-22（Asia/Shanghai）  
裁定：**`not_evaluable` / NO-GO；不运行 B0/B1 效果比较。**

## 裁定摘要

现有材料不能证明 R6 候选 H1 所需的开盘六根 5 分钟 K 线，在决策时刻前已收完并收到，也不能给目标标签划出经核验的成熟分母。应用代码把 Sina / efinance 5 分钟记录标记成 `end`，但这只是应用层赋值；当前供应商文件、历史预测快照和隔离 BaoStock 探针均没有足以证明该时钟语义、逐行可得时间与完整性的证据。

当前模型快照与标签样本可以按 `trade_date + code + anchor_bar_at` 一对一对齐，且每个已存期限的目标时间与已存实际时间一致。这只证明现有行之间的机械对齐，不能把 `scored` 或非空 `labels_json` 视为确认性成熟标签。两张表里的同名 `model_version` 含义不同，报告保留两个版本并分别核对，没有将其当作连接键。

SQLite 的现有行情汇总只有日线；隔离 BaoStock 探针只有 4 只证券、3 个日期，且与当前 20 只预测证券没有代码重合。当前预测锚点只有 2026-10-20 13:55–14:55，没有 H1 要求的 10:00 开盘窗口。快照和探针都是已查看的历史资料，不能当成盲测。**当前 H1 确认性可用样本为 0 行、0 只证券、0 个交易日。**

本轮只读取 `E:\lumo-trade-lab-20261022` 中已有报告、代码和隔离快照；没有请求行情 API、没有连接或读取生产数据库、没有修改代码/生产模型/协议/既有结果，也没有运行预测、回测、测试或效果指标。

本轮按已修订的 [R6 H1 规格](r6_intraday_h1_spec_2026-10-22.md)核对：决策锚点固定为每日 10:00，输入为 09:35–10:00 六根 bar 的六维 OHLC 开收盘路径；唯一目标是同一连续时段 10:00→10:05 的严格墙钟下一 bar close 分类。该规格明确要求每根输入 bar 的 end、首次可得与系统 receipt 均不晚于 10:00，并要求目标来源完整水位覆盖 10:05。下文“有六行”只代表文件中出现这些时间标签，不代表这些条件已满足。

## 统计与配对方法说明

审计记录：首轮统计脚本在集合差异汇总处因对 `dict` 使用集合减法而触发 `TypeError`，因此那次没有产出可靠汇总。修正后才重算。本轮跨表配对**不使用 `model_version` 作为共同连接键**：

- [intraday_calibrated_model.py](../../analysis/intraday_calibrated_model.py#L23) 定义预测模型 `VERSION = mainboard-calibrated-forest-v2` 和特征管线 `FEATURE_VERSION = causal-endpoint-5m-v2`。
- [intraday_prediction_service.py](../../webui/services/intraday_prediction_service.py#L22) 将样本表的 `_MODEL_VERSION` 设为 `FEATURE_VERSION`；样本插入时把它写入 `intraday_prediction_sample.model_version`。
- 预测快照由 [intraday_forecast_journal.py](../../webui/services/intraday_forecast_journal.py#L26) 写入，其 `model_version` 来自预测模型/快照身份。

因此两个字段名相同，但分别标识特征管线和预测模型。配对键使用 `trade_date, code, Asia/Shanghai 规范化后的 anchor_bar_at`；另外分别核验预测快照版本和样本特征版本。结果为：当前模型快照 260 个键全部与样本一对一对应，重复键 0；260 条样本版本均为 `causal-endpoint-5m-v2`。所有可用期限共 680 个 `target_at` 与已存 `actual_at` 一致；680 个非空样本标签与快照 `actual_change_pct` 在 0.0001 个百分点容差内一致。**这些核对不证明来源可得性或成熟度。**

## 数据范围与确定分母

| 资料 | 精确范围 | 可确认内容 | 不可确认内容 |
|---|---|---|---|
| 只读快照包 [EXPORT_MANIFEST.json](../../lab_tmp/data/intraday_readonly_snapshot_20261022/EXPORT_MANIFEST.json) | forecast 476 行；SHA-256 `51ee5640a92c0876577a2b5c2806e0573fe14f68d00928beefd0f6bc5e0e5a08` | `five-minute-drift-v4` 为 2026-10-19 的 216 行 / 22 只；当前 `mainboard-calibrated-forest-v2` 为 2026-10-20 的 260 行 / 20 只 | 两组都标为 `unknown_not_persisted`；没有可确认的逐期限成熟状态 |
| 预测样本 JSONL | 282 行；SHA-256 `6cdd6440f1da11bc409ab9128370754b359a2cb58ce015a0dd096d7b4b062b96` | 全部日期为 2026-10-20；260 行有非空标签 JSON，22 行无标签 JSON；标签键 5/15/30/60 分钟分别为 260/220/160/40 | 282 行 `label_maturity=unknown_not_persisted`；22 行为何无标签未知；导出没有逐期限 `label_status_json`、来源、接收时间或完整水位 |
| 当前模型配对快照 | 260 行 / 20 只；日期仅 2026-10-20；每只证券 13 个锚点；锚点 13:55–14:55；`as_of` 13:56:45–14:55:10 | 快照字段含模型预测的 horizon、`target_at` 与本地 `as_of`；预测样本同键一对一 | 预测记录不覆盖 H1 的 10:00 决策点；`as_of` 是本地快照时间，不能替代供应商首次可得或逐 bar 接收时间 |
| SQLite 行情频率摘要（仅看导出 manifest） | 1,081,038 行、2,321 只证券、2024-09-26 至 2026-10-21，频率 `1d` | 现有摘要仅含日线 | 当前库内没有导出的 5 分钟 OHLCV；不能用日线重建开盘六根 bar |
| 隔离 BaoStock 探针 | `sample_5m_unadjusted.csv` 576 行 / 4 只 / 2026-10-19、20、21；CSV SHA-256 `6ba96369e2ccf8bb2dfe04ffe165c55d83200f87d23b73e80ed54ef40cd29372` | 每只证券每天各有 48 行；按文件顺序筛出的 09:35、09:40、09:45、09:50、09:55、10:00 共 12 个证券-日组合 / 72 行 | 只有在未证实的“时间标签为区间结束”假设下，才能把它解释为六根已收 bar；无逐行 receipt、首次可得、修订链或完整水位，且使用权/训练权未确认 |

当前预测证券代码（20 只）：`000529, 002078, 002491, 002551, 002662, 002714, 002730, 002735, 600113, 600339, 600576, 600628, 600757, 601118, 603222, 603325, 603501, 603863, 605009, 605580`。BaoStock 探针代码为 `000001, 000858, 600000, 600519`；规范化前缀后的交集为 **0**。

当前快照的评价 JSON 把可用期限记为 `scored`：5/15/30/60 分钟分别 260/220/160/40 行。评价包并未导出逐期限 `confirmatory_admission` 或成熟状态，预测样本也没有 `label_status_json`；故这些数只代表存储了结果，不是确认性成熟分母。非空 `labeled_at` 的 260 行也只代表系统写过标签，不证明当时来源已完整或目标 bar 未被修订。

## 适配器、时间戳和标签语义

### 应用适配器链路

[core.py](../../webui/core.py#L4203) 的 `_intraday_review_payload` 先请求 `STOCK_KLINE_SERVICE.get_payload(..., period='5m')`，再把 records、来源和 `received_at` 交给 `collect_and_label`。它仅在 payload 的 `bar_timestamp_convention == 'end'` 且复盘状态通过时允许新预测。

[kline_service.py](../../webui/services/kline_service.py#L165) 的 `parse_sina_klines` 把响应的 `day` / `date` 原样作为 bar 的 `date`；[get_payload](../../webui/services/kline_service.py#L446) 优先返回 Sina cache，失败时试 efinance，再考虑 stale Sina cache 和本地 fallback。Sina、efinance 与 stale Sina 的 5 分钟分支都由本地代码设置 `bar_timestamp_convention='end'`。这段代码没有从每条原始 bar 读取 `bar_start_at`、`bar_end_at`、provider `available_at` 或版本字段。因此 `end` 是应用断言，不能单独证明供应商的区间边界或历史首次可得时间。

[intraday_data_provenance.py](../../webui/services/intraday_data_provenance.py#L9) 当前 `TRUSTED_COMPLETENESS_SOURCES` 为空、`TRUSTED_BAR_TIMESTAMP_BASIS` 为空。该模块的确认准入还要求受信来源/时间基准、forecast receipt origin、目标 bar receipt、完整水位和声明目标时钟；未满足时保留拒绝原因，不从 `as_of` 补造来源时间。

当前快照导出 SQL 白名单见 [EXPORT_MANIFEST.json](../../lab_tmp/data/intraday_readonly_snapshot_20261022/EXPORT_MANIFEST.json)：forecast 和 sample 两表都没有导出 `data_source`、bar 时间基准、`received_at`、receipt origin、input hash、`complete_through_at`、`completeness_evidence` 或逐期限成熟状态。导出的 `as_of` / `created_at` 是本地预测/记录时间，不能证明在该时间点输入 bar 已由供应商发布并被本系统收到。实际历史行究竟来自 Sina、efinance、缓存还是本地 fallback，无法从这份快照确定。

BaoStock 探针属于另一个来源，不可替代上述适配器证据。[R4 时钟映射报告](baostock_5m_actual_clock_mapping_r4_2026-10-22.md) 已裁定其 `time` 是开始还是结束标签仍为 `UNKNOWN`；文件只有 `date,time,code,OHLCV,amount,adjustflag` 等 10 列。manifest 的包级时间、调用成功和文件 SHA-256 不能恢复逐行历史可见时间、修订状态或缺 bar 原因。该探针也不与当前预测证券重合。

### 目标时钟和标签键

[intraday_calibrated_model.py](../../analysis/intraday_calibrated_model.py#L36) 的 `target_at(anchor, horizon)` 按 A 股交易时段槽位前进 `horizon / 5` 个位置。`labels_json[h]` 在 [intraday_prediction_service.py](../../webui/services/intraday_prediction_service.py#L157) 中由目标槽位 close 相对 anchor price 计算百分比变化。它是下一交易槽位标签，不是严格墙钟分钟差；例如午休前 11:30 的 +5 目标按槽位是 13:05。若 H1 决策锚点为 10:00，其应用目标槽位是 10:05，但只有在六根输入 bar 的边界和 receipt 均经证实后，才可称为“六根已收并已收到”。

现有 forecast JSON 的 `predictions_json[h].target_at` 与样本 JSON 的 `labels_json[h]` 使用同一日期/证券/锚点/期限对应；数据导出中标签对象没有保存各期限 `target_at` 或成熟状态，只保存数值。虽然已存快照的 `target_at` 与 `evaluation_json[h].actual_at` 机械一致，仍缺原始实际 bar 的来源与可得证据。

## 已查看历史数据

快照 manifest 将导出用途标记为 exploratory historical replay、not blind OOS；行记录也标为 `historical_prediction_already_viewed_exploratory`。现有复核材料记载 2026-10-20 的结果已查看，只有一个交易日，同一证券在日内重复产生相关预测。R4 时钟映射报告已经检查过 BaoStock 的 4 证券 × 3 日探针。因此这些历史文件只能作为数据结构/对齐诊断，不能称为盲测、未查看测试集或独立样本外通过。

## 数据闸门与唯一缺失输入

**H1 闸门未通过。** 现有证据下：确认性样本数 0；日期数 0；证券数 0。原因是目标窗口没有同池的开盘六根 bar 与 10:00 决策/10:05 目标配对，而且来源时钟、首次可得、逐行接收、目标成熟和完整性水位均不可核验。

**唯一需要补的输入：** 一份获准用于本地研究的、按历史时点沪深主板总体生成的 point-in-time 数据包。它须同时给出每个交易日的完整证券 roster/资格状态及排除原因；每根 5 分钟 bar 的固定供应商与版本、明确 start/end 语义、逐行首次可得时间、系统 receipt、修订/替代关系和可审计完整水位；并按冻结的 `trade_date/code/anchor_at/target_definition/target_at/label_version` 提供对应目标 bar、成熟状态与缺失原因。对 H1，六根输入 bar 的 end 与 receipt 均须不晚于 10:00，目标为之后 10:05 close，目标来源完整水位须覆盖 10:05。当前日线摘要、未授权小探针、应用刷新时间、特征值或其他代理变量均不能替代这一输入。

在取得并审核该数据包前，按 R6 预注册停止 H1 表现比较；不训练/调参，不运行 B0/B1，不把旧样本分数解释为预测提升。下一步只可制定不伪造历史 receipt 的前瞻数据留痕方案。

## 可复核来源

- R6 单候选预注册：[r6_intraday_single_candidate_prereg_2026-10-22.md](r6_intraday_single_candidate_prereg_2026-10-22.md)
- 隔离快照清单：[EXPORT_MANIFEST.json](../../lab_tmp/data/intraday_readonly_snapshot_20261022/EXPORT_MANIFEST.json)
- BaoStock 探针清单/原始样本：[manifest.json](../../lab_tmp/data/baostock_probe_20261022/manifest.json)、[sample_5m_unadjusted.csv](../../lab_tmp/data/baostock_probe_20261022/sample_5m_unadjusted.csv)
- BaoStock 时钟边界既有审计：[baostock_5m_actual_clock_mapping_r4_2026-10-22.md](baostock_5m_actual_clock_mapping_r4_2026-10-22.md)
- 既有快照复核：[intraday_snapshot_operational_review_2026-10-22.md](intraday_snapshot_operational_review_2026-10-22.md)
- 标签来源/成熟状态字段问题：[hour2_intraday_audit_patch_2026-10-22.md](hour2_intraday_audit_patch_2026-10-22.md)

