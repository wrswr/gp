# Lumo Trade 方案落地与未通过测试清单

2026-12-28 08:11（北京时间）｜dev，d32b479 加未提交工作树｜依据《修改意见和方案》第五节

**结论：尚未全部落地，不能签署整体验收。** 10 个编号均有对应实现。第 1 项完成日历核对，第 2～10 项仍有运行、数据、实验或处置事项。此前“10/10”仅表示开发覆盖。按第五节，生产研判逻辑保留，实验独立，正式验证未启动。

## 一、10 项交付对照

| 项目 | 已验证 | 仍缺什么 |
|---|---|---|
| 1 日历 | 2027 年逐日核对 365 天，243 个计划交易日。Ego 巡检显示覆盖至年底，跨假期 F08 已通过 | 本项定向范围内无已知失败 |
| 2 正式账本 | 区分有效信号日和落盘日，仅闸门后准入进入正式结算。结算、顺延、跨轮隔离有工程测试 | 规则池、版本、配置哈希、备份和新日期尚未冻结。未注册、无首日实盘验收，不能计入 45 日 |
| 3 成交额 | 正式配置固定 1.50 万亿，页面参数隔离 | 页面显示 1.235 万亿但完整性为 partial。缺完整日对账和相对水位独立对照，暂不切换 |
| 4 免登录与安全 | 本机单用户免登录及历史读取经 Ego 操作，远程令牌边界有路由测试 | 未做手机真实远程验收。旧提交 04d4c2d 有疑似服务密钥，未确认已轮换 |
| 5 五支柱 | 辅助版删重复动量、低迷期对称收缩。生产版 720 个同输入窗口与基线一致 | 未完成历史权重回归重新定标、独立样本效果验证 |
| 6 催化 | 辅助预测剥离催化，温度设为 0，配置缺失与认证失败可区分 | 未取得成功的在线模型响应，未验实际催化数据与重复扫描一致性 |
| 7 六因子 | 双侧 BH 校正 216 个值独立复算相符，实验去共线 | 未验证独立样本扣成本超额收益 |
| 8 复盘 | ±1.5% 震荡带、纯方向与双基线已实现 | 601012 成熟 0/3，002269 有效配对 0/15。无可用命中率结论 |
| 9 排雷 | 实验分层、180 天公告、质押和减持表及适配已实现 | 质押、减持缺授权和真实覆盖证据。中间价格档只有工程用例，未核实漏检率 |
| 10 资讯门槛 | 实验去掉五条硬否决，保留前复权、财务及流动性要求 | 未在独立样本比较准入集合、超额收益和漏检率 |

## 二、测试结果

本次重跑两个历史模块，**62 项中 47 通过、15 失败**。原日线模块的收集错误已拆解为 6 个明确的依赖失败，不能再加算一个错误。此前另有 416 项 Python 定向通过、5 组 Node 通过，本次没有重跑这部分或整个仓库。下表列出本次所有失败。

| 模块 | 通过 | 失败 | 失败原因与影响 |
|---|---:|---:|---|
| test_scoring_health_service.py | 17 | 7 + 2 | 6 项找不到 prepare_direction_history，1 项找不到 directional_forecast，旧方向历史契约未验证。另 2 项预期年化 -22.37、-64.21，实际均为空。现行计算至少要求 20 个可评估报告日及 30 个样本，需按现行规则补足正例并保留不足时返回空的检查 |
| test_daily_forecast_service.py | 30 | 6 | 缺独立校验模块 lab_tmp.p3_integration_20261027.b1_oracle，无法验证 B0/B1 价格、漂移和区间。应按 [迁移清单](../research/c6/C6_DEV_MERGE_LOG_20261105.md) 恢复原件并校验摘要 |

15 项均为未通过，不能据此认定有 15 个生产缺陷。旧方向接口需核对退役范围，不能为了跑绿恢复旧模型或降低统计门槛。

### 失败用例逐条索引

| 序号 | 用例 | 本次失败点 |
|---:|---|---|
| 1 | `test_direction_history_uses_only_current_research_universe` | prepare_direction_history 缺失 |
| 2 | `test_rolling_annualized_chains_report_days_geometrically` | 年化值为空 |
| 3 | `test_rolling_annualized_weights_days_by_evaluable_count` | 年化值为空 |
| 4 | `test_directional_forecast_preserves_baseline_without_contract_identity` | prepare_direction_history 缺失 |
| 5 | `test_directional_forecast_uses_only_exact_score_identity_and_reports_denominator` | prepare_direction_history 缺失 |
| 6 | `test_directional_forecast_does_not_reach_peer_threshold_with_other_contract_rows` | prepare_direction_history 缺失 |
| 7 | `test_directional_forecast_labels_v4_qfq_research_history_when_stock_samples_are_insufficient` | prepare_direction_history 缺失 |
| 8 | `test_directional_forecast_fails_closed_when_history_identity_columns_are_missing` | directional_forecast 缺失 |
| 9 | `test_directional_forecast_fails_closed_when_current_identity_is_missing` | prepare_direction_history 缺失 |
| 10 | `test_f01_b0_is_three_horizon_zero_return_baseline_with_no_interval` | 独立对照模块缺失 |
| 11 | `test_f02_b1_three_horizons_match_independent_template_math_oracle[11]` | 独立对照模块缺失 |
| 12 | `test_f02_b1_three_horizons_match_independent_template_math_oracle[21]` | 独立对照模块缺失 |
| 13 | `test_f02_b1_three_horizons_match_independent_template_math_oracle[61]` | 独立对照模块缺失 |
| 14 | `test_f03_drift_is_clipped_and_range_volatility_only_changes_band[1]` | 独立对照模块缺失 |
| 15 | `test_f03_drift_is_clipped_and_range_volatility_only_changes_band[-1]` | 独立对照模块缺失 |

[本次 62 项复跑原始日志](../../runtime/temp/ego-local-1227-r2/recheck0810.log)

## 三、真实业务验收尚未通过

1. **服务和定时自动采集**。08:11 检查 7070、17071 均未监听，Docker 引擎无法连接。未证明原服务正在处理数据。隔离实例关闭自动归档，生产调度并发、重启恢复到自动落盘的完整流程仍需复验。
2. **自选批次**。此前 Ego 任务 119e3d73f11d 用时 898.43 秒，36 只评分、前复权 36/36、证券身份 0/36，正式准入 0。12 月 25 日当日最后一批 53 条 ST 状态均未知，代码格式匹配已修，缺修复后的新交易日回执。另两份跨日回执超时。36 份预测线与三日样本已保存，盘后综合仍待处理 36。
3. **价格和标签**。重合 724 条中 17 条四价不一致，成交量均差 100 倍，单位与复权口径未证实。125 份快照没有整份标明前复权，资讯时点均未回填。不能拿旧快照替代最新失败批次，也不能直接用跨锚点绝对价回填成熟标签。

## 四、复验顺序

先核对数据授权、身份与单位，取得新交易日同批回执。再用 Ego 验证自动采集、手动触发、刷新恢复、综合归档和成熟标签，并逐一核对库内记录。独立处理上述 15 个用例。完成独立对照后再决定冻结范围，按第五节重新预注册，禁止把迭代期样本倒填为正式样本。

[逐项验收与历史清单](Lumo_Trade_方案逐项验收_2026-12-28.md) · [Ego 操作及任务证据](Lumo_Trade_Ego_逐项复核_2026-12-27.md) · [待注册冻结说明](Lumo_Trade_正式验证冻结说明_待注册.md)

