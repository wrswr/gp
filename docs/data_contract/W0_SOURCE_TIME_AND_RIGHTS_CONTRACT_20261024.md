# W0 行情来源、时间与权利合同（隔离实验版）

- 合同版本：`w0-market-data-contract-v1`
- 冻结时间：2026-10-24（Asia/Shanghai）
- 适用范围：A 股日线与分钟 K 线；图表展示、当前研判、历史研究和前瞻验证必须显式区分用途。
- 代码边界：只适用于当前隔离副本；未授权改生产或部署。
- 状态：**技术合同已冻结；供应商授权准入未通过，W0 整包仍受外部权利证明阻塞。**

## 1. 统一记录合同

任何来源的 K 线输入都要先保留原始观察，再决定能否进入规范行情表。不得用本地收件时间伪造市场事件时间。

| 字段 | 合同含义 | 强制性 |
|---|---|---|
| `dataset` | `ohlcv` | 必填 |
| `exchange`、`instrument_id` | 交易所和六位证券代码（代码按字符串保存，保留前导零） | 必填 |
| `frequency` | `1d`、`5m`、`15m`、`30m`、`60m` | 必填 |
| `event_at` / `bar_start_at` / `bar_end_at` | 市场事件或 bar 区间边界；含 `Asia/Shanghai` 时区，或保留源原始时间并明确源时区 | 必填；未知边界不得用于点时预测 |
| `published_at` | 供应商公开该版本的时间；供应商不提供则为 null | 可空，不可推算 |
| `received_at` | 本机实际收到该响应/版本的 UTC 时间 | 必填；禁止历史回填 |
| `recorded_at` | 本地持久化完成时间 | 必填 |
| `feature_cutoff_at` | 推理允许使用的最晚收件时间 | 研判/预测必填 |
| `source_id`、`endpoint_id`、`source_contract_version` | 实际上游、实际调用接口标识、供应商产品/API/schema 版本；与法律许可文本版本独立 | 必填；未知记 `unknown` 并阻止资格升级 |
| `terms_version`、`terms_document_sha256` | 覆盖该来源×数据域×频率×用途的许可文本版本及其原文摘要 | 必填且逐用途登记；必须与许可证据精确匹配；未知、缺失或摘要不符均阻断 |
| `evidence_ref`、`evidence_sha256`、`verified_by`、`verified_at` | 许可/确认文件的可追溯位置、文件摘要及人工核验人/时间 | 必填；登记前由授权核验人对照原件复算摘要；代码格式检查不等于原件真实性核验 |
| `adjustment_basis`、`basis_reference` | `raw`/`qfq`/`hfq`/`unknown` 与复权基准 | 必填；未知不得与不同口径合并 |
| `revision_id`、`payload_sha256` | 源修订身份和规范行内容哈希 | 修订可空；哈希必填 |
| `open/high/low/close/volume/amount` | 数值按源合同原单位保留；规范化需保存原单位、目标单位和转换版本 | 必填字段名；单位未证实时整批标记 unknown |

数据库时间戳写入带时区的 ISO-8601；交易日/交易时段以 `Asia/Shanghai` 解释。供应商不声明 bar 时间是起点还是终点时，`bar_timestamp_convention=unknown`，只能保留/展示，不得用于产生合格的当日预测或标注实时覆盖。分钟槽由版本化交易日历生成；周末、午休、停牌、休市和无成交分别记状态，不插值。

上述保留/展示仍须先通过对应用途权利门；时间语义未知不能豁免权利要求。`endpoint_id` 应能定位实际接口及影响频率、字段、复权的参数口径，不能只填客户端包名，也不记录密钥。`product_id` 是权利登记中的供应商产品身份，不替代观测的 `endpoint_id`。源原始时间戳及其时区/起止约定须可追溯；`published_at`、bar 边界、`received_at`、`recorded_at` 各有独立含义，禁止互相代填。`feature_cutoff_at` 必须限制实际收到的输入，事后抓取的历史行情不能回填为当年已知。

复权信息还须保留 `basis_reference_status`（当前观测元数据字段）；只有复权模式已知、基准及其适用时点有证据时，才能认定口径可比较。`qfq`/`hfq` 标签本身不能证明基准，不能把今天的复权历史序列当作过去已知价格。表中统一合同字段是接入与验收要求，不表示当前存储已逐字段实现，也不表示 rights gate 已校验时间或复权。

## 2. 用途权限与 fail-closed 门

用途枚举固定为：`display_history`、`current_review`、`historical_research`、`prospective_validation`。

供应商/API 能访问不代表有留存、训练、派生输出、客户展示或再分发许可。权利状态按来源×数据域×频率×用途登记；来源级 `source_contract_version` 记录上游产品/API/schema 版本，不表示法律许可。每个用途独立登记 `rights_status`、`terms_version` 与 `terms_document_sha256`，并附匹配的证据字段/摘要、许可主体、环境、期限及逐项处理权限。证据中的条款版本和原文摘要必须与该用途登记完全一致。没有书面证据、条款版本或可核验原文摘要时一律保持 pending，不能因请求 HTTP 200 或客户端开源许可改为 approved。

- `current_review`：必须有当天有效的在线行情输入，满足日期、时区、bar 完整性和新鲜度门；无法取得时返回明确的 `online_data_unavailable` / `incomplete_current_session`，不返回上一轮研判作为本轮结果。
- `display_history`：可以显示历史缓存，但必须标记来源、数据日期和陈旧状态；不能把历史缓存当本次研判输入。
- `historical_research` 与 `prospective_validation`：须分别满足数据权利、输入时点/接收时点和标签成熟要求。只下载今天可见的历史数据不能证明当年可得。
- 复权/单位/时区/来源合同不一致：保留原始观察，规范视图拒绝合并并报告冲突。

### 2.1 与现行 registry / gate 的字段对应

- 登记版本为 `w0-source-rights-registry-v1`；`default_rights_status` 固定为 `pending_written_evidence`。`project_context.licensee_subject` 与 `project_context.environment` 分别是项目被许可主体和运行环境，当前主体未设置时会先返回 `SOURCE_RIGHTS_LICENSEE_UNSET`。
- 来源层 `sources[source_id]` 登记 `product_id`、`source_contract_version`、`rights_status`；逐用途记录位于 `datasets[dataset].frequencies[frequency].purposes[purpose]`，登记 `rights_status`、`terms_version`、`terms_document_sha256`、`permissions`、`evidence`。来源层和所请求用途都须为 `approved`；不得从其他频率或用途继承许可。`pending` 在本文是简写，实际状态值为 `pending_written_evidence`。
- `source_contract_version` 仅标识供应商产品/API/schema；`terms_version` 仅标识法律许可文本。两者各自核验、各自匹配证据，不互相复制或推导，也都不是本文件的 `w0-market-data-contract-v1` 或 registry 版本。上游技术版本改变须重新核对证据覆盖范围；法律条款改变须重新核对用途及权限。
- 调用方能够观察到上游/能力合同版本时，必须将 `requested_source_contract_version` 传入 `check_source_rights`；与 registry 不一致时以 `SOURCE_RIGHTS_CONTRACT_VERSION_MISMATCH` 阻断。精确区间 K 线能力使用 `RangeProviderCapability.contract_version` 参与这项比较。没有可信版本值时仍是 unknown，不能只因 capability 对象填写了字符串就宣称供应商版本已验证。
- `evidence` 必须含 `evidence_type`、`evidence_ref`、`evidence_sha256`、`terms_version`、`terms_document_sha256`、`verified_by`、`verified_at`、`effective_from`、`effective_to`，并精确覆盖 `source_id`、`product_id`、`source_contract_version`、`dataset`、`purpose`、`licensee_subject`、`frequencies`、`environments`。`evidence_type` 仅接受 `signed_contract`、`provider_written_confirmation`、`exchange_license`、`licensed_data_package`；涉及本地留存还须有 `retention_until`。时间含时区，摘要为 64 位十六进制 SHA256。`evidence_sha256` 是证明文件摘要，`terms_document_sha256` 是许可文本摘要，两者不能相互替代；后者与 `terms_version` 必须逐用途匹配登记值。
- 内置必需权限与 gate 一致：`display_history` 要求 `data_access/local_storage/derived_output_display`；`current_review` 另要求 `current_review`；`historical_research` 要求 `data_access/local_storage/offline_research`；`prospective_validation` 要求 `data_access/local_storage/prospective_validation`。调用方实际涉及 `model_training`、`raw_redistribution`、`external_sharing` 等时，须通过 `operations` 增加对应检查；全部所需项为 `allowed` 才可放行，`denied` 或 `unconfirmed` 均阻断。
- `ohlcv` 请求必须明确 `frequency`；登记缺失/无效、未知来源或频率、版本未知、证据缺失/不匹配、主体或环境不符、许可未生效/到期、留存过期均 fail closed。`check_source_rights` 返回 `allowed/reason_code/source_id/dataset/frequency/purpose/checked_at/evidence_ref`；`require_source_rights` 在不允许时抛出 `SourceRightsBlocked`。错误码按实际检查顺序返回，不能要求所有 pending 请求都返回 `SOURCE_RIGHTS_PENDING`。

rights gate 仅裁决已接入调用的权利元数据，不是全局网络拦截器，也不读取原件验证真实性；`endpoint_id`、行情时间、新鲜度、单位和复权仍需接入层独立验证。权利批准与数据质量/点时资格须同时通过，任一未知均不能据此宣称可用于当前研判或前瞻验证。

## 3. 当前来源能力与权利盘点

依据隔离副本内 `docs/research/data_source_coverage_and_intake_checklist_2026-10-22.md`、`docs/research/daily_ohlcv_source_and_three_day_exploration_audit_2026-10-22.md`、现行实现静态审查和 W2 有界单股测试记录。下表“技术可调用”不是许可。

| 来源 | 技术可用性/已知用途 | 时间/字段/口径状态 | 权利状态与准入 |
|---|---|---|---|
| BaoStock | 旧研究曾使用历史 5 分钟 OHLCV；当前隔离目录没有可复跑原始包 | 历史文件的接收时点、版本/哈希及连续覆盖未在本轮材料中证明 | 客户端 BSD 不等于服务数据许可；留存、训练、展示/分发未书面确认，禁止作为已获准输入 |
| Eastmoney 直接 K 线 | `data_store/ohlcv_fetch.py` 有日线抓取路径；W2 有界单股历史 endpoint 探针曾返回 48 行 | 公共接口稳定性、修订/首次可得、完整时间语义未确认；日线实现标 qfq，但基准状态仍 unknown | 未发现适用于本项目用途的书面授权；不得把公开可达视为允许采集/留存/商用 |
| Tushare Pro | 日线代码已接入；官方产品存在分钟数据候选，但分钟权限需单独开通 | 具体账户权限、行数限制、复权基准、修订及留存需按账户/合同确认 | 当前没有本项目书面权限证明；个人查看类许可不能推导客户展示、分享、训练或商业权利 |
| 新浪 K 线 | 当前有日线及 Web/monitor 分钟调用路径；W2 对单个交易日/股票作过有限历史样本核验 | 部分单股时间戳与项目日历经验映射一致；供应商权威 bar 边界/时区合同未提供；日线 raw、分钟口径仍需源文件证据 | 保存、批量读取、研究、客户展示权利未确认 |
| efinance / AKShare | 项目依赖/适配器存在；efinance 是 Eastmoney 的客户端路径而非独立上游 | 可能出现不同参数、复权模式与重试行为；不可作为独立源交叉验证 | 包代码许可不授予上游数据权利；efinance 的学习用途提示不满足商业用途门 |
| 已授权数据包导入 | 技术上可经数据导入路径进入隔离库 | 必须有原始文件、字段/单位/时间/复权说明、范围清单与 hash；历史接收时间仅在原始采集日志存在时可证明 | 当前未收到满足上述条件的供应商授权包 |

## 4. 项目实现版本快照

静态版本取自当前隔离源码，不声称模型已通过效果验证：

- 日线来源适配：`data_store/ohlcv_fetch.py`；日线观测/复权保护：`data_store/data_coverage_repo.py`。
- 图表 K 线 API：`webui/services/kline_service.py`；当前显示缓存：`data_store/kline_cache_repo.py`。
- 5 分钟模型：`mainboard-calibrated-forest-v2`，特征合同 `causal-endpoint-5m-v2`。
- 多日研判：`70-20-10-short-heat-v9-research-only-until-oos-validation`，状态 `research_only`，不是经样本外验证的投资建议。
- 证据规则：`review-evidence-v3-direction-verified`；来源核验和方向核验都通过后才计入支持/反驳依据，聚合财报、单源资金代理和仅有标题的公告保留展示但不计数。
- 模型/规则版本字段须随决策快照保存；本合同本身不能补造过去的版本或接收记录。

## 5. W0 验收判定及解除责任

**已完成：**合同字段、时区/槽时间语义、来源与复权隔离、用途/权利门、当前实现版本快照、未知状态处理和研究/研判边界均已在本文件冻结；W1 可以基于此合同做离线实现与接口验收。

**未完成：**原方案要求至少一个分钟源和一个日线源同时有明确能力及拟用场景授权。现在未取得任何覆盖本项目“读取 + 本地留存 + 当前研判/历史研究 + 派生结果展示”范围的书面源许可；技术访问和单股样本不足以通过此门。

解除条件与责任人：
1. **客户数据/法务负责人**提供供应商、产品/API、合同或许可文本版本及允许用途证明；取得路径为供应商书面确认或采购合同，不接受口头判断/HTTP 探测替代。
2. **数据接入负责人**基于获批数据源提交字段样例、单位、时区、bar 边界、复权基准、版本/修订、限额与失败语义。
3. **重新验收门槛：**至少 1 个日线源 + 1 个 5 分钟源；逐项证明授权域和上述合同字段，固定 10 只小样本做接口合同测试。只要任一用途仍 pending，W0 总体仍未完成，相关真实源调用保持关闭或仅限许可明确的用途。

不能靠代码实现解除供应商权利；合法导入现有客户数据包或签约一个覆盖具体用途的商业源是替代路径。前瞻采集只能积累自获准时点起的记录，不能恢复过去不存在的 `received_at`。

## 6. 变更记录

本文件是隔离副本新增的 W0 冻结合同；没有更改供应商配置、密钥、生产数据库、生产阈值或模型。

实施补充（2026-10-24）：本地 OHLCV CSV 的逐文件 sidecar 为 `<csv文件名>.manifest.json`，版本 1；必须包含来源 ID、来源合同版本、真实且带时区的包接收时间、adjustment contract 和 CSV 原始字节 SHA-256。导入时重算并匹配文件摘要，sidecar 摘要随 immutable observation 保存。导入时另由 registry 独立判定该 source × ohlcv × frequency × historical_research 的存储/研究权限；sidecar 无权修改或覆盖 registry。无 manifest 或任何必需字段未知时导入阻断。日线和分钟观察的数据库元数据增加 `provider_contract_version`、`provider_published_at`、`provider_complete_through`，只落来源实际提供的值；缺失仍为 NULL/unknown。当前在线 adapters 没有提供这些元数据，不能据此通过完整性或点时门。

