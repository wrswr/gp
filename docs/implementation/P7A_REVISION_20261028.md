# P7-A 精确修订单（待主管授权）

日期：2026-10-28（Asia/Shanghai）  
适用冻结卡：`docs/implementation/P7_TASK_CARD_20261028.md` SHA-256 `44B492B77F662E85C09BEDE802AAF1571495C5D0D6CEB7A6E9985B246645E380`  
当前待修复冻结文件（唯一写者 W1）：

- `research/interval_calibrator.py` SHA-256 `F51C073100367A172F9399EFE9220D821AAD3207DCFE16CB8B34C0EB82F189D8`
- `research/mapie_interval_adapter.py` SHA-256 `86E82F726568D8919AFD28305629A66F1033626A9708698989F35412EE78B791`

只读审查者 W3 的审查结论：P1 一项，P2 四项。此修订单只允许 W1 修改上述两文件；不得改冻结任务卡、测试/runner、`webui/robyn_app.py`、模板、任何其它路径。当前没有测试授权；修完须报告新哈希并停止写入，等待复审。

## 必须修复的问题

### P1：残差成熟时间与预测时间需要形成可验证顺序

当前对 `label_state=mature` / `target_resolution=confirmed` 的信任不足。对每条用于校准的残差，要求存在可解析、有时区的 prediction creation/as-of、目标区间/目标交易日结束时刻、实际目标/标签收到时刻及校准 cutoff；必须断言 `prediction_as_of < target_close_or_resolution_time <= label_received_at <= calibration_as_of`。目标未到期、时间缺失、顺序矛盾或预测快照创建晚于目标，均不得进入 calibrated 样本，归入预先固定的 `rejected` 或 `immature` 原因子类并保留请求分母。禁止仅凭调用方 maturity 字符串准入。

### P2：状态和样本身份

1. 缺 `interval_spec` 时返回 `uncalibrated_missing_interval_spec`；现有残差不能因规格缺失被计成样本 `missing`，并保留独立 requested/status 分母。
2. `target_date` 晚于 calibration as-of 时应能到达明确的 `immature` 或卡中指定未来目标拒绝状态，不能被更早的窗口检查吞掉并错误落为普通 `rejected`；重排校验并固定互斥终态映射。
3. `current interval` 基线只有在 prediction ID、证券代码/交易所、期限、centerline version、目标和单位均与本次请求绑定一致时才标为 available；其余归为 `missing_current_interval_baseline` 或 `rejected_mismatched_current_interval_baseline`。
4. 精确锁版本但 MAPIE API 未冻结/不可用时，按主卡§5统一状态 `blocked_mapie_dependency_unavailable`；保留可机器识别的具体原因字段，不能发明不在冻结枚举中的顶层状态。

## 复核/停止条件

W1 修复后提交两个目标文件的新 SHA-256、逐项说明和静态变更清单，并停止写入。W2/W3/W4中非该文件所有者对新 SHA 做只读复核。若 P1/P2 未关闭，不冻结 P7-A，不运行任何测试或 runner。即使审查关闭，也须等待主管批准新的单一验收周期；`effect_status` 仍为 `not_confirmed`，不得据静态修复宣称预测改善。

**状态：等待主管授权。**
