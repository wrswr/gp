# C6 正式日预测可信证据包 v1

## 目的与边界

`webui/services/c6_daily_evidence_resolver.py` 在 Linux 部署时从系统级固定路径读取管理员签名包，并仅为签名范围内的已认证用户、证券和日期生成服务端准入证据。签名只证明审批人签发了这份来源/日历/特征契约；它不单独证明行情逐行真实，也不表示预测准确。没有完整证据时正式日预测继续 `503/not_confirmed` 或 `409/not_confirmed`，预览仍不归档。

生产代码不读取请求体中的来源、日历、用户 ID、签名状态或哈希来建立信任。运行时不访问互联网、不拉取行情、不运行迁移、不连接真实供应商。盘后报价继续只作展示输入。

## 系统文件

四个文件必须位于项目目录之外，由 root 持有、权限 `0444`；`/etc` 到证据目录的每级目录必须 root 持有且不能被 group/other 写。拒绝符号链接、非 regular file、过大文件或签名校验器缺失。

| 固定路径 | 内容 |
| --- | --- |
| `/etc/lumo-c6/daily-evidence/approved-signer.sha256` | 审批公钥 PEM 文件的 SHA-256 小写十六进制 |
| `/etc/lumo-c6/daily-evidence/approved-signer.pem` | Ed25519 公钥 PEM |
| `/etc/lumo-c6/daily-evidence/source-bundle.json` | 按下述 canonical JSON 序列化的证据包 |
| `/etc/lumo-c6/daily-evidence/source-bundle.sig` | 对 JSON 原始字节的 Ed25519 raw signature |

签名命令示例（私钥应留在离线审批机，不拷入服务）：

```sh
openssl pkeyutl -sign -rawin \
  -inkey /secure/offline/daily-evidence-approver.pem \
  -in source-bundle.json -out source-bundle.sig
```

只将公钥、其 fingerprint、canonical JSON 和签名通过受控管理员流程部署。公钥 pin 与公钥必须由同一受保护的操作系统 root 配置，不能由请求用户或项目工作目录提供。

## JSON 契约

JSON 必须 UTF-8、无 BOM、无重复键和 NaN/Infinity，按 `json.dumps(ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)` 规范化后的字节直接签名。UTC 时间必须包含时区。最低字段：

```json
{
  "schema_version": "lumo-c6-daily-source-evidence-v1",
  "evidence_id": "admin-review-id",
  "issued_at": "2026-11-03T08:00:00Z",
  "expires_at": "2026-12-03T08:00:00Z",
  "scope": {"user_ids": ["approved-account-id"], "instruments": ["600000.SH"]},
  "source_contract": {
    "source_id": "reviewed-source-id", "dataset": "ohlcv_daily",
    "contract_version": "admin-reviewed-v1", "capability_status": "available",
    "permission_status": "verified", "event_time_semantics": "daily_bar_date",
    "receipt_time_semantics": "system_observed_only", "adjustment_basis": "qfq",
    "evidence_ref": "approval-record-reference",
    "checked_at": "2026-11-03T07:00:00Z", "valid_until": "2026-12-03T08:00:00Z"
  },
  "calendar": {
    "session_dates": ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"],
    "session_closes_at": {
      "2026-11-02": "2026-11-02T07:00:00Z",
      "2026-11-03": "2026-11-03T07:00:00Z",
      "2026-11-04": "2026-11-04T07:00:00Z",
      "2026-11-05": "2026-11-05T07:00:00Z"
    },
    "evidence_ref": "calendar-source-and-version"
  },
  "hashes": {
    "adjustment_definition_sha256": "<64 lowercase hex>",
    "source_sha256": "<64 lowercase hex>",
    "feature_sha256": "<64 lowercase hex>"
  },
  "feature_available_at": {"daily_ohlcv": "2026-11-02T07:30:00Z"},
  "max_input_age_seconds": 86400
}
```

The scope must name exact account IDs and exact instrument codes unless an administrator explicitly approves `"*"`. Calendar sessions must cover the requested range and at least the next three target sessions; each requested session close must be in the past. The source contract must be active at request time and match the persisted `data_source_contract` row field-for-field. Persisted selected fetch attempt, exact range, returned denominator, observation receipt time, row hashes and signed freshness limit must all match. Otherwise rows are withheld.

## What this gate proves

- A root-pinned Ed25519 signer approved this exact canonical contract, scope, calendar, hashes and validity window.
- The app's trusted request context selects the user; signed scope constrains that user and requested securities.
- Local fetch and observation records meet the signed source/version/range/receipt/freshness contract.
- Calendar, cutoff and feature-availability evidence are server-resolved, not client assertions.

## What it does not prove / deployment gate

- It cannot turn the current `sina`/`eastmoney` `partial/unverified` records or research-only GitHub data into an approved source.
- It does not verify every provider row against an upstream provider signature. Payload hashes detect accidental/local mutation only when the original row digest is retained; they are not source authenticity by themselves.
- An operator must first review actual data-use rights, provider field semantics, adjustment methodology, calendar authority, source/runtime identity and freshness policy, then sign a bundle and provision a matching DB contract row. No real contract has been provisioned for this development work.
- Passing input admission means only `input_ready_not_accuracy_confirmed`. F4 true Lumo performance remains `not_confirmed` until contemporaneous forecasts, PIT universe, mature labels and the registered confirmation period are available.

