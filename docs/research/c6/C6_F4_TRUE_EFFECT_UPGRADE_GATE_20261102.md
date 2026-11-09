# C6 F4 升级为真实预测效果结论 — 执行目标与证据门

**状态：目标已定义；真实效果结论未启动/未确认。** 当前 Qlib/P3 回放只作探索性基线，不替代同期保存的 Lumo 预测。

## 目标

在完全隔离的研究环境，用当时确实可获得的信息重建每个预测决策点，并将同期归档的 Lumo 预测与成熟的点时标签逐条对应；对所有请求证券和期限保留可解释分母，产出可复核的真实前瞻效果结论。结论可以是正向、无足够证据或负向；不得预设模型一定有效。

## 开跑前必须齐备的证据

1. **同期预测快照**：每条含稳定 forecast/run ID、证券、预测目标版本、预测值/方向、horizon、决策 cutoff、锚点日/价、生成时间、模型/特征版本、输入和源码哈希。快照必须是在 cutoff 当时归档，不能用今天的服务重算历史值代替。
2. **点时股票池**：每个 cutoff 的候选全集、当时纳入/排除成员与原因、来源版本、查询/接收时间及哈希；包含后来退市证券，不使用当前成分回填历史。
3. **行情和公司行动**：从被授权来源取得 raw 或明确调整后的 OHLCV、停复牌/退市状态、分红拆并股等公司行动记录、来源接收时间、修订标识；冻结价格口径和调整定义哈希。盘后价只允许在其实际接收后用于展示，不能倒灌至更早 cutoff 的输入。
4. **交易日历与标签**：权威/可审计的交易日历版本；按 C[t+h]/C[t]-1 明确生成 1/2/3 个交易日标签，逐条保存目标日期、标签成熟时间、来源完整至时间及缺失/歧义状态。
5. **可用时间与使用权**：每个特征的来源、发布/接收时间，证明 cutoff 后信息没有进入输入；数据使用与本地研究许可记录。授权或来源不可核验时停止该数据集验收。

每个源数据对象和每次转换都要有内容哈希及转换代码版本。不得将来源哈希本身当作来源真实性证明。

## 预注册确认设计（建议冻结值）

- **确认期**：连续至少 252 个交易所交易日，按时间顺序、在看见确认结果前冻结开始/结束日、交易日历和样本规则；标签成熟日期必须晚于期末对应 horizon。若只能提供较短历史，报告实际长度并维持 `not_confirmed`，不缩短门槛后宣称全年稳健。
- **期限**：1、2、3 个交易日同时评估。主要汇总先按交易日计算横截面 Rank IC，再对交易日求均值；不得将证券日观测误当独立时间样本。
- **样本**：优先使用每个 cutoff 全部可审计 PIT 候选成员。资源受限时，只可在完整 PIT 股票池上按预注册种子分层抽样至少 100 只/日，并保存总体大小、抽样概率和未抽样数量；不得用已经预测过的 22 只/历史 cohort 冒充随机样本。
- **分区与泄漏控制**：训练、调参/校准、最终确认严格按时间排序；确认区间在代码/特征/阈值/指标冻结后才解封。相邻集合之间按最大 3 日 horizon purge/embargo，并将被 purge 行保留在请求分母中。
- **基线**：至少包括预先冻结的零收益/零分数基线，以及同期可重建且版本固定的简单 Lumo 基线；同一行、同一标签、同一有效分母比较。缺失行不可静默丢弃或计为正确。
- **指标**：预注册主要指标为逐日横截面 Rank IC 的均值；辅指标为方向相对当日横截面均值命中率、原始收益单位 MAE/RMSE 和覆盖率。预测区间尚未校准，故不把覆盖率/校准作为已可用产品指标，也不把 z-score 误差说成收益误差。
- **不确定性**：以交易日为重采样单元做不少于 10,000 次配对 cluster bootstrap；多个 horizon 的确认性检验使用 Holm 校正，报告每个 horizon 的置信区间、效应量和原始/校正 p 值。保留随机种子、完整重采样设置和未四舍五入数值。

## 结论规则

- **证据充分、效果正向**：以上数据/授权/PIT/快照/完整分母门全部通过；预注册主要指标相对基线的校正后 95% 区间下界大于 0；原始收益 MAE/RMSE 不触发预注册劣化护栏；结果在完整确认期可复现。结论仅适用于冻结模型、数据源、市场和期限。
- **证据充分但效果未证实/负向**：完整性门通过但主要效应区间覆盖 0 或点估计为负，明确报告“未证实”或“负向”，不声称有效。
- **证据不足**：任何 PIT、数据许可、预测快照、日历、公司行动、可用时间、成熟标签或分母核验失败，状态为 `not_confirmed`，不计算产品准确率结论。

## 当前外部待提供材料

- 被授权使用的历史 PIT 候选/成员/排除数据及其来源说明。
- 至少覆盖计划确认期的历史价格、交易日历、公司行动、停复牌/退市和修订/接收时间数据。
- 对应期间同期归档的 Lumo 预测快照（如不存在，不能重建成“同期预测”；只能把研究模型回放另立为回测）。
- 数据使用/研究授权文件或上游许可证明。

缺以上材料时可继续做本地解析器/合同和 UI 测试，但不能升级 F4 真实预测效果结论。本目标不含订单、量化买卖、组合执行或生产数据采集。

## 2026-11-03 statistical implementation addendum

`research/c6_f4_confirmatory_statistics.py` now implements the paired date-cluster Rank IC inference portion of the above design: exact same-date candidate/baseline pairing, bounded-memory percentile bootstrap (minimum 10,000 replicates), one-sided centered-bootstrap p-values, and Holm step-down correction across horizons. Missing paired dates and fewer than 252 sessions suppress inferential outputs. Its output remains exploratory and always reports `effect_status=not_confirmed` / `acceptance_status=not_accepted`.

The helper does not authenticate daily values, establish that supplied dates are actual exchange sessions, score forecast rows, or integrate source/PIT/rights gates. The data and 252-session prospective evidence requirements above remain open; this code increment alone is not an F4 acceptance.

### Linux protected signer policy — 2026-11-03

The CLI no longer accepts a signer fingerprint from the same command that supplies a signed schedule. On Linux, it reads `/etc/lumo/c6/preregistration-trust-policy.json`, and fails closed unless the policy and every parent directory are root-owned, non-symlink, and not group/world writable. The canonical policy binds signer key SHA-256, `f4_preregistration` purpose, and a UTC validity interval. Windows fails closed because ACL ownership is not implemented. Reports hash the trust policy while preserving `organization_authorization_verified=false`.

This verifies local policy membership only. It does not prove an independent trusted signing time: the schedule timestamp and forecast `generated_at` remain unauthenticated metadata, so reports explicitly set `trusted_timestamp_verified=false` and `archive_forecast_times_authenticated=false`. A separately operated timestamp service or immutable pre-forecast audit record is still required before treating the schedule as formal prospective confirmation. Real market-source/PIT/license evidence and the 252-session gate remain open.

The helper is now called by `research/c6_f5_archive_evaluator.py` when the CLI receives a requested-slot schedule. It builds date-level Spearman Rank IC only from complete, mature, same-target-date cross-sections with at least 10 unique securities, then applies the fixed three-horizon inference gate. Missing dates/rows or fewer than 252 requested sessions keep inference suppressed. This remains a caller-declared exploratory archive path, not authenticated preregistration or source/PIT/rights verification; `effect_status` remains `not_confirmed`.

### Signed preregistration integration — 2026-11-03

The archive CLI also supports a signed canonical preregistration manifest via `--requested-slots-signature`, `--requested-slots-public-key`, and `--requested-slots-key-sha256`. It binds requested slots and a timezone-aware preregistration timestamp, verifies Ed25519, checks the supplied signer pin, and rejects any observed forecast generated at/before the preregistration time. The fingerprint must come from an independent frozen trust policy; a pin supplied by the same untrusted caller does not establish organizational authorization. If no archive forecasts exist, the signed schedule is recorded as waiting for the first forecast. Market-source/PIT/license proof and the 252-session confirmation remain separate mandatory gates.
