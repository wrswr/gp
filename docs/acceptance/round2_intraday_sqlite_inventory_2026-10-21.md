# R2：SQLite 5分钟样本可用性只读盘点

- 盘点日：2026-10-21（Asia/Shanghai）
- 执行边界：只读打开 SQLite 与读取本地 manifest/review；未调用项目数据库连接函数，未运行测试、回测、训练或重评分；没有行情网络请求、采集、容器操作、数据库写入或代码修改。
- 输出范围：只呈现聚合计数，不列个股代码或名称。

## 结论

相对 [R1 首轮报告](round1_intraday_data_readiness_2026-10-21.md)，本轮补充了本地 SQLite 实际行数、版本与目标配对计数。数据库里确有跨两日的冻结快照和一批现代模型概率评分；现代快照 5/15/30/60 分钟的所有已保存目标均与记录的实际目标时刻配对成功，没有已记录的 actual_bar_missing。可是数据不能代表全市场，也不能证明模型方向预测率：现代模型方向输出和方向命中分母都是 0；现代价格点估计和价格误差分母也都是 0。现有 Brier 和区间覆盖仅能从已保存概率快照读取。

最重要的 R2 新证据：

1. Compose 配置的数据库目标映射到 E:\lumo-trade\runtime\data\lumo_data.sqlite；该库有 476 条快照、282 条预测样本。开发默认候选 E:\lumo-trade\data\lumo_data.sqlite 对这两张表各为 0 行，不能把两个库混算。
2. DB 有 42 个快照股票、2 个交易日；样本仅覆盖 22 个股票、1 个交易日。样本的 horizon 标签为 260/220/160/40 条，但无标签行没有状态字段，不能将“未填标签”解释成“已成熟但行情缺失”。
3. 2026-10-19 manifest 的本轮快照数 180，DB 同日快照行数 216；2026-10-20 分别为 260 和 260。快照表没有采集 run_id/source 字段，第二天数字相等也不能证明每行都由 manifest 所列进程产生。
4. 表结构及已保存 JSON 没有逐 bar source、available_at、received_at、输入/目标行情哈希或模型工件哈希。不能还原当时实际可见的行情版本。
5. 10-20 现代模型逐 horizon 的已存评分分母是 260/220/160/40，且每个分母都具有 exact target 配对、Brier 与区间覆盖结果；没有方向命中率或价格 MAE。对应的已有 review 汇总值抄录于下表，本轮没有重算或从标签重新评分。

## 数据库身份与只读快照

| 候选库 | 文件元信息 | Compose/代码定位 | immutable 只读盘点 |
|---|---|---|---|
| E:\lumo-trade\runtime\data\lumo_data.sqlite | 167,907,328 bytes；主库 mtime 2026-10-21 10:30:16；同名 WAL 为 0 bytes，SHM 为 32,768 bytes。 | compose.yaml:10-36 将 KRONOS_SQLITE_PATH 设为容器内 /data/user/data/lumo_data.sqlite，并将 ./runtime 挂载为 /data/user；因此配置目标对应本机 runtime\data 文件。intraday-monitor 也使用相同路径设置。 | 使用 SQLite URI mode=ro&immutable=1 盘点。此连接读取主库文件，不应用 WAL；当时 WAL 为 0 bytes。主库内有本报告所列快照和样本记录。 |
| E:\lumo-trade\data\lumo_data.sqlite | 430,080 bytes；mtime 2026-10-20 23:41:10；WAL 为 0 bytes。 | data_store/connection.py:37-80 在无 KRONOS_SQLITE_PATH / KRONOS_DATA_DIR 时使用相对 data/lumo_data.sqlite；这是开发运行目录根下的默认候选。 | 相同 immutable 只读方式检查，两张目标表均为 0 行。 |

Compose 的声明能确定“Compose 配置应使用哪个文件”，但本报告不据此证明某个正在运行的实例在盘点时确实使用该文件；本地记录本身没有进程来源标签。以上分别列库是为了避免把开发默认库和 Compose 挂载库混成一份样本。

数据库主文件的 mtime 是 10:30:16，DB 记录最大 trade_date 是 2026-10-20；它不是 10-21 的采集证据。WAL 为 0 bytes 表示这次 immutable 盘点没有可见 WAL 数据；若未来检查时 WAL 非空，immutable 结果应明确标为主库快照，而不能当成包含未 checkpoint WAL 的最新活动状态。

## 只读查询口径

未调用 data_store.connection.get_conn()（该函数会创建连接、启用 WAL 并尝试 schema migration）。通过 Python sqlite3 以 URI mode=ro&immutable=1 打开各文件；用 sqlite_master/PRAGMA table_info 确认表和字段，仅盘点：

- 对 intraday_forecast_snapshot 与 intraday_prediction_sample 统计行数、distinct code/trade_date、日期 min/max、model_version 频数、各数据库列非空数。
- 对 JSON 列只解析到内存，并输出 horizon、status、target_at、已存指标键的计数。现代快照的 exact-pair 口径为：评估 status == scored，且 actual_at 与预测 JSON 的 target_at 去掉时区格式差异后前 19 个本地时间字符相等；没有调用 review_day，也没有重算收益或预测指标。
- 标签计数只表示 labels_json 中该 horizon 键存在且值非空；键缺失仅称为“未标记/未填”，不推断成熟失败。
- 对 manifest 仅读 selected/requested 数、状态、起止、last_poll_at、snapshot_count、last_errors 数；对既有 review 仅抄录全样本表的已写汇总值，不扫描或输出个股明细。

## SQLite 总体计数

| 表 | 行数 | 股票数 | 日期数/范围 | model_version | 关键列非空 |
|---|---:|---:|---|---|---|
| intraday_forecast_snapshot | 476 | 42 | 2 日：2026-10-19 至 2026-10-20 | five-minute-drift-v4：216；mainboard-calibrated-forest-v2-5402190dcf：260 | id、trade_date、code、anchor_bar_at、as_of、anchor_price、direction、predictions_json、model_version、created_at 均 476/476；evaluation_json、evaluated_at 均 443/476（93.07%）。 |
| intraday_prediction_sample | 282 | 22 | 1 日：2026-10-20 | causal-endpoint-5m-v2：282 | id、trade_date、code、anchor_bar_at、anchor_price、features_json、model_version、created_at 均 282/282；labels_json、labeled_at 均 260/282（92.20%）。 |

R1 提及的 2026-10-20 monitor manifest 记录 20 只选股与 260 个快照。DB 同日恰有 260 个现代模型快照，但 schema 不存 run_id/source，故只能说计数相符，不能逐行证明来源。样本表有 22 只股票，比 manifest selected_count 多 2 只；缺少采样来源字段，不能断言两只差异的来源。

## 按预测版本与 horizon 的已存状态

| 预测版本 / horizon | 预测行 | 固定 target_at | 已存 scored | exact target 配对 | actual_bar_missing | 已存方向命中布尔值 | Brier / 价格误差 / 区间覆盖值 |
|---|---:|---:|---:|---:|---:|---:|---|
| 现代校准模型 +5 | 260 | 260 | 260 | 260 | 0 | 0 | 260 / 0 / 260 |
| 现代校准模型 +15 | 220 | 220 | 220 | 220 | 0 | 0 | 220 / 0 / 220 |
| 现代校准模型 +30 | 160 | 160 | 160 | 160 | 0 | 0 | 160 / 0 / 160 |
| 现代校准模型 +60 | 40 | 40 | 40 | 40 | 0 | 0 | 40 / 0 / 40 |
| legacy drift v4 +15 | 216 | 不存于预测 JSON（评分使用固定 session slot） | 140 | 不适用此 target_at 核对 | 0 | 140 | 0 / 140 / 0 |
| legacy drift v4 +30 | 216 | 不存于预测 JSON（评分使用固定 session slot） | 80 | 不适用此 target_at 核对 | 0 | 80 | 0 / 80 / 0 |
| legacy drift v4 +60 | 216 | 不存于预测 JSON（评分使用固定 session slot） | 0 | 不适用此 target_at 核对 | 0 | 0 | 0 / 0 / 0 |

legacy v4 的 10-19 行另有 +15 的 40 个 outside_same_day_session、3 个 direction_unconfirmed、33 个没有 horizon evaluation；+30 对应 100、3、33；+60 对应 180、3、33。legacy 行没有概率字段，不能与现代概率指标混为一个版本。DB 没有 actual_bar_missing 状态记录，不代表历史采集过程没有漏数；它只说明这些已保存评估 JSON 中没有该状态。

现代模型方向 up/down 输出数为各 horizon 0，stored direction_hit 布尔值也为 0。因此现代方向命中率分母为 0，不能计算。该结果与已有 2026-10-20 review 写明的方向样本为 0 一致。

## 预测样本标签成熟状态

样本表共 282 条，均为 2026-10-20 的 causal-endpoint-5m-v2。按 JSON 中非空 horizon 标签键计数：

| horizon | 已填标签 | 标签键未填/空 | 解释边界 |
|---|---:|---:|---|
| +5 | 260 | 22 | 22 不等于已成熟但失败；无 per-horizon label_status。 |
| +15 | 220 | 62 | 可能包含目标尚未成熟、收盘后目标无效或未采到，无法仅由此字段拆分。 |
| +30 | 160 | 122 | 同上。 |
| +60 | 40 | 242 | 同上。 |

labels_json 和 labeled_at 同为 260/282 非空，labeled_at 覆盖 2026-10-20 14:35:22 至 15:00:30。没有每个 horizon 的 target_at、成熟/缺失原因或目标 bar provenance 字段；故本表能支持“已填标签数”，不能支持成熟样本缺失率。

## 指标可用性及有效分母

- **现代方向命中率：不可计算。** 各 horizon 的现代方向输出数、direction_hit 布尔数均为 0；分母 0。
- **现代概率 Brier：可读取已存结果。** 分母依次为 260、220、160、40；既有 2026-10-20 review 中已存汇总为 0.62418、0.65077、0.64628、0.58913。本轮只核对单条 Brier 字段计数，没有从标签重新计算；本轮也未生成可靠性分箱或校准曲线。
- **现代价格点误差/MAE：不可计算。** point_available 的价格输出行与 absolute_error_pp 字段数均为 0。
- **现代 80% 区间覆盖：可读取已存结果。** 已存 interval_80_hit 分母依次为 260、220、160、40；既有 review 汇总为 80.77%、75.00%、66.88%、65.00%。本轮没有重算覆盖率。
- **legacy drift v4 方向 hit 与价格误差：已有逐条布尔/误差字段。** +15 分钟可读 140 条 direction_hit 和 140 条 absolute_error_pp；+30 分钟分别 80 条；+60 分钟没有已评分行。本轮未合并 legacy 与现代模型，也未重算其命中率或 MAE。
- **数据代表性：不支持全市场结论。** 两个独立快照日，现代校准模型仅一个交易日、20 只股票、最多 260 个重叠锚点；同股同日锚点相关，不能把 260 行当 260 个独立交易样本。样本表为一个交易日、22 只股票，且运行源没有持久化。指标留档可读不等于未见样本外验收。

## Manifest 与现有 review 对照

| 日期 | manifest 状态 | selected/requested | 运行区间 | manifest snapshot_count | DB 当日快照行 | manifest errors | 对应 review |
|---|---|---:|---|---:|---:|---:|---|
| 2026-10-19 | finished | 20/20 | 14:22:10–15:03:10 | 180 | 216 | 0 | runtime/results/intraday_monitor_20261019_review.md；legacy 收盘复盘。 |
| 2026-10-20 | finished | 20/20 | 13:56:03–15:03:19 | 260 | 260 | 0 | runtime/results/intraday_monitor_20261020_review.md；现代概率 review：+5/+15/+30/+60 已评分 260/220/160/40，方向分母 0。 |

本地结果目录仅找到 2026-10-19 与 2026-10-20 两份 monitor manifest/review，没有 2026-10-21 manifest。2026-10-19 的 manifest_count 比 DB 同日行少 36。2026-10-20 两者相等。manifest 的计数是当轮所选股票范围内的快照计数，DB 是按 trade_date 的持久记录；快照表没有 run_id、source 或 collector_id，因此不能从相等数字推断所有 DB 行来自该轮监控。DB 的 22/42 distinct code 也只说明本地记录覆盖范围，不代表候选池或市场全体。

## 相对 R1 的新增证据、阻塞与解除条件

**新增证据**

1. R1 的代码发现落到了实际数据量上：Compose 配置对应的 runtime 库包含 10-19 legacy 216 条、10-20 modern 260 条快照和 10-20 样本 282 条；开发默认库在目标表中为零。
2. 现代冻结快照的 5/15/30/60 分钟预测都能在已存结果中与精确 target_at 配对，没有已记录的目标 bar 缺失；方向和价格点输出门控仍关闭，因此相应准确率/MAE 分母为零。
3. 2026-10-19 manifest 数 180 与 DB 日期总数 216 不同；2026-10-20 数字相同，但缺少 run/source 列，不能据此完成逐行归因。
4. 样本标签缺失没有分 horizon 状态，故目前不能把未填标签分成“尚未成熟”与“成熟但缺数据”。
5. 数据库记录确实未保存来源、bar 首次可用/收到时间、数据哈希和模型文件哈希。

**最小解除条件**

- 在数据库/清单新增稳定的 run_id、collector/source 和逐条输入行情 provenance，以便将 manifest 与 DB 快照逐行对账；保留采集名单和失败分母。
- 对每个 horizon 保存固定 target_at、label_status（pending/scored/matured_missing/outside_session 等）、实际目标 bar 的首次被采版本与来源哈希；不能用空 label 当成一个含义不明的失败类别。
- 对 modern 方向头取得正的获准输出分母后，再按成熟标签计算方向命中；在此之前命中率应显示“不可计算”，不要填 0%。
- 价格点模型获准且 point_available 行非零后，才可报告 MAE；Brier 与区间覆盖应继续只按其各自有值的相同行分母汇总，不能用概率分数代替方向或收益验收。
- 将 Compose runtime 数据库与 dev 默认库的运行身份保留在验收元数据中。若要证明某次运行的实际数据库，需运行时环境/进程证据；本轮未检查或启停服务。

## 限制

这是 SQLite 文件的 immutable 主库快照和本地 JSON/Markdown 运行记录盘点。实际行值没有写出，标签没有重算，K 线没有再抓取。由于 immutable 不合并 WAL，若 WAL 将来非空，本方法读到的主库可能落后于活动连接；本轮 runtime WAL 为 0 bytes。所有 metric 汇总都沿用已有 review 文件的已存数字，本轮只核对相应记录数、target pairing 与分母字段。

