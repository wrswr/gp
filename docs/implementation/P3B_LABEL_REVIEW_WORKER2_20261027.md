# P3b 仓储成熟标签静态复核（Worker 2）

日期：2026-10-27（Asia/Shanghai）  
范围：只读检查 P3b 任务卡、现有 `DailyForecastRepository` 候选与 P3a 快照字段；未改服务/仓储源码，未运行测试或真实行情/服务。此报告是静态差距审阅，不是验收结论。

## 冻结观察

- 任务卡：`docs/implementation/INTEGRATION_P3_TASK_CARD_20261027.md`，§6、§7（成熟标签合同及 R01–R09）。
- 仓储：`data_store/daily_forecast_repo.py` SHA-256 `62384D09358084D07F4A10FF8992F40E2345E7C0A545102737F2FD3430AEA871`，12,400 bytes。本次检查中未变化。
- P3a 服务：`analysis/daily_forecast_service.py` SHA-256 `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F`。其目标记录含 `target_trade_date`、目标日历投影及 `label_state`（当前此处只记录hash/字段静态观察，未重复审其服务逻辑）。
- 实施报告中的 `P3B_LABEL_REVIEW_WORKER2_20261027.md` 是本报告；未运行任何 R 用例。

## 结论

当前仓储只能把 `mature` 标签的少数关键字段当作“非空”存储前置条件；没有证明它们与预测的证券、目标交易日、复权口径一致，也没有核验目标日水位已完成。成熟标签可能因此接受错误证券/日期/复权口径、非正收盘价或未完成来源数据。标签修订链也未强制版本递增和指向当前有效标签。按任务卡 R07/R08，这些是源码差距，不能仅凭仓储接受记录认定标签成熟或通过验收。

## 逐项差距

1. **证券/目标日/复权口径没有绑定。** `append_label_event`（145–162）只用 `forecast_id` 读取 horizon，并在快照 `target_at` 非空时做字符串相等比较。标签事件未校验 `code`、`exchange`、`target_trade_date`、价格调整口径；快照目标若只有日期粒度或 `target_at=null`，来件可带任意 `target_at`，仍不会与 `target_trade_date` 对账。任务卡 §6 要求目标证券、目标日期、调整口径匹配。需以冻结预测目标作为唯一依据校验事件字段；若候选模式缺字段，当前仓储形状不足以关闭 R07。
2. **收盘价只检查非空。** 163–169 仅要求 `actual_close` 非 `None`/空字符串，没有要求数值、有限且大于零。字符串、零、负数等可能被接受为 mature（后续 `canonical_json` 仅拒 NaN/Infinity 数字，不做经济域校验）。须拒绝无效收盘价，且保留不可用/缺失原因，不能构造收益。
3. **来源完成水位只检查存在。** 163–169 要求 source 为非空 dict，`target_at` 与 `source_complete_through` 有值；不要求 `source_complete_through_date >= target_trade_date`，也不校验 `source` 内有非空来源、版本、有效/带时区的 observed_at、显式 `complete=true`。因此任意非空字符串/字典都可能被标记为成熟。任务卡明确要求日期粒度的完成水位、来源/版本/观察时间和显式完成声明；该结构目前未实现。
4. **目标行缺失或停牌语义未被仓储校验。** 本仓储不查交易日线来源，这是允许的边界，但成熟事件需携带可审核证据并绑定准确目标日期；缺bar、停牌或来源未知应保持 pending/unavailable 并附原因，不能顺延到下一行或填前收。当前状态枚举为 `pending/mature/missing/ambiguous`（153–155），无 `unavailable`，也无专门原因结构要求。不能从该仓储证明真实数据完整性；provider真实性仍由仓储外验证。
5. **成熟标签收益口径未校验。** 记录原样接收 `actual_close` 和任何来件字段；不校验 `label_return == actual_close / anchor_close - 1`，也不区分预测误差/评分与实现收益。仓储应防止标签把评分误称为交易收益；真实执行收益/成本仍不应由价格预测仓储虚构。
6. **修订关系不完整。** 170–180 只验证 supersedes 的事件存在且 horizon 相同，并在已有同 horizon 记录时要求 replacement 指定 supersedes。未验证旧事件是有效/最新标签、`version`严格递增、supercedes链无分叉/循环；可用任意既往标签作为 superseded。`read_label_events`（235–236）可读出全部追加记录，但没有明确的 latest-label 查询/校验API。无法确保任务卡 §6 所要求的“有效旧label、版本递增、保留旧记录；原标签与最新标签均可查询”。
7. **精确重试标识不能证明请求合同/内容一致。** `create_snapshot`（84–99）只检查 `idempotency_hash` 长度64，不验证hex，也不重算其与请求/合同/预测内容的关系；已存在相同 forecast_id 时，只要来件 hash 字符串相等就回 `duplicate_identical`，即使预测值或其它快照字段不同。任务卡要求同合同精确重试返回首份快照，而同ID不同预测值拒绝；当前不能保证该约束。
8. **初始快照不是原子提交，缺 commit 可见性门。** `create_snapshot`（101–131）直接建最终目录，再依次写 `snapshot.jsonl`、`events.jsonl`、`labels.jsonl`；只有各文件 `fsync`，没有临时目录/原子替换或 commit 标志。异常时故意留下残片，但 `get_snapshot`（135–143）只检查 snapshot 文件恰有一行即可返回，不检查另外两流或提交标记。所以进程中断后可能残留“可读取快照”，违反 R05 中断/未commit不得当成功。初始创建也没有统一命名空间锁，ID并发竞争未串行保护。
9. **API/任务卡接口名称不一致。** 任务卡写 `create_forecast/get_forecast/append_status/append_label/list_events/labels`；候选提供 `create_snapshot/get_snapshot/append_status_event/append_label_event/read_status_events/read_label_events`。尚无证据表明这是有意适配层；P3b固定验收前应由唯一写者和组长确定调用合同，避免服务/验收接错接口。
10. **路径安全边界仍需确认。** forecast ID 使用固定正则（67–71），可阻止普通 `../`，但没有规范化/检查解析后的目录仍处于 root 下；若 `root/daily-forecast-v1` 经符号链接指向外部，静态代码无法保证“root内路径”。应纳入 R03 的指定隔离目录验证，不在本审查中触碰路径或测试。

## 可以确认与不能确认

- 可静态确认：仓储不直接修改 snapshot JSONL；标签与状态采用按各自文件锁的追加写入、fsync；相同 `label_event_id` + 相同摘要会去重，不同摘要冲突（182–208）；事件同ID同摘要去重、异摘要冲突（211–233）；读取标签流保留多条历史记录（235–248）。这些只说明局部追加实现，不证明跨流事务、完成水位可信或标签成熟。
- 不能确认：P3b R01–R09测试结果、唯一runner/guard隔离、上游交易日历与行情源真实性、复权价格一致性、停牌/缺bar实际处理、原预测文件的物理不可变、并发和中断行为。不得把上述静态检查表述为固定用例通过。

## 建议关闭顺序（不扩大实验范围）

先由唯一写者在获得组长 `baseline_ready` 且只限 P3b 仓储文件的授权后，围绕 R07/R08 收口必需字段与 fail-closed 条件：标签必须与冻结 `code/exchange/target_trade_date/adjustment` 绑定；真实目标日正收盘和日期级 source completion evidence 完整；证据缺失保持非成熟并写原因；修订只允许基于当前有效旧标签并递增版本，读接口明确原/最新记录。R02/R05随后按任务卡固定幂等与提交可见性。每项仍由组长在冻结源码后用固定用例验收；本报告本身不批准写者改代码，也不替代测试。

## 冻结最终版本证券身份定点复核（2026-10-27）

范围仅限 snapshot code/exchange 成熟必填、source exchange 缺省的继承标记及显式不匹配拒绝；不复查仓储其他部分。当前 `data_store/daily_forecast_repo.py` SHA-256 与指定冻结值一致：`09D951E28706B0D29395F18AB9696A114CDCA94989C8827DFB0637C53CDBC10C`。

### 结论

本次限定的成熟标签身份修正符合要求，未发现该范围内的静态差距：

- `_validate_mature_label` 要求快照 `code` 为无空白的六位数字，并要求 `exchange` 非空且能规范化为 `SH` 或 `SZ`（585–599行）。因此即使创建仓储快照时没有在 `_validate_snapshot` 强制这两个字段，只要进入成熟标签路径，缺失/非法身份都会拒绝，不会写入成熟标签。
- 标签来源证券代码必须等于快照代码；来源显式提供交易所时，先按沪深别名规范化并要求与快照交易所一致，显式未知/不匹配都会拒绝（601–619行）。
- 来源未提供交易所时允许继承快照上下文；归一化来源写入快照交易所，并将 `exchange_match_basis` 标为 `forecast_snapshot_context_inherited`，不会伪称交易所字段来自来源证据（643–656行）。

### 适用边界与验证状态

交易所别名映射仅覆盖沪市与深市；其他交易所/市场身份会作为 invalid 拒绝（587–599行）。本次按指示不扩展交易所范围。以上为对指定 SHA 的静态代码核对，不是运行测试或供应商真实性验真；组长仍需按既定单 runner 执行固定验收。

未改源码或测试，未运行测试或服务。
