# P3b 日线预测不可变仓储实现记录

日期：2026-10-27（Asia/Shanghai）  
阶段：实现完成，待组长静态 review 与 R01-R09 串行验收；**未验收**。  
本阶段写入：仅 data_store/daily_forecast_repo.py 与本报告。service、W4、API、UI、数据库及生产目录均未改。

## 实现范围

- 直接接收并原样保留 P3a schema_version、identity_hash、完整 dfv1-64hex forecast_id、horizon_sessions/target_date 等快照字段；不要求 namespace/idempotency_hash，不改 P3a service。
- 实现 create_forecast、get_forecast、append_status、append_label、list_events、list_labels；保留旧候选方法名作为兼容别名。create_forecast 新建和幂等重试均返回原快照。
- 输入及日志采用严格 JSON 校验：拒绝非字符串对象键、非 JSON 类型、NaN/Infinity、重复 JSON 对象键；快照 content_hash、commit marker、事件和标签行哈希在读取时校验。
- 初始快照写入命名空间内独立 staging 目录，逐文件 flush/fsync，写入 commit marker 后再原子重命名为可见 forecast 目录。未完成 staging 不视为成功，也不会覆盖最终记录。
- 对同一命名空间的创建、读取、状态和标签操作使用统一跨线程/进程锁。相同 ID/身份且除 generated_at 外快照内容相同则返回首次保存的原文；任何预测字段变化都冲突。
- 验证 forecast ID 格式、根目录/命名空间/预测目录和内部文件均未通过符号链接逃出显式 root。仓储不选择默认生产路径。
- 状态事件和标签事件使用稳定 ID 与 SHA256：同 ID 同内容幂等，同 ID 不同内容冲突；损坏、重复、未换行完成的 JSONL 行拒绝读取。
- 成熟标签要求明确目标日期、证券代码、复权口径、来源和版本、时区明确的 observed_at、complete=true、source_complete_through_date 不早于目标日期、正有限 actual_close。核验 actual_return=actual_close/anchor-1；该值是目标标签收益，不是交易净收益。
- 标签以版本链追加：修订必须 supersedes 当前有效的同期限标签并递增版本；旧标签保留。list_labels 返回完整历史，latest_labels 返回当前有效标签或初始 pending 状态。预测快照永不被标签回写。
- 每个初始/默认 pending 状态明确记录 `awaiting_target_maturity`；调用方追加 pending 标签若未提供原因会补该稳定原因码，若提供原因则要求至少一条非空原因码。unavailable/missing/ambiguous 仍必须由调用方提供非空原因码。

## 静态合同核对

已只读查看组长准备的 tests/test_daily_forecast_repo.py，未执行。实现对齐该合同预期：

- R01/R02：原快照读回、首次 generated_at 保留、变模型产生新 ID、同 ID 改预测内容拒绝。
- R03/R04：拒绝恶意 ID/符号链接逃逸；同 root 下线程并发写入串行幂等。
- R05/R06：staging 中断不发布；快照/日志哈希与 JSON 损坏拒绝；事件稳定 ID 去重/冲突。
- R07/R08：标签来源完整性门、复权/证券/日期核对、修订链与旧预测/标签不可变。
- R09：所有写入限定在构造时注入的 root。

以上是源码静态对照，不是测试结果。没有运行测试、编译、服务或真实数据写入；R01-R09 仍需由组长单一 runner 执行并由主管验收。哈希仅用于内容完整性，不是供应商签名或外部真实性证明。

## 冻结哈希

### 工人 3 审查后的补充

已阅读 `docs/implementation/P3_JOURNAL_REVIEW_WORKER3_20261027.md` 与 `docs/implementation/P3B_LABEL_REVIEW_WORKER2_20261027.md`。按主管授权，只在 P3b 仓储文件内修正 pending 原因缺省：快照初始 pending 事件、`latest_labels` 合成 pending 和 `append_label` 新增 pending 现在均提供稳定的 `awaiting_target_maturity` 原因码；其他非成熟状态仍缺原因即拒绝。未触及 P3a service/W4/API/UI/DB，也未运行测试。

主管随后授权成熟标签身份门的 fail-closed 最小补丁：只有冻结快照中的 code 为六位数字且 exchange 是受支持的沪深标识（SH/SSE/XSHG/SHANGHAI 或 SZ/SZSE/XSHE/SHENZHEN）才允许 mature 标签落库；这项检查只在成熟标签校验路径执行，不妨碍缺身份的 unavailable 快照保存。来源显式提供的交易所必须映射到相同沪深市场，缺省时才可继承快照上下文并记录 `forecast_snapshot_context_inherited`，不声称为上游独立确认。R05 中 Windows 目录 fsync 当前不提供断电后目录项持久性的强保证，验收不能据此宣称断电耐久性已验证。

未运行测试/服务；本补丁写入后立即冻结，等待组长单 runner 验收。

组长首轮 Windows R01–R09 执行报告指出 `mkdtemp` 因 staging 前缀包含完整 forecast_id，在深层临时路径下触发 WinError 3。按授权仅把 staging 前缀改为固定短前缀 `.stg-`；`mkdtemp` 仍生成随机唯一后缀，staging 仍位于 namespace 内，最终目录身份、原子 rename、commit marker 与冲突规则均未改变。未自行复跑测试，代码已冻结供组长使用同一固定测试单 runner 配对复验。

随后组长报告最终 forecast 目录名也因完整 ID 过长，授权使用紧凑物理键。新增可测静态 helper `_storage_key(forecast_id)`，以完整 ID 中 identity hash 的前 32 个十六进制字符生成 `.f-<32hex>`；外部 forecast_id、快照、COMMIT 与所有 API 参数仍保留完整值。create/read/status/label 共用该映射；加载时 COMMIT 中完整 forecast_id 必须与请求逐字相同，短键指向另一完整 ID 时抛 `storage_key_collision`，不覆盖、不返回错误快照。没有加入旧版“完整 ID 目录”兼容双写/迁移路径；当前隔离实验目录按新布局使用。此次只改仓储和本报告，不改 service/API/guard，未运行测试；冻结后交组长按同一 R01–R09 路径复测。

随后针对深层 Windows 临时根下 `Path.is_file()` 在 266 字符处误判 commit marker 不存在，按组长授权增加统一路径 I/O 适配：Windows 文件系统调用使用 `\\?\` / UNC 扩展路径，解析后转换回逻辑路径，再用 `Path.relative_to` 做 root/namespace 包含校验；创建目录、临时目录、stat 类检查、open/read、replace 均经同一适配。非 Windows 维持普通路径行为；不以字符串前缀判定安全边界。未改业务 ID、服务、测试深度或 guard，未自行运行测试；冻结后交组长在相同深路径复测。

| 文件 | SHA-256 |
|---|---|
| data_store/daily_forecast_repo.py | B69EBFFCBC0DBF14D008AA4BF3E3CC2397CA05DF080382BB76AD72470E077956 |
| analysis/daily_forecast_service.py（保护核对，未改） | 89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F |
