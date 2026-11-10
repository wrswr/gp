# 2026-10-22 A 股当日预测评估：数据覆盖审计

日期：2026-10-22（Asia/Shanghai）  
结论：**NOT EVALUABLE；没有可用于今日评估的盘前预测记录。**  
范围：只读检查 E:\lumo-trade-lab-20261022 隔离实验副本。没有访问生产目录/数据库，没有下载行情，没有重建或生成预测，没有查看并重算今日预测结果，没有训练、调参或启动回测。

## 评估资格与冻结结果

预先定义的候选范围为：在 2026-10-22 当日沪深 A 股可交易股票中，存在模型在 09:30（Asia/Shanghai）开盘前写入的预测记录，且记录可识别预测期限、模型版本、生成时间和输入快照。预测目标还必须有当日对应期限的已成熟、可核验行情标签。

在隔离副本中，导出的预测快照日期只有 2026-10-19 和 2026-10-20；今日 2026-10-22 的预测记录数为 **0**。所以：

- 当日合格预测候选数：**0**
- 按种子 20261022-Lumo-200 抽取的样本数：**0**（没有总体，未调用随机抽样）
- 今日成熟预测标签：**0**
- 方向命中率、方向覆盖/弃权率、概率校准、有效分母及多数类/不变基线比较：**均未计算**
- 本次不构成预测效果测试，也不对模型好坏作当日结论

## 隔离包中实际可见的覆盖

| 文件 | 实际记录 | 日期/模型 | 与今日评估的关系 |
|---|---:|---|---|
| intraday_forecast_snapshot.jsonl | 476 条 | 2026-10-19：216 条，five-minute-drift-v4；2026-10-20：260 条，mainboard-calibrated-forest-v2-5402190dcf | 没有 2026-10-22 记录；旧记录均早于今日且不能当作今日预测 |
| intraday_prediction_sample.jsonl | 282 条 | 仅 2026-10-20，causal-endpoint-5m-v2 | 今日预测样本为 0；所有记录的 maturity 字段在导出清单里标为 unknown_not_persisted |
| 5 分钟 OHLCV | 0 条 | 导出清单仅有日线汇总，最后日期为 2026-10-21 | 没有今日 5m 行情或今日逐期限成熟标签；不能从收盘后行情回算盘前预测 |
| 冻结模型 | 1 个工件 | mainboard-calibrated-forest-v2；evaluation_through=2026-10-19 | 仅模型文件不构成当日盘前预测日志，也不能代替当日已落盘的输入/输出快照 |

现有导出包本身标注为探索性历史回放，旧窗口已被查看。清单还说明没有逐行 source-side available_at 或期限成熟状态；不能把 JSON 中非空的旧标签当成当日合格标签。

## 缺失项与解除条件

1. **预测记录缺失**：没有 2026-10-22 09:30 前逐股票落盘的预测。需要保存交易日、股票代码、预测期限、as_of、created_at、输出概率/方向、模型与特征版本、模型工件 hash，以及特征输入快照 hash。
2. **可交易股票池缺失**：实验包没有今日盘前沪深 A 股点时证券池及逐只停牌、ST、上市状态和板块资格，无法独立复核当日“可交易资格”。
3. **今日标签/行情缺失**：隔离导出没有 2026-10-22 的 5 分钟行情，数据最大日期为 2026-10-21；无数据源授权证明、源时间戳、接收时间或完整性水位，不能确认任何今日标签成熟。
4. **确认集状态**：现有 2026-10-19/20 记录之前已被查看且 mature 状态未知，不能拿来替代今日样本或制造盲测。

解除条件是：在开盘前由现有逻辑写入盘前预测和输入/模型 hash；随后将获准使用的今日行情与点时证券池只读放入隔离 lab，按预登记期限补齐完整标签成熟账本。下一次评估必须先冻结可用候选总体和样本，再读标签评分。

## 命令、进程、耗时与哈希

本次没有运行预测器或回测器。成功的元数据读取命令为单个 PowerShell 进程，仅读取上述 JSONL 的交易日、模型版本、生成时间并汇总行数；未输出或分析任何方向/概率命中结果：

- Read-only command: Get-Content intraday_forecast_snapshot.jsonl and intraday_prediction_sample.jsonl; convert each JSON line with ConvertFrom-Json -InputObject; group only by trade_date and model_version; report count and min/max created_at.
- JSONL metadata parse time: 0.502 seconds.
- PowerShell process for this parse: 1; Python/model/evaluation subprocesses: 0; worker pool/parallel model jobs: 0.
- TUSHARE_TOKEN was not read or used; KRONOS runtime was not invoked; no external market-data request occurred.
- A first metadata parse attempt omitted the ConvertFrom-Json InputObject parameter and emitted parsing errors; it wrote no files or analysis output. The corrected metadata-only read above succeeded. No model process was launched during either attempt.

Input SHA-256:

| 隔离文件 | SHA-256 |
|---|---|
| EXPORT_MANIFEST.json | 25DD64AB0432B1B5191F70ED19ED46D3B68E4B025881CF55C22284E83CB33469 |
| intraday_forecast_snapshot.jsonl | 51EE5640A92C0876577A2B5C2806E0573FE14F68D00928BEEFD0F6BC5E0E5A08 |
| intraday_prediction_sample.jsonl | 6CDD6440F1DA11BC409AB9128370754B359A2CB58CE015A0DD096D7B4B062B96 |
| frozen_mainboard_v2.json | 348ED327DB6315352A776772B8A6D8B6CD3B3AA8290F8DB99C37DC15DEF30856 |

---
**最终状态：今日有效候选为空；未进行随机抽样或评分。由于不存在盘前预测记录和今日成熟标签，不能用今日收盘数据伪装成预测结果。**
