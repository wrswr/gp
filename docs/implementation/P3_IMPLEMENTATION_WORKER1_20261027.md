# P3a 日线三期限预测服务实现记录

日期：2026-10-27（Asia/Shanghai）  
阶段：实现完成，待独立 review 与主管验收；**不是已验收版本**。  
写入范围：仅 analysis/daily_forecast_service.py 与本报告。P3b 仓储及其他源码未改。

## 实现内容

- DailyForecastService.predict(input_snapshot, model_ref, *, generated_at, request_id, calendar_ref=None) 为纯计算入口；generated_at 必须由调用方提供且带时区。没有联网、读钟、数据库、训练或持久化逻辑。
- 只接收 zero-return-b0-v1 与 legacy-drift-b1-v1。模型描述明确记录公式版本；未提供实现 SHA 时标为 implementation_hash_status=unavailable。
- 输入检查复用 P1 lumo-quant-input-v1 字段，重算与核对 P1 canonical input hash；还检查证券/交易所、复权与来源、记录数、锚日期、最后一根记录、升序唯一日期、未来行、有限正 OHLC、别名冲突和 K 线区间关系。
- prospective 必须满足 P1 analysis_allowed=true、purpose=current_review、completeness=complete、data_status=available、provisional=false。retrospective_reconstruction 不因 analysis_allowed=false 被提升为当前研判；输出保留模式和 P1 状态。
- B0 的 1/2/3 个交易时段累计收益为 0、价格为锚点收盘价、区间为空。B1 使用至少 11 根收盘价，保留前端模板的简单收益、last-5/last-20 均值、last-20 样本标准差、半倍波动限幅、Parkinson 区间波动及指数价格/情景带公式；不做中途舍入。
- B1 区间标记为 legacy_uncalibrated_1sigma，覆盖率为 null、校准样本数为 0，明确目标只是未校准收盘情景，不宣称概率区间。
- 日历完整性、交易所、来源/版本、时区水位、覆盖范围和排序均需通过验证后才解析三个开市日目标。缺少/无效日历时保留数值情景，目标日为空并标记 unconfirmed。
- 输出遵循 daily-forecast-v1，含三个 horizon、pending 标签、原因码、输入/模型/目标合同引用。forecast_id 由 request/input/model/target 身份计算，不含生成时间；独立 content_hash 覆盖实际快照内容。
- 输入/模型或数值边界失败均返回 unavailable 快照，三个期限不残留部分预测值。
- 成功及 unavailable 快照的 input_ref 均安全保留 P1 原始 data_status、reason_codes、purpose、analysis_scope；reason_codes 仅在原值为字符串数组时复制，缺失或结构异常时如实置 null，不补猜。该审计补充不改变任何准入门槛。
- unavailable forecast_id 身份包含 request、origin_mode、可用的 P1 输入/准入字段、模型、目标合同及失败原因；生成时间不入身份，同合同重试不因时间变化而换 ID。成功路径身份合同保持不变。
- 删除了原候选服务中的 persist_forecast 仓储写入口，维持 P3a 与 P3b 的阶段隔离。

## 校验状态与限制

- 未运行测试、未编译执行、未启动测试服务；遵守本阶段“唯一 runner 为组长”的约束。
- 本报告不声称旧 B1 parity 已通过数值 oracle；需由组长按 F01-F10 固定测试验收。
- 未验证任何未来准确率或收益。模型公式和 ±1σ 情景带是历史前端逻辑迁移，不代表校准预测。
- retrospective_reconstruction 输出仅表示历史结构重建，不证明数据当时已可得。

## 冻结哈希

| 文件 | SHA-256 |
|---|---|
| analysis/daily_forecast_service.py | 89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F |
| data_store/daily_forecast_repo.py（仅核对，未修改） | 62384D09358084D07F4A10FF8992F40E2345E7C0A545102737F2FD3430AEA871 |
