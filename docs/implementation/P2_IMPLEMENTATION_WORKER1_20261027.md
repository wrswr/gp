# P2 实施记录：日线因子证据层（Worker 1）

日期：2026-10-27  
状态：实现完成，代码已冻结，等待独立审查和集成负责人测试。  
隔离根目录：`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`  
依据：`docs/implementation/INTEGRATION_P2_TASK_CARD_20261027.md` §8/§8.1（任务卡 SHA-256：`8849FBDF54E84A42CB31ABAE3B8ABC3F371F13E27FD542E534B2FF79F7C9A1AA`）。

## 实施内容

- 新建纯函数日线因子模块，按冻结公式计算 `return_3d`、`return_5d`、`return_20d`、`ma20_deviation`、`atr14_ratio`、`log_volatility20`；注册版本 `daily-p0-v1`。返回因子值、可用掩码、稳定原因码、逐因子的 required/actual/valid 计数、记录摘要哈希和 P1 引用状态。
- 严格保留输入顺序和坏行分母；不排序、不删除、不用更早记录补坏窗口。无日期、重复/倒序日期、行结构错误或冲突日期别名会明确导致结构无效。只接受真实日期/datetime 或 ISO 日期/时间，不推断数字时间戳或 RangeIndex 日期。
- 盘中 provisional 数据仍可得到临时数值证据，但保留 provisional 标记和原因；未知状态保留为 unknown。所有结果 `eligible_for_model=false`，不生成分数、推荐或买卖信号。
- 面板适配器从 `inputs["ohlcv"]` DataFrame 转换记录；仅 DatetimeIndex 可补日期，深拷贝避免改输入。重复列按结构错误返回并保留行分母。显式非日线或与 P1 contract 冲突时拒绝作为日线计算。
- 决策层只验证并透传 `score_data.daily_factor_evidence`；缺失、版本错误或映射/值/计数结构不完整时返回显式状态。因子证据不进入分数、风险、建议或门槛。旧 `computed_input_sha256` 仍按完整 `score_data` 原定义计算，未修改 `input_hash_scope`，符合 §8.1 比较口径。
- 对极端但有限的正数输入使用稳定均值与对数比值，并将不可表示结果标为不可用，避免数值溢出中断调用。P1 `record_count` 仅接受非 bool 整数且与本批记录数严格相等；浮点数（即使数值相等）保持 `unverified` 并记录不匹配原因。非空但非法的次级日期别名导致整组结构无效；空别名忽略，多个合法且不同的日期别名也导致结构无效。

## 验收边界与未做事项

- 此次只做隔离源码实现和人工静态审阅；按任务卡未运行测试、未调用真实数据、未做模型训练/回测，也未部署。
- 生产目录 `E:\lumo-trade` 未修改。P3–P9 未启动。
- P1 frozen baseline（负责人提供）：`analysis/panel/features.py` SHA-256 `FCFEAA9ACF53AC5FC4F10B88787CEADDE9AFDEAE1F3FF8EFAEA8DFEE1D3B8A96`；`analysis/decision_framework.py` SHA-256 `3194D9A53C37D8A629727DEDE866EB68BA20182778145128664C4F243A38AD02`。当前两文件仅在隔离副本新增 P2 旁路字段，尚未由负责人测试验收。

## 冻结文件 SHA-256

| 文件 | SHA-256 |
|---|---|
| `analysis/factors/__init__.py` | `71341F2AA48A73EC9B8D94E25F74DDCBEE5E6FDB4B9A45C887A8D8328F45248C` |
| `analysis/factors/registry.py` | `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43` |
| `analysis/factors/daily.py` | `83CA695BF3CE2D0A2B26248A384372B5D706B153ABC37F70E246D89570320A0E` |
| `analysis/panel/features.py` | `12F5B51D0ECCEED4978DA4809EC32129E0880D3EB9681929E98FF26FB9A53E57` |
| `analysis/decision_framework.py` | `E07F8BCB657D9D6EA910A400B67777229FA534CC8F7691B10788F57C41720205` |

交接后不得继续修改本批实现；请由独立审查者和集成负责人执行验收测试。若验收反馈要求修复，需新建补丁版本并重新计算哈希。


