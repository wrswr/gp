# 实验副本基线记录（2026-10-22）

## 隔离与安全

- 生产源：E:\lumo-trade（未修改）。
- 实验副本：E:\lumo-trade-lab-20261022。
- 源码/测试/静态配置：495个文件，8.54 MB；复制后与源SHA256一致，0处不匹配。
- 哈希清单：LAB_BASELINE_SHA256.csv。
- 排除并确认未复制：.env及凭据配置、SQLite/DB/WAL、runtime/data、虚拟环境、缓存/日志、模型权重/大文件。
- 仅复制静态配置：scoring_runtime_config.json、panel_style_weights.json、related_entities.json。
- 项目源目录无.git；本轮代码变更只能发生在此实验副本。测试环境必须把KRONOS_USER_DIR、KRONOS_SQLITE_PATH及所有KRONOS_*数据/配置/结果路径指向lab_tmp，TUSHARE_TOKEN清空。

## 现有评分/验证基线（来自R2/R4已核对报告）

- 多日正式记录：batch_analysis 89行/24代码；stock_push_scan 484行/174代码；正式资格记录没有eligible=true，资格字段有缺失。旧机会榜12行不能与正式研判可靠配对；11行有1日收益，3/5日收益为空。
- 5分钟：476个forecast snapshot（42只、2个交易日）；282个样本（22只、1个交易日）。现代固定期限概率分数分母随期限递减；现代方向命中、价格点误差、退出成交分母为0。
- 生产准确率/盈利改善：目前无可证明结论。以上只作为旧样本量及指标口径基线，不是性能验收结果。

## 本轮测试基线

- 当前尚未运行测试。先审核pytest fixture副作用；确认安全后用副本内虚拟环境/现有依赖，临时basetemp并禁用pytest cache，按串行顺序分别跑一线1和一线2的最小相关单测。
- 基线测试结果记录为首项改动前的对照；任何失败先区分既有失败与新增失败，不得用已查看历史标签调阈值。

## 资源快照

- 初始检查：CPU约6.2%；内存约13.9GB总、3.9GB空闲。
- 未查到本机7070/7071/8000/5000监听或Python项目服务进程。
- Docker CLI存在，但Linux Engine daemon不可连接。
- 测试/回测限串行；禁止全市场回测、训练或会争用运行数据库的命令。


### 串行基线测试结果（2026-10-22 00:35 Asia/Shanghai）

- `tests/test_intraday_calibrated_model.py`：13 passed（13.52s）。
- `tests/test_intraday_entry_review_validation_gate.py`：2 passed（0.27s）。
- `tests/test_intraday_regime_transfer.py`：6 passed（21.16s）。
- 合计 21 passed；逐文件串行执行，pytest 插件自动加载及 cache provider 已禁用，`KRONOS_*` 数据/结果路径均指向 `lab_tmp`，`TUSHARE_TOKEN` 为空，pytest 临时目录均在 lab。
- 这些是代码行为单测，不是股票预测准确率/策略收益结果；没有训练、采集、生产服务调用或生产库写入。

### 最小化行情/标签快照（2026-10-22）

- 生产库只通过 `mode=ro&immutable=1` 和 `PRAGMA query_only=ON` 查询；没有复制数据库文件、读取/打开 WAL、写库或导出账户/订单/凭据。完整 SQL、字段白名单、来源 SHA256、导出文件 SHA256 与限制见 `lab_tmp/data/intraday_readonly_snapshot_20261022/EXPORT_MANIFEST.json`。
- 已导出 476 条预测快照（2026-10-19至2026-10-20、42只股票）和282条特征/标签样本；260条非空标签 JSON。标签期限键存在数：5分钟260、15分钟220、30分钟160、60分钟40；源表没有成熟/完整性状态，不能据此确认成熟标签分母。
- 路径范围更正（依据组领导随后提供的只读聚合盘点；本实验未重新连接生产库）：`E:\lumo-trade\data\lumo_data.sqlite`（430,080 bytes）的行情/日线/样本相关表为0行；此前列出的 1,081,038 条日线实际来自另一个文件 `E:\lumo-trade\runtime\data\lumo_data.sqlite`（167,907,328 bytes）。后者 `ohlcv` 为1,081,038行、2,321只代码、仅1d（2024-09-26至2026-10-21），没有5分钟 OHLCV；`market_daily` 8,566行/7只代码；`intraday_prediction_sample` 282行/22只代码（260条 `labels_json` 非空）；`intraday_forecast_snapshot` 476行/42只代码（443条 `evaluation_json` 非空，日期约2026-10-19至20）。非空 JSON 不代表标签成熟。
- 运行库 `E:\lumo-trade\runtime\data\lumo_data.sqlite` 的 `sync_log` 与 `trade_calendar` 均为0行，现有表无法确认日线源版本、交易日历谱系或相应的 PIT/完整性。因此这些行情快照只能作已查看数据的探索性复核；日线若用于3交易日技术子模型探索，也须先核验来源、复权、历史股票池/状态、交易日历和标签。不能据此训练或验证5分钟预测改进，也不能宣称1d PIT完整。
- 已将冻结模型副本放入 `lab_tmp/models/frozen_mainboard_v2.json`；artifact_id=`mainboard-calibrated-forest-v2-5402190dcf`，feature_version=`causal-endpoint-5m-v2`，evaluation_through=`2026-10-19`，SHA256 见导出清单。
- 以上日期和结果已经看过，全部标记 exploratory；不能作为盲测、不能通过其调参后宣称样本外有效，也不代表准确率提升。未来性能评估仍需要带来源可得时间的连续5分钟历史行情、点时股票资格和逐期限成熟标签，或另行建立前瞻 shadow。
