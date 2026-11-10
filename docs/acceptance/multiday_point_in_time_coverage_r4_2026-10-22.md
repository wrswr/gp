# R4/10：历史全池 decision roster 点时覆盖可行性

日期：2026-10-22  
范围：只读对照 R1 规格、BaoStock 隔离样本包及生产快照字段目录。仅判断现有材料能否支持历史全池 decision roster；不评估收益、模型或预测质量。未运行回测/测试，未写数据库，未读取生产数据库，也未修改生产代码、冻结协议或既有结果。

## 结论

**现有材料不足以构造可辩护的历史全池 decision roster；当前全市场 PIT roster 应判为不可行 / UNKNOWN。**

BaoStock 样本证明了少量历史行情、日线状态字段和证券基本资料接口能返回数据，但实际保存的是四只当前上市证券的窄样本、两个日期的四证券状态行，以及五条退市元数据例子。它没有证明逐交易日的全市场成员覆盖、历史退市与风险状态的 as-known 时间、或状态修订历史完整。生产快照字段目录记录的是已产生预测/样本的证券；它无法枚举当时未入选、被过滤或没有预测记录的证券。

因此，不能从当前推荐/预测表、当前证券列表或五条退市样例反推历史分母。符合 R1 的后续数据包必须带有按决策时点冻结的完整 roster、有效时间和来源版本/哈希；覆盖不足时应保留 UNKNOWN 并标记 incomplete/non_evaluable。

## 证据目录与样本范围

| 证据 | 观测字段、数量与日期 | 来源、可复核标识 | 对 PIT roster 的含义 |
|---|---|---|---|
| R1 ledger 规格 | 设计文档；没有历史证券行或行情样本。规定 roster 覆盖、预期/观测数量、来源版本/哈希、水位、逐证券状态及 first_available_at。 | docs/acceptance/multiday_ledger_r1_spec_2026-10-22.md，SHA-256 95eb9774be3e401717daff8d6da9ebbb14aecec7438a47e567090b6de697ec5b。文档标记为设计交付、未实施。 | 定义了合格数据应具备什么，不是现存数据或完整性证明。 |
| BaoStock manifest | 四只样本证券；日线 2021-01-01 至 2026-10-21，不复权；5 分钟 2026-10-19、20、21，不复权。全市场证券基本资料请求返回 9,018 条元数据，但仅保留五条近期退市沪市主板例子。历史全池接口只在 2021-12-31、2026-10-21 两天调用；manifest 记载的匹配样本数各为 4。 | lab_tmp/data/baostock_probe_20261022/manifest.json，SHA-256 583e24d442ed5a548313ca507adb27c4eb019bfce39582a19ee08b84eca96cf。来源为 BaoStock 公共历史行情 API；客户端版本有记录，但服务端历史版本/修订号未记录。 | API 连通和字段探测成功不等于完整历史全池已保存。两次调用都只留下四只样本匹配行，不能据此核验每日覆盖。 |
| 证券基本资料样本 | 4 行；字段 code、code_name、ipoDate、outDate、type、status。四只样本当前 status=1，outDate 为空；IPO 日期范围 1991-04-03 至 2001-08-27。 | sample_stock_basic.csv；SHA-256 3a9db04c19bf4d4f110fcfff62a045f340dcb446c9bff11c06761990aa135003；204 bytes。 | 样本证券存在上市日期字段，但不是全市场历史点时主表；当前 status/outDate 是否为可追溯的 as-known 版本 UNKNOWN。 |
| 两日状态样本 | 8 行：4 只证券 × 2021-12-31、2026-10-21。字段 code、tradeStatus、code_name、as_of_day；四只证券在两日均为正常交易状态 1。 | sample_historical_universe_status.csv；SHA-256 d90b22b6228e9ffa54bd95d29e7d17a92676ae2640433f631c420cb44f7082cf；331 bytes。 | 仅覆盖两个日期、四只当前上市样本证券，不能建立逐日完整状态区间。as_of_day 不证明状态首次可得时间或历史修订记录。 |
| 退市元数据例子 | 5 行，字段 code、code_name、ipoDate、outDate、type、status；五例为沪市主板退市证券，status=0 且 outDate 非空。未带退市前后逐日行情/成分行。 | delisted_metadata_sample.csv；SHA-256 f715b6ae276eeb83ba9e601cc54b94a5608de12154f4244c61d84d93fc4546cf；285 bytes。 | 能说明接口返回少量带退市日期的元数据；样例无法证明退市证券历史覆盖完整或退市前后逐日资格可重建。 |
| 日线样本 | 5,612 行：4 只证券各 1,403 行，2021-01-04 至 2026-10-21。字段包括 date、code、OHLC、preclose、volume、amount、adjustflag、turn、tradestatus、pctChg、isST，另有本地样本板块标记。未观察到 isST=1 或 tradestatus=0。 | sample_daily_unadjusted.csv；SHA-256 10440b2561739df07bebe4540f377ae841b61863123f0f826114826aef0267a9；745,489 bytes。R1 审计记录 5/5 CSV hash 与 manifest 一致。 | 日线样本有 ST/停牌类字段，但这四只股票的样本不覆盖这些状态；它不能证明全市场所有证券在所有历史日状态完整。adjustflag=3 为不复权。 |
| 5 分钟样本 | 576 行：4 只证券 × 3 日期 × 48 根，日期为 2026-10-19、20、21。字段 date、time、code、OHLC、volume、amount、adjustflag；不含 isST、tradestatus 或 preclose。 | sample_5m_unadjusted.csv；SHA-256 6ba96369e2ccf8bb2dfe04ffe165c55d83200f87d23b73e80ed54ef40cd29372；55,384 bytes。 | 与全池 roster、历史资格状态和公司行动覆盖无直接证明关系；不复权分钟价格不能自行补足公司行动历史。 |
| 生产快照 schema | intraday_forecast_snapshot 与 intraday_prediction_sample 按 trade_date、code、anchor_bar_at、model_version 保存预测/样本，包含 as_of、方向/概率、特征/标签 JSON 和 created/evaluated/labeled 时间。字段定义没有全池 snapshot ID/hash、未选证券、排除/未知行或历史证券状态有效区间。 | data_store/schema.py，SHA-256 79802826b755f5f26e716f08ce17dce327136f5d9a351da35a1709df552df1d0；表定义约第 730–768 行。这里只查看 schema，不连接数据库。 | 预测表的键从已产生的证券行出发；没有 roster 关联和完整池分母，不能枚举无预测记录的证券。 |
| 已有隔离快照审阅 | 只读导出共 476 条，其中新版模型 260 条、20 只股票、仅 2026-10-20；旧版 2026-10-19 分开。导出 SQL 未包括逐行来源/哈希、成熟度、水位/完整性证据；label_maturity 标为 unknown_not_persisted。 | docs/acceptance/intraday_snapshot_operational_review_2026-10-22.md，SHA-256 0f1d3ba6ee37c3ca2b83157f16d1ff9165f2ac29e7f0ca27f252f27cb65f9f27。数据是现有只读导出，不是本轮数据库查询。 | 476 条是被预测样本，不是当日全证券名册；不能据此补全未被预测、未被采样或因资格门被排除的证券。 |

## 关键维度判定

| 维度 | 现有证据 | 判定 |
|---|---|---|
| 逐日全市场证券名册 | 只有四只证券在两个日期的状态样本；manifest 对全市场接口只记下四条匹配样本行，未保存逐日全量 roster 和 expected/observed 对账。 | **不满足。**全市场逐日覆盖、漏失率及水位 UNKNOWN。 |
| 退市证券及退市前后成员资格 | 仅五条证券基本资料元数据例子；没有对应退市前、退市日、退市后的历史成员状态序列。 | **不满足。**退市证券历史行情/成员状态完整性 UNKNOWN；现有样本有幸存者偏差风险。 |
| 风险警示 / ST 点时状态 | 样本日线有 isST 字段，但四只样本未出现 isST=1；5 分钟表没有 isST。没有全市场逐日状态来源覆盖证明或来源发布时间。 | **不满足。**风险警示生效区间、首次可知时间、标签回填/修订情况 UNKNOWN。 |
| 上市日期与历史资格 | 四只样本及五条退市样例含 ipoDate；但没有完整的历史证券主表版本、池定义版本或证券资格有效区间。 | **仅存在样本字段，不足以判定 PIT 资格。**全市场上市/摘牌日期与 as-known 时间 UNKNOWN。 |
| 停牌、复牌与可交易状态 | 四只样本日线含 tradestatus，样本没有停牌行；两日 universe 状态均为正常交易。 | **不满足。**全市场停复牌时间、状态来源及成交可执行性覆盖 UNKNOWN。 |
| 复权与公司行动 | 样本日线和 5 分钟数据均为 adjustflag=3（不复权）；现有 manifest/CSV 未提供逐事件分红、拆并股、配股等公司行动版本/哈希。 | **不满足。**历史复权因子、按决策时点可得的公司行动以及目标总回报口径 UNKNOWN。不能用不复权样本声称公司行动已处理。 |
| 来源版本、可得时间与不可变快照 | manifest 提供本地抓取 manifest 和 CSV 哈希；没有逐行 first_available_at、服务端数据版本、修订号或 as-published 快照。字段文档指向 GitHub master，固定 commit 未捕获。 | **不满足。**数据在决策时是否已经可得、历史修订能否回放 UNKNOWN。CSV hash 只证明本地文件字节稳定，不证明历史发布时间。 |
| 生产快照完整性 | schema 保存已预测证券的 anchor/as_of/模型字段；既有导出没有完整性水位和成熟证据，且仅一日、20 只新版预测证券。 | **不满足。**预测快照不能替代完整研究池 roster。 |

## UNKNOWN 清单

1. 每个决策时点的研究池定义、全市场预期行数、实际观测行数及源覆盖水位。
2. 所有上市、退市、风险警示、停牌/复牌、板块/交易资格变更的有效区间，以及这些状态的 first_available_at、版本和历史修订记录。
3. stock_basic 的 status、ipoDate、outDate 是当前查询状态还是不可变的历史 as-known 值；服务端能否提供完整退市证券历史档案。
4. 每日 roster 是否包含后来退市、暂停上市、风险警示、上市未满资格期或当时不在研究池中的证券，并能解释每个 in/out/unknown 状态。
5. 除不复权行情外，公司行动事件、历史因子、分红/拆并股/配股处理、版本及其决策时可得时间；以及预测目标使用价格回报还是含现金分配的总回报。
6. 逐记录行情/证券主表来源可得时间、服务端版本、修订号、完整性水位及不可变的 as-published 快照。
7. BaoStock 服务端数据长期保存、历史快照、研究训练和派生结果使用权的书面许可。现有来源审计记载该许可尚未确认；这是数据使用闸门，不能由客户端 BSD 许可替代。

## 后续进入可行性的最低资料条件

要重新评估全池历史 roster，至少需先取得并冻结：

1. 覆盖明确日期范围与市场范围的逐交易日证券主表/研究池全名单，含退市证券，并附 expected/observed 计数、缺口原因、同步水位、provider/version、原始包哈希和许可范围。
2. 证券身份、交易所、上市/退市日期、风险警示/停复牌/板块资格的 PIT 状态事件，含有效区间与首次可得时间；无法确认的记录保留 UNKNOWN。
3. 可复算的公司行动及复权/总回报口径和版本哈希；与价格样本按目标定义关联，禁止用当前复权序列冒充历史决策时版本。
4. 将每个 decision_id 与完整 roster 快照、候选/排除/未知记录关联；任何缺源或覆盖不足的日期标 incomplete/non_evaluable，而非从预测表补样本。

以上是可行性门槛，不是回测要求。本报告没有计算预测指标或收益，也没有把任何历史区间称为盲测。

## 复核来源

- R1 多日全池账本规格：docs/acceptance/multiday_ledger_r1_spec_2026-10-22.md，尤其是全池字段、roster 来源、完整性和未知分母条款。
- BaoStock 样本来源审计：docs/acceptance/baostock_sample_source_audit_2026-10-22.md，尤其是 CSV 计数/hash、退市/ST/停牌未验证项、服务端版本及许可边界。
- BaoStock 原始隔离样本：lab_tmp/data/baostock_probe_20261022/ 下的 manifest.json 与五份 CSV；本轮再次以只读导入计数并重算 SHA-256，五份 CSV 均与 manifest 一致。
- 快照字段目录：data_store/schema.py；已有只读导出审阅：docs/acceptance/intraday_snapshot_operational_review_2026-10-22.md。没有查询生产数据库。
