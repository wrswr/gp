# 审查复核与第一批修复（2026-11-14）

## 独立复核
读取完整审查报告及当前源码，并只读连接实际挂载目录 runtime/data/lumo_data.sqlite。
复核原始输出：tmp/audit_recheck_20261114.json。
paper_equity_curve 查询与 quick_check 均复现 database disk image is malformed。
moneyflow_dc=0，financial_statement=48，stock_related_news=14，ohlcv=1321901。
本轮计数不等于逐字段覆盖审计，不据此宣称所有表完整。

## 已修改源码
- opportunity_scorer：去除总分层重复量化买入奖励，保留原量化分项贡献。
- 涨幅计算按行情携带日期判断是否已有对应K线，不再比较计算机当天日期。无日期且价格等于末根收盘时复用末根锚点；无日期且价格不同则多日收益返回缺失及原因。
- technical_analysis：全部固定胜率改为未验证；移除价格/成交量的伪估值项，不将剩余权重重新放大；调整量价组合和日线形态的展示名称。

## 已执行检查
AST抽取实际生产方法运行：周末同价的3/5日收益一致、带日期新行情偏移、无日期变价弃算、总分量化奖励为零；两个文件语法检查通过。
未运行完整196项测试；未部署容器；没有修复或替换运行库。

## 尚未完成与下一步
1. 损坏库：维护窗口停止写入后冷备份（含WAL），副本恢复、integrity_check及逐表行数/主键核对，再考虑替换。不得删除模拟盘表以冒充修复。
2. 日期链路：补齐上游行情交易日期，利用交易日历处理缺交易日/停牌；当前按有效K线行数计算，尚非完整交易日历方案。
3. 同源技术分项：本次仅去除确定的总分重复奖励；量化分项内部多轮计票仍需因子贡献台账和消融。指标相关不等于必然重复，不能仅凭总分变化就删权重。
4. 数据覆盖：按目标股票清单补数并记录字段/日期缺口，保留已有正式准入；不能通过降低门槛制造合格率。
5. 成熟标签与预测效果：工程修复不能替代前瞻积累；不宣称准确率改善。

工作区已有其他窗口修改，本批只编辑以上两个源码文件，没有覆盖原有未提交变更。

## 运行库数据恢复与抽样补数（2026-11-14，后续更新）

> 本节及后续的最新检查结果覆盖本文前文较早时点的数据库状态/下一步描述。

### 数据库损坏与恢复
- 实际 Docker bind mount 指向 `E:\lumo-trade\runtime`；恢复前应用与 EOD collector 均停止，未碰无关容器。
- 运行库 `runtime/data/lumo_data.sqlite` 原件 SHA-256：`3D36CC67063CBD76E22DA34AEE8BC3D8B9F71FC019B44BAB37145662CE13333B`；原件完整保留为 `runtime/data/lumo_data.sqlite.corrupt_20261114`，同哈希冷备份位于 `D:\LumoDataRecovery\20261114\lumo_data.sqlite`。没有删除原始数据。
- 对冷备份执行 SQLite `.recover --ignore-freelist`，恢复库 `PRAGMA integrity_check=ok`；然后只在候选库清理并复核，再替换运行库。恢复后运行库快照 SHA-256：`FD39460BBE3184DFBAF45A502D1D88BE75BA6DA10261BB83D21295265B63F69B`，文件 `D:\LumoDataRecovery\20261114\lumo_data.runtime_snapshot_20261114.sqlite`。运行库 `integrity_check=ok`，主容器健康，`/desktop/quick_review` 返回 HTTP 200。
- SQLite 损坏点落在 `paper_equity_curve` 页 47 及其唯一索引页 48。恢复库该表 0 行；原库保留，可再做底层取证。没有通过删掉有行数据的表来“修复”。

### 脏行情隔离
- 发现并从清洁候选/新运行库移除 7 条 OHLC 关系错误记录（均为 `002070`）：`2025-10-06`、`2026-04-14`、`04-15`、`04-16`、`04-17`、`04-20`、`04-21`。原行及数值、原因保留在 `D:\LumoDataRecovery\20261114\dirty_ohlcv_quarantine.csv`（SHA-256 `1C1E3F0EE6A0C7593B8D3C7A8438C14E1B40A3FD4387B1B504D1B9C64C4DA620`）。
- 候选库中 `invalid_ohlc=0`、`amount=0 AND volume>0` 为 0；坏 K 线没有遗留在 OHLCV 或 observation-bar 读取层。对 002070，Tushare、BaoStock、Sina 均未返回可逐日核验的替代行，所以这 7 日保持缺失，不编造/复用坏值。
- 之前 672,817 条 `amount=0 AND volume>0` 被改为 `NULL`，因为 0 不代表已知的零成交额。清洁运行库仍有 688,989 / 1,321,872 条正成交量记录的成交额未知，约 52.12%。这些值没有估算填充；需后续按股票和日期用同源原始数据补齐。

### 已补入的真实行情
- 按项目 Tushare 权限门和不复权原始契约，将 3 只关注股（600418、600460、002617）及固定随机种子 `20261114` 从本地有近期行情的 2,609 只股票池中抽取的 10 只，采集 `2026-10-16` 至 `2026-11-13` 日线。
- 10 只样本代码：000421、002873、000552、301566、600131、000009、603500、603629、300785、300388。连同 3 只关注股共 13 只、273 行，全部由 Tushare 原始日线返回；每股 21 行、成交额正数 21/21、OHLC 异常 0/21。项目 `get_daily(...allow_fetch=False)` 在恢复库中对 13 只均返回 `coverage=complete`，截至 2026-11-13。
- 数据以不可变 observation 形式追加，没有把不明复权基准的旧 canonical K 线强行覆盖。抽样结果和批次哈希记录在 `D:\LumoDataRecovery\20261114\random10_tushare_coverage.json`；原始 Tushare 600418 对照 CSV 位于同目录。
- Eastmoney 最近区间价格口径与 Sina 多数日期不一致，没有混源拼接；最终展示读取到的这 13 只日线都来自同一批 Tushare 原始记录。

### 尚缺数据与任务状态
- 规范 `ohlcv` 仍有 2,820 个代码、1,321,894 条日线；最新交易日 `2026-11-13` 只有 26 个代码有行。另已把该日 5,571 条全市场原始日线补入独立 `market_daily` 表（连原有 6 条共 5,577 条）。因此单日市场快照补齐，但全市场规范 OHLCV 历史仍不完整；EOD 采集任务状态仍是 `disabled`、`next_run_at=null`，本轮没有擅自开启周期采集。
- `daily_basic` 起初为 0 行；已按 Tushare `daily_basic(trade_date=20261113)` 权限门拉取并写入 5,571 只股票的当日估值快照（PE/PB/市值等源端缺失字段保留 NULL），仅补最新一天，不代表历史估值完整。`market_flow_daily=0`、`moneyflow_dc=0`；已尝试调用 Tushare `moneyflow_dc` 补最新日，接口抛出请求异常，未写数据，原因未归类。`financial_statement=48` 且仅 2 个代码；`stock_related_news=14` 且仅 1 个代码，14 条均无 `published_at`。资金流、广覆盖财报和带发布时间资讯仍是明确缺口。
- 本轮已修复运行库结构、隔离 7 根坏 K 线，为 13 只股票补齐最近 21 个交易日原始日线，并补入 2026-11-13 的全市场 `market_daily` 快照。全市场历史成交额、资金流、财报、带发布时间资讯仍需按目标股票范围逐项补数与来源审计；预测效果未在本轮评估。

### 文件/证据校验值
- 原损坏库及冷备份 SHA-256：`3D36CC67063CBD76E22DA34AEE8BC3D8B9F71FC019B44BAB37145662CE13333B`。
- 恢复运行库快照 SHA-256：`FD39460BBE3184DFBAF45A502D1D88BE75BA6DA10261BB83D21295265B63F69B`。
- 本轮未运行 pytest/全量回归；核验为 SQLite 完整性、行级 OHLC/金额约束、13 只项目数据服务读取覆盖和页面 HTTP/容器健康检查。




### 追加：全市场最近交易日批量补数
- 通过项目已有 `data_store.market_daily_fetch.fetch_date`，在权限门通过后按日期调用 Tushare，而非逐股请求，补抓 `20261113` 全市场日线：原有 6 行，Tushare 返回 5,571 行，upsert 后共 5,577 行；异常 OHLC/负量价校验为 0。
- 该数据落在 `market_daily` 市场快照表；没有伪称它已并入规范 `ohlcv`。因此 `ohlcv` 同日仍仅 26 个代码，点时/复权合同不明的历史 canonical 记录仍按原策略处理。
- 补数后的运行库一致性快照：`D:\LumoDataRecovery\20261114\lumo_data.runtime_snapshot_final_20261114.sqlite`，大小 921,763,840 字节，SHA-256 `C98385DF126058E60688BD16646CD3CD239466F4D1689CF50573C31F35480D0A`；`integrity_check=ok`。
- 上述全市场日线批量下载已完成；资金流、广覆盖财报和带发布时间资讯仍未补齐。本轮没有开启 EOD 定时采集：状态仍 `disabled`。



### 追加：最新估值快照及最终状态
- `daily_basic` 最新日 `2026-11-13` 从 0 行补到 5,571 行，全部 `trade_date=20261113`、代码去重，`close` 非正记录 0。源端缺失的 PE-TTM 等字段保留 NULL，不用价格推算。
- 补因子快照后的 SQLite 一致性快照：`D:\LumoDataRecovery\20261114\lumo_data.runtime_snapshot_after_factors_20261114.sqlite`，SHA-256 `F6BFDFE734E51C6862511325D5077E81F0BC23431789FBC0962741811199CD08`，大小 923,164,672 字节，`integrity_check=ok`。此为实际运行库经 SQLite backup API 的一致性副本。
- 此时 `market_daily(20261113)=5,577`、`daily_basic(20261113)=5,571`；但规范 OHLCV 最新日仍 26 只、资金流两张表仍 0 行。请勿把快照覆盖误认作 2,820 只股票的历史日线完整。

