# P3 三日预测后端与不可变留档任务卡

日期2026-10-27。依据整合方案§6/§8及P3四方源码核对。P1/P2 ACCEPTED且冻结；当前只P3。P4页面/API编排、P5研究及后包不提前实现。工作根唯一隔离working，生产只读，无网络/真实模型/采集/部署/迁移。

## 1. 唯一目标与逐项顺序

完成后端可直接调用的B0/B1三期限快照及daily-forecast-v1独立JSONL留档。分P3a纯服务、P3b仓储两个连续检查点；P3a实现/固定测试与主管验收后才写P3b。两者均完成才P3整包验收。P3不改旧前端、core、robyn、W4账本或盘中journal；页面仍旧入口是明确的P4待办，不宣称用户点击已用新后端。

## 2. 单一所有权

工人1唯一业务写者：analysis/daily_forecast_service.py，P3b批准后data_store/daily_forecast_repo.py，自己的P3_IMPLEMENTATION_WORKER1_20261027.md。不能顺手抽改W4公共基础，复用其canonical/lock函数需保持原文件不变。
组长独占tests/test_daily_forecast_service.py、P3b tests/test_daily_forecast_repo.py、lab_tmp/p3_integration_20261027及P3_ACCEPTANCE_LEADER_20261027.md。唯一串行runner；先冻结新文件缺席基线和模板/P1/P2/W4/盘中保护hash，报baseline_ready后开写P3a。测试严格mock/临时本机目录，复用P2 guard/shim并限P3lab，清SSLKEYLOGFILE。
工人2只读时间/输入/目标审查；工人3只读存储/兼容审查；工人4独立oracle/用例审查。各人仅写自己的P3_REVIEW或CASE报告。主管独占卡/总台账。

## 3. P3a接口与输入门

纯DailyForecastService.predict(input_snapshot, model_ref, *, generated_at, request_id, calendar_ref=None)返回严格JSON dict。时间由调用方注入，禁止函数读钟/联网/数据库/训练。model_ref首期仅zero-return-b0-v1与legacy-drift-b1-v1；未知模型返回明确不可用。三个期限固定1/2/3累计收盘收益与价格，不是日内OHLC。输入当前记录截止由调用者冻结，拒绝提供晚于anchor_date的records，不静默裁掉未来行。

input_snapshot包含code/exchange、anchor_date、records、input_contract、origin_mode（prospective或retrospective_reconstruction）。当前收盘版本必须input_contract schema为P1、frequency=1d、hash64hex、整数record_count与records一致、last_bar与anchor一致、data_status可用、analysis_allowed=true、provisional=false；来源/复权未知不能冒称已知，首期价格可比性要求显式price_adjustment非unknown（unadjusted/qfq/hfq等需原声明，不自造）。允许历史重建模式不借display_history取得current资格：仍验证输入结构、完成日线与显式来源/复权，并标reconstruction，不要求analysis_allowed=true但保留其原值/原因，绝不变成prospective。历史输入身份可结构对账但不是当时接收记录证明。

价格和时间结构复用P1合同理念，不能仅信布尔值：升序唯一日期、有限正OHLC且L<=O/C<=H，拒绝bool/NaN/Inf和非对象行，保留记录分母及原因；不排序/丢坏行拼窗口。缺合同/锚点不匹配/日期结构错误/未完成/未来数据等返回unavailable，三期限point均null，不返回旧预测。

生成时间必须aware ISO，早于anchor时拒绝；analysis_as_of引用真实明确截止，不用generated_at倒造received_at。不凭当天是否开市阻断历史已完成锚点。不会因目标日历缺失丢掉合法数值情景：target_date=null、target_resolution=unconfirmed且原因清楚。

## 4. 冻结B0/B1

有效干净日线上的B1复现前端模板5D9FCBFCA14A6D0CFAC67791D87DC1A5AB36D8D1CC239AF917D233AF254827FC。严格输入门是外层合同，不复制旧前端坏close压缩错误；对非法输入明确拒绝，不能声称非法样本parity。
B0 h1/2/3 return=0、price=anchor，interval=null，无波动条件。
B1至少11根close；简单收益r=C[i]/C[i-1]-1，mu=(mean(last5 r)+mean(last20 r))/2；sigma_close=last最多20个r的样本std(ddof1)，drift=clip(mu,±0.5*sigma_close)。最近最多20根H/L以sqrt(mean(log(H/L)^2/(4ln2)))算sigma_range（至少5项）；sigma_band=max(sigma_close,sigma_range或0)。h点价格=anchor*exp(drift*h)，return=price/anchor-1。上下情景=anchor*exp(drift*h±sigma_band*sqrt(h))。无中途舍入，不年化；有限边界错误返回null+原因不崩。sigma_band<=0时B1整体不可用以复现旧有效域，B0不受影响。
interval结构method=legacy_uncalibrated_1sigma，nominal_coverage=null，calibration_n=0，interval_target=close_scenario_not_calibrated；不声称概率区间/同时路径覆盖。B1三点同向属旧模型性质，不强行翻转。未来独立模型接口通过horizon_results容纳异向，但本包不训练、不加C1或λ。

## 5. 目标日历与快照身份

calendar_ref由调用方注入含exchange/source/version/as_of/covered_from/covered_through/open_dates及complete=true；只在字段完整、日历aware as_of<=generated_at、日期合法唯一升序、覆盖锚点至第三个开市日且exchange匹配时确认锚后第1/2/3个开市日。缺证据保留unconfirmed，不用自然日/工作日/下一条个股K补目标。target_at只返回日期，不虚构供应商15:00水位。

返回schema_version=daily-forecast-v1、request_id、forecast_id、code/exchange、origin_mode、generated_at、analysis_as_of、data_status、reason_codes、anchor、input_ref、model_ref、target_definition_version=close-session-return-v1、horizon_results。forecast_id由request_id+输入/模型/目标合同canonical hash确定（64hex或安全前缀），相同重试generated_at不同不改身份；冻结内容须由repo返回首次生成时间，不能覆盖。输入/模型/目标合同变则新ID。身份元数据和内容hash分开说明。horizon label_state初始pending；不填假成熟结果。模型引用含公式版本/实现hash或明确未提供，不把任意名称当已验证模型。

## 6. P3b仓储合同（P3a验收后才实施）

DailyForecastRepository(root)本机持久目录，独立daily-forecast-v1命名空间。create_forecast(snapshot)、get_forecast(id)、append_status、append_label、list_events/labels。使用canonical严格JSON/SHA与既有跨进程文件锁思路，不改W4源码/净效用分。
同request_id+合同身份精确重试返回首份快照；合同变化新ID，request_id可关联多版本；同ID不同预测值冲突拒绝。generated_at重试差异可返回已有原值，不能覆盖其他字段差异。请求/流锁统一单命名空间锁顺序，验证安全ID和root内路径。初始快照用原子临时文件替换+fsync/commit标记后才可见；中断残留不得当成功、不得覆盖原证据。追加事件稳定event_id，同ID同内容去重、不同内容冲突。标签版本/替代链追加，不覆写原预测或旧标签。
成熟标签必须有匹配证券/目标日期/复权口径的正收盘及来源完成依据（date粒度source_complete_through_date>=target_date、source/version/observed_at/explicit complete=true），未知/停牌缺bar不得顺延目标或填前收盘。成熟前保持pending/unavailable并有原因。label实际收益=actual_close/anchor-1，误差与评分不写成交易收益。修订必须supersedes有效旧label、版本递增、保留旧记录；原预测/原标签/最新标签均可查询。仓储验证证据结构不冒称真实供应商验真。真实数据门外置。

## 7. 固定验收

P3a：F01独立手算B0三期限；F02固定11/21/长样本B1与冻结JS数学oracle 1e-12相对/绝对容差；F03限幅正负与range只影响带不改中心；F04样本不足/零波动/数值极端；F05输入坏行/日期/未来/合同/行数/hash/anchor拒绝；F06provisional true/unknown拒绝而休市日生成不拒绝已完成锚；F07历史重建标记与当前资格隔离；F08日历完整目标/节假日/缺证据unknown；F09三期限字段/累计目标/未舍入/严格JSON/输入不变/确定性ID；F10无校准coverage声明、无旧预测回退。
P3b：R01创建读取相同快照；R02重试返回原时间/变合同新ID/同ID内容冲突；R03路径穿越拒绝；R04线程并发幂等（不需启动子进程）；R05中断/损坏行/hash/未commit不可当成功；R06事件去重/冲突；R07成熟证据不足/日期复权冲突拒绝；R08标签成熟/修订/原记录不变；R09所有写入仅临时lab。组长在各检查点源码开写前冻结oracle和具体节点，模块基线缺失如实单列不计通过。

每个检查点：源码冻结hash→三方只读闭环→组长单runner固定测试→主管读日志验收。报告分母/命令/时长/exit/guard/hash、失败和局限。工程通过无未来准确率结论。只修改本包文件，未经验收不进入下一个检查点。

## 实现前现场更正

组长发现任务卡写前已有P3 service（90A071C0A61694F766D38E613AF69EBBF92B285F60C7581716ACF6C8187C0B12）及repo（62384D09358084D07F4A10FF8992F40E2345E7C0A545102737F2FD3430AEA871）。主管保留为未验收预置候选，保存真实before/hash，不假造模块缺席。repo立即冻结保护，P3a前不审作已完成、不运行仓储。服务与卡存在差距（候选未含旧未校准带），以冻结模板独立oracle检查和最小修复，不宣称已满足。组长可准备P3a测试，源码写者待baseline_ready再修。
P1 data_status精确枚举unavailable/invalid/available_with_gaps/available；当前收盘输入仅available且analysis_allowed=true、provisional=false，结构另验。历史重建不借门变为当前获准，但坏结构或未完成仍拒绝。
