# P1 实施记录（Worker 1）

日期：2026-10-27（Asia/Shanghai）  
范围：仅修改 `analysis/quant_contracts.py` 与 `webui/services/kline_service.py`；生产目录保持只读。实施前收到 `baseline_ready`，确认基线源码 SHA256 与组长冻结值一致。未开始 P2。

## 实现内容

### `analysis/quant_contracts.py`

新增纯函数 `build_kline_input_contract(payload, *, request_at)`（入口约第150行）。不读网络/数据库、不改调用方 payload。合同返回 `lumo-quant-input-v1`，记录代码、规范频率、用途、带时区的请求时刻、可验证的接收时刻、最后有效bar、原payload提供的数据截止、基础来源、缓存状态、复权状态、SHA256输入哈希、记录分母、有效/无效行数、行级原因计数、重复/冲突/乱序诊断、数据可用状态、完整性及原因码。

- 规范频率别名统一到 `1d/5m/15m/30m/60m`；日线时间键规范为上海日期，分钟时间键保留到秒。带时区分钟bar以实际时刻和request_at比较；无时区分钟bar仅做上海本地时间质量检查并报时间约定未知。
- OHLC必要字段要求有限正数并满足 high/low 关系；布尔值不能作为数值。非法时间、坏OHLC、未来bar及必要别名冲突均使该行无效。可选量额缺失/无效单独报告，不扣必要OHLC有效数；可选字段别名冲突不扣有效数。
- `record_count`只表示服务最终返回 `records` 的行数；缺失/错误类型为unknown分母，空数组分母为0。重复和乱序在列表层单独统计；逐行有效数按行统计，不静默排序/去重。
- 哈希固定字段和顺序、排序JSON键、UTF-8、严格JSON、SHA256；十进制表示不按精度舍入，`10/10.0/"10.00"`规范等值，负零规范为0。哈希不包含request_at、缓存状态、错误文本或quote metadata；包含基础provider、复权状态及响应records中的有序OHLCVA时间序列，因此报价叠加造成的OHLC变更会改变哈希。
- stale-cache来源标签归并成基础provider，缓存状态独立；local fallback不信任服务当前时间作为数据接收时间，合同 `received_at=null`，reason=`received_at_unavailable_for_local_file`。
- `data_as_of`只从原payload显式值取得；没有则null。`received_at`必须是带时区的原值；不以request_at、quote.updated_at或bar时间补造。
- `completeness`只在可信时间线且complete布尔值与coverage状态一致时返回complete/incomplete，否则为unknown。`display_history`只用 `display_allowed`表达基础记录展示质量，`analysis_allowed=false`；`current_review`要求有效请求时钟、派生完整性为complete、原有可用/新鲜/区间/最新bar刷新及持久化门和本合同必要质量条件同时满足。
- 策略拒绝没有具体原因时用`source_policy_blocked_reason_unspecified`，不推测为用户未授权、401或403。

### `webui/services/kline_service.py`

在原 `get_payload` 签名处加入薄包装（约1351行），入口只捕获一次带上海时区request_at，调用原实现重命名后的 `_get_payload_impl`（约1393行），在其最终返回后为所有非空payload添加合同。原 `(payload,error)` 二元组、原字段值与 `(None,error)`无效代码返回保持不变。对旧失败分支缺失的purpose/period/code，只在传给纯合同函数的副本中补入本次解析请求值；不写回原payload。因合同在原实现之后生成，日线quote overlay已完成，哈希针对真正返回的records。

没有修改原取数/来源优先级、权限判定、缓存行为、报价逻辑、模型或分析门槛；调用者仍读取原有字段。合同不取代core中的时间戳约定、在线报价或模型准入判断。

## 静态审阅要点

- 合同构造非空响应的单一出口位于公共入口包装层，不需要逐个维护十余个业务return分支。失败分支如旧payload未带purpose/period/code，仅在合同专用副本上补入实际请求值。
- Worker 2/3/4提供的原合同裁决已落实：本地回退收取时间不可信；策略原因不明确时仅标注泛化阻断；非法时间影响有效数；可选alias冲突不扣必要有效数；未经可信时间线确认的coverage保持unknown；展示历史不授予分析准入；quote元数据不入hash，overlay后的实际OHLC入hash；失败出口合同用途来自实际请求；当前研判还要求可验证请求时钟及可信完整性。
- 组长P1首轮测试反馈为22/24通过、2失败；收到的唯一授权代码修正为C09保留payload已有的`gap_status`，新增`existing_gap_status`和`existing_gap_status:<status>`原因码。此为可观察既有状态透传，不推测供应商HTTP或用户授权原因，也不改变任何准入门槛。本轮未重跑测试，需组长复验。
- 这是实现稿，尚未经过Worker 2/3/4闭环审查和组长冻结测试；不构成P1验收通过或模型效果结论。

## 文件与哈希

| 文件 | SHA256 |
|---|---|
| `analysis/quant_contracts.py` | `2E993552F7587EEE1EAB80150ED45E2C5492147C281DEDC3574F2783D020E76C` |
| `webui/services/kline_service.py` | `6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B` |

## 测试与未完成项

- 本实现者未运行测试、静态检查器、编译、服务、回测或行情请求，符合当前任务卡授权范围。组长首轮工程测试已反馈22/24通过；本次C09修正尚待复验，不能据此声称处理版通过。
- 组长需按冻结C01—C18与相关K线回归串行验收。失败项返回同一写者做P1最小修正；P1在主管台账标记ACCEPTED前不进入P2。
