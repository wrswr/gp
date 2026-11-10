# W0 数据源授权登记表（每个来源/频率/用途单独填写）

本表用于把数据提供方条款和内部核验结果准确映射到项目 W0 权限登记簿。填写本表本身不会开放请求；必须由指定的数据/合规负责人核验实际文件后，才可在对应 scope 登记为 `approved`。不得根据 SDK 能登录、网络可达或口头猜测批准权限。

## 1. 来源与许可主体

| 字段 | 填写内容 |
|---|---|
| 登记来源 ID（必须与 registry key 一致） | 例如 `baostock` |
| 提供方/产品正式名称 |  |
| 产品/接口/端点 |  |
| 数据提供方合同/API 契约版本（`source_contract_version`） |  |
| 被许可主体（`licensee_subject`，公司法定主体或个人） |  |
| 使用环境 | `isolated-lab` / staging / production（只填实际被授权环境） |
| 账户或租户标识（不得填写密码、Token、Cookie） |  |

## 2. 精确授权范围（一个用途一行）

不得把一项用途的授权推定到其他用途。每行要与注册簿中的 dataset、frequency、purpose 对应。

| Dataset | Frequency | Purpose | data_access | local_storage | current_review | derived_output_display | offline_research | prospective_validation | model_training | raw_redistribution | external_sharing |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `ohlcv` | 例如 `1d` | 例如 `current_review` | allowed/denied/unconfirmed | allowed/denied/unconfirmed | allowed/denied/unconfirmed | allowed/denied/unconfirmed | allowed/denied/unconfirmed | allowed/denied/unconfirmed | allowed/denied/unconfirmed | allowed/denied/unconfirmed | allowed/denied/unconfirmed |

仅将书面材料明确支持的权限填写为 `allowed`；明确禁止填 `denied`；材料没有说明填 `unconfirmed`。对 `local_storage`，必须有可核验的 `retention_until`。例如 BaoStock 当前日线适配只对应 `ohlcv / 1d`；它不能自动批准分钟线、实时行情、模型训练、原始数据转发或其他提供方。

## 3. 证据及条款版本

| 字段 | 填写内容 |
|---|---|
| Evidence type | `signed_contract` / `provider_written_confirmation` / `exchange_license` / `licensed_data_package` |
| 证据文件路径或提供方邮件/工单引用（`evidence_ref`） |  |
| 证据文件 SHA-256（`evidence_sha256`） |  |
| 许可条款版本（`terms_version`） |  |
| 条款文件或快照 SHA-256（`terms_document_sha256`） |  |
| 生效时间（带时区，ISO 8601） |  |
| 到期时间（带时区，ISO 8601） |  |
| 本地保留截止时间（带时区，适用于 `local_storage`） |  |
| 频率范围 |  |
| 环境范围 |  |
| 配额/速率限制及超限后果 |  |
| 内部核验人（`verified_by`）及核验时间（带时区） |  |

合同/API 契约版本和许可条款版本是两个独立字段，不能用一个版本号互相代替。证据与条款文件应使用可审计、不可变的副本计算 SHA-256；本表不要写密码、Token、Cookie 或个人访问密钥。

## 4. 核验与放行步骤

1. 向提供方取得适用于本项目主体和用途的协议、许可文件或书面确认；仅有 SDK 开源许可证不等于上游行情数据授权。
2. 指定的数据/合规负责人逐项核对主体、产品、数据集、频率、用途、存储/展示/训练/分享权限、配额、有效期及证据哈希，并签署本表。
3. 将核验通过的**单个** scope 写入 `config/source_rights_registry.json`：更新对应 source/product/contract 字段；仅更新与证据匹配的 frequency/purpose 权利状态、terms 版本/哈希、权限和 evidence。其余未核验 scope 保持 `pending_written_evidence`。
4. 用隔离测试验证允许 scope 可通过、未批准 scope 仍 fail-closed；不要用真实凭证或生产数据做测试。受控真实取数需另行批准运行窗口和数据范围。

## 5. 项目字段映射

本表中的字段映射到 `config/source_rights_registry.json`：

- `project_context.licensee_subject`、`project_context.environment`
- `sources.<source_id>.product_id`、`source_contract_version`、`rights_status`
- `datasets.<dataset>.frequencies.<frequency>.purposes.<purpose>.rights_status`
- 上述 scope 的 `terms_version`、`terms_document_sha256`、`permissions`、`evidence`

注册簿中的 `evidence` 必须包含 `evidence_type`、`evidence_ref`、`evidence_sha256`、`terms_document_sha256`、`terms_version`、`verified_by`、`verified_at`、`effective_from`、`effective_to`、`source_id`、`product_id`、`source_contract_version`、`dataset`、`purpose`、`licensee_subject`、`frequencies` 和 `environments`；本地存储还需有效的 `retention_until`。具体准入仍由 `data_store/source_rights_gate.py` 校验。
