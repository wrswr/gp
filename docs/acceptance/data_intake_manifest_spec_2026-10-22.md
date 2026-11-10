# A 股数据准入 Manifest 规范（R2/R4 对照）

日期：2026-10-22  
范围：只定义隔离研究副本所需的数据包清单与行级数据合同，并把现有 R2/R4 盘点映射为“可用 / 缺失 / 无法证明”。这是规范文件，不是已经填好的供应商数据 manifest；未访问生产数据库，未修改采集器、模型、冻结协议或测试结果。

## 判定口径

- **可用**：R2/R4 历史只读盘点明确记录了非空字段/表；只代表该字段存在于被盘点的开发/运行库，不证明其点时正确、许可充分或可用于验收。
- **缺失**：报告明确记载表为空、字段/链接不存在，或只记录较粗粒度的数据。
- **无法证明**：字段看似有值，但没有来源版本、首次可得时间、有效时间线、完整性水位、许可文本或可靠关联键，不能据此认定为 point-in-time 或已成熟标签。
- 下表中的生产库统计引用 R2/R4 报告，不是本任务重新查询生产数据库。开发库状态按 R2/R4 盘点中的记录列示。

## R2/R4 清单差异与现有库状态

| 数据/能力 | R2/R4 盘点证据 | 状态 | Manifest 准入影响 |
|---|---|---|---|
| 日线行情 | 运行库历史报告记载 daily OHLCV 共 1,081,038 行、2,321 个代码、520 个交易日，日期范围 2024-09-26 至 2026-10-21 | **可用（仅日线聚合）** | 可以登记为 bars_1d 文件；逐证券/交易日覆盖、供应商版本、复权版本仍需随交付包证明 |
| 5 分钟行情 | 运行库无 5m OHLCV；开发库相关表为空 | **缺失** | 当前不能以现有行情库执行 5m bars 的完整性或盲测验收 |
| 交易日历与同步日志 | trade_calendar、sync_log 在被盘点的运行库中为空；开发库对应数据为空 | **缺失** | 不能从本地表证明交易时段、半日市、停牌缺口或抓取完整水位 |
| 5m 候选标签 | 样本表 282 行、22 个代码、1 个交易日；非空标签键按期限分别为 260/220/160/40；仅有一个 labeled_at | **字段部分可用；逐期限成熟度无法证明** | JSON 中存在 label 不等于达到目标时点。需要逐行 target_at、maturity_at、状态、缺失原因及来源完整性水位 |
| 5m 快照/预测 | 476 行、42 个代码、2 个交易日（其中较新记录 260 行）；未见稳定 run/source ID、逐输入/目标哈希、输入首次可得时间 | **部分记录可用；可复现数据血缘缺失** | 可作探索性留档；不可据此证明预测时点、标签版本与冻结输入一致 |
| 多日正式研判快照 | batch_analysis 89 行/24 个代码；stock_push_scan 484 行/174 个代码；多个快照缺少明确 eligible=true 记录 | **部分结果可用；筛选分母无法完整证明** | 必须用统一 decision_id × code × cutoff_at 关联全部候选、未通过项、正式研判及标签 |
| 旧回测推荐记录 | 12 行；11 行有 1d return，3d/5d return 为 0；未见可靠 decision_id 到正式任务快照关联 | **局部结果可用；不能作为正式研判样本验收** | 不允许按证券代码近似 join 后宣称相同样本或独立样本外结果 |
| 股票主表/状态 | 当前证券列表不能代表历史时点；盘点未证明含退市证券、上市/退市、ST、风险警示、停复牌及有效区间版本 | **无法证明** | 需要 point-in-time 主表与状态事件，按决策 cutoff 重建当时可知股票池 |
| 涨跌停规则 | 未证明逐证券逐日价格限制、规则版本和首次可得时间 | **无法证明** | 不可审查触板、可成交价格或历史执行约束 |
| 公司行动/复权 | 未证明公司行动事件、逐版本调整因子与 PIT 口径 | **无法证明** | 价格标签必须保留原始值并声明复权 basis/因子版本 |
| 财报、资金流、龙虎榜 | 未证明历史披露/首次接口可见时间、修订历史或版本快照 | **无法证明** | 现有“最新值”不得倒填到历史特征；无 as-known 历史则 PIT 阻塞 |
| 供应商授权 | 既有记录提到 BaoStock 用于先前 5m 模型，但本地材料没有确认保存、离线回测、训练、展示、公开服务与再分发权利；Tushare 个人条款受限，客户端开源许可不等于上游数据授权 | **无法证明** | 未取得适用于实际用途的书面许可前，数据性能验收与外发派生结果均不能放行 |
| 逐笔/L1/L2、订单/成交/真实 fills | R2/R4 清单未证明本项目已有相应逐笔或盘口数据 | **缺失/无法证明** | 不纳入当前数据合同的已满足项；无数据时不得宣称订单流或队列层证据 |

## 包级 JSON Schema（JSON Schema Draft 2020-12）

每个交付包提供一个 UTF-8 manifest.json，所有路径相对交付根目录。以下 Schema 定义机器可读清单的最低包级结构；行级字段由后面的 contracts 注册表限定。跨行时间顺序、交易日覆盖、哈希复核、授权与成熟分母仍必须执行“机器准入语义检查”。

~~~json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "a-share-data-intake-manifest-1.0.0",
  "title": "A-share research data intake manifest",
  "type": "object",
  "required": [
    "manifest_version",
    "package_id",
    "generated_at",
    "timezone",
    "declared_scope",
    "source",
    "rights",
    "assessment",
    "dataset_requirements",
    "files",
    "label_horizons"
  ],
  "properties": {
    "manifest_version": {"const": "1.0.0"},
    "package_id": {"type": "string", "minLength": 1},
    "generated_at": {"type": "string", "format": "date-time"},
    "timezone": {"const": "Asia/Shanghai"},
    "declared_scope": {
      "type": "object",
      "required": ["exchanges", "start_date", "end_date", "includes_delisted"],
      "properties": {
        "exchanges": {"type": "array", "items": {"enum": ["SSE", "SZSE"]}, "minItems": 1, "uniqueItems": true},
        "start_date": {"type": "string", "format": "date"},
        "end_date": {"type": "string", "format": "date"},
        "includes_delisted": {"type": "boolean"},
        "frequencies": {"type": "array", "items": {"enum": ["5m", "1d"]}, "uniqueItems": true}
      },
      "additionalProperties": false
    },
    "source": {
      "type": "object",
      "required": ["provider_id", "product_id", "provider_version", "schema_version", "terms_version"],
      "properties": {
        "provider_id": {"type": "string", "minLength": 1},
        "product_id": {"type": "string", "minLength": 1},
        "provider_version": {"type": "string", "minLength": 1},
        "schema_version": {"type": "string", "minLength": 1},
        "terms_version": {"type": "string", "minLength": 1},
        "retrieved_at": {"type": "string", "format": "date-time"},
        "revision_policy": {"type": "string"},
        "history_as_known_available": {"type": "boolean"}
      },
      "additionalProperties": false
    },
    "rights": {
      "type": "object",
      "required": ["local_storage", "offline_research", "model_training", "derived_output_display", "public_service", "redistribution", "evidence_ref"],
      "properties": {
        "local_storage": {"enum": ["allowed", "prohibited", "unconfirmed"]},
        "offline_research": {"enum": ["allowed", "prohibited", "unconfirmed"]},
        "model_training": {"enum": ["allowed", "prohibited", "unconfirmed"]},
        "derived_output_display": {"enum": ["allowed", "prohibited", "unconfirmed"]},
        "public_service": {"enum": ["allowed", "prohibited", "unconfirmed"]},
        "redistribution": {"enum": ["allowed", "prohibited", "unconfirmed"]},
        "evidence_ref": {"type": "string", "description": "书面许可文件相对路径及条款版本；不能只填网页或客户端许可证"}
      },
      "additionalProperties": false
    },
    "assessment": {
      "type": "object",
      "required": ["admission_status", "previously_viewed", "preregistration_ref", "preregistration_sha256"],
      "properties": {
        "admission_status": {"enum": ["exploratory_only", "frozen_unseen", "prospective"]},
        "previously_viewed": {"type": "boolean"},
        "preregistration_ref": {"type": ["string", "null"]},
        "preregistration_sha256": {"type": ["string", "null"], "pattern": "^[a-fA-F0-9]{64}$"},
        "model_sha256": {"type": ["string", "null"], "pattern": "^[a-fA-F0-9]{64}$"},
        "feature_definition_sha256": {"type": ["string", "null"], "pattern": "^[a-fA-F0-9]{64}$"},
        "label_definition_sha256": {"type": ["string", "null"], "pattern": "^[a-fA-F0-9]{64}$"},
        "split_sha256": {"type": ["string", "null"], "pattern": "^[a-fA-F0-9]{64}$"}
      },
      "additionalProperties": false
    },
    "dataset_requirements": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["dataset_type", "contract_ref", "required", "coverage_unit"],
        "properties": {
          "dataset_type": {"type": "string"},
          "contract_ref": {"type": "string"},
          "required": {"type": "boolean"},
          "coverage_unit": {"enum": ["exchange_trade_date", "exchange_code_trade_date", "decision_code_horizon"]},
          "required_horizons": {"type": "array", "items": {"enum": ["5m", "15m", "30m", "60m", "1d", "3d", "5d"]}},
          "notes": {"type": "string"}
        },
        "additionalProperties": false
      }
    },
    "files": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["relative_path", "dataset_type", "schema_ref", "format", "byte_size", "row_count", "sha256", "status", "coverage"],
        "properties": {
          "relative_path": {"type": "string", "minLength": 1},
          "dataset_type": {"type": "string"},
          "schema_ref": {"type": "string"},
          "format": {"enum": ["csv", "parquet", "jsonl"]},
          "encoding": {"type": ["string", "null"]},
          "byte_size": {"type": "integer", "minimum": 0},
          "row_count": {"type": "integer", "minimum": 0},
          "sha256": {"type": "string", "pattern": "^[a-fA-F0-9]{64}$"},
          "first_record_at": {"type": ["string", "null"], "format": "date-time"},
          "last_record_at": {"type": ["string", "null"], "format": "date-time"},
          "status": {"enum": ["received", "partial", "complete_verified", "source_incomplete", "rejected"]},
          "adjustment_basis": {"enum": ["unadjusted", "forward_adjusted", "back_adjusted", "total_return_adjusted", "not_applicable"]},
          "adjustment_factor_version": {"type": ["string", "null"]},
          "coverage": {
            "type": "array",
            "items": {
              "type": "object",
              "required": ["exchange", "trade_date", "expected_count", "observed_count", "missing_count", "missing_reasons", "complete_through_at"],
              "properties": {
                "exchange": {"enum": ["SSE", "SZSE"]},
                "trade_date": {"type": "string", "format": "date"},
                "expected_count": {"type": "integer", "minimum": 0},
                "observed_count": {"type": "integer", "minimum": 0},
                "missing_count": {"type": "integer", "minimum": 0},
                "missing_reasons": {
                  "type": "array",
                  "items": {"enum": ["suspended", "no_trade", "provider_gap", "download_gap", "outside_session", "unknown"]}
                },
                "complete_through_at": {"type": ["string", "null"], "format": "date-time"},
                "calendar_version": {"type": ["string", "null"]}
              },
              "additionalProperties": false
            }
          }
        },
        "additionalProperties": false
      }
    },
    "label_horizons": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["horizon", "target_definition", "maturity_policy", "counts"],
        "properties": {
          "horizon": {"enum": ["5m", "15m", "30m", "60m", "1d", "3d", "5d"]},
          "target_definition": {"type": "string"},
          "maturity_policy": {"type": "string"},
          "counts": {
            "type": "object",
            "required": ["pending", "matured", "matured_missing", "source_incomplete", "ineligible", "ambiguous_path", "invalid"],
            "properties": {
              "pending": {"type": "integer", "minimum": 0},
              "matured": {"type": "integer", "minimum": 0},
              "matured_missing": {"type": "integer", "minimum": 0},
              "source_incomplete": {"type": "integer", "minimum": 0},
              "ineligible": {"type": "integer", "minimum": 0},
              "ambiguous_path": {"type": "integer", "minimum": 0},
              "invalid": {"type": "integer", "minimum": 0}
            },
            "additionalProperties": false
          },
          "missing_reason_counts": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0}},
          "first_target_at": {"type": ["string", "null"], "format": "date-time"},
          "last_target_at": {"type": ["string", "null"], "format": "date-time"}
        },
        "additionalProperties": false
      }
    }
  },
  "additionalProperties": false
}
~~~

## Machine-readable row contract registry

下列注册表与上文 files[].schema_ref、dataset_requirements[].contract_ref 对齐。它定义字段名、逻辑类型、空值规则、单位与约束，可作为数据包行校验器的输入；JSON Schema 只校验单行形状，跨行时序和覆盖仍按前述 semantic gates 执行。decimal 建议以十进制字符串序列化，避免不同语言浮点表示差异。

~~~json
{
  "registry_version": "1.0.0",
  "timestamp_semantics": {
    "timestamp_tz": "RFC3339 with offset; normalize A-share event times to Asia/Shanghai",
    "first_available_at": "first time this exact source record/version was accessible",
    "received_at": "first local receipt time; never substitute for provider availability",
    "effective_at": "market or rule effective time; not equivalent to publication time"
  },
  "contracts": [
    {
      "schema_ref": "a_share_bar_5m.v1",
      "dataset_type": "bars_5m",
      "primary_key": ["exchange", "code", "trade_date", "bar_start_at"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "trade_date": {"type": "date", "nullable": false},
        "bar_start_at": {"type": "timestamp_tz", "timezone": "Asia/Shanghai", "nullable": false},
        "bar_end_at": {"type": "timestamp_tz", "timezone": "Asia/Shanghai", "nullable": false},
        "open": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "high": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "low": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "close": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "volume": {"type": "decimal_string", "unit": "shares", "nullable": false},
        "amount": {"type": "decimal_string", "unit": "CNY", "nullable": true},
        "provider_event_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "received_at": {"type": "timestamp_tz", "nullable": false},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "revision_id": {"type": "string", "nullable": true},
        "adjustment_basis": {"type": "enum", "values": ["unadjusted", "forward_adjusted", "back_adjusted", "total_return_adjusted"], "nullable": false},
        "adjustment_factor_version": {"type": "string", "nullable": true},
        "source_row_id": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      },
      "constraints": ["bar_start_at < bar_end_at", "low <= min(open, close) <= max(open, close) <= high", "volume >= 0", "bar interval must match versioned trading calendar"]
    },
    {
      "schema_ref": "a_share_bar_1d.v1",
      "dataset_type": "bars_1d",
      "primary_key": ["exchange", "code", "trade_date"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "trade_date": {"type": "date", "nullable": false},
        "bar_start_at": {"type": "timestamp_tz", "nullable": true},
        "bar_end_at": {"type": "timestamp_tz", "nullable": true},
        "open": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "high": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "low": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "close": {"type": "decimal_string", "unit": "CNY/share", "nullable": false},
        "volume": {"type": "decimal_string", "unit": "shares", "nullable": false},
        "amount": {"type": "decimal_string", "unit": "CNY", "nullable": true},
        "provider_event_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "received_at": {"type": "timestamp_tz", "nullable": false},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "revision_id": {"type": "string", "nullable": true},
        "adjustment_basis": {"type": "enum", "values": ["unadjusted", "forward_adjusted", "back_adjusted", "total_return_adjusted"], "nullable": false},
        "adjustment_factor_version": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      },
      "constraints": ["low <= min(open, close) <= max(open, close) <= high", "one row per exchange/code/trade_date"]
    },
    {
      "schema_ref": "a_share_calendar.v1",
      "dataset_type": "calendar",
      "primary_key": ["exchange", "trade_date", "session_id"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "trade_date": {"type": "date", "nullable": false},
        "session_id": {"type": "string", "nullable": false},
        "session_open_at": {"type": "timestamp_tz", "nullable": false},
        "session_close_at": {"type": "timestamp_tz", "nullable": false},
        "break_intervals": {"type": "array<time_interval>", "nullable": false},
        "special_session_reason": {"type": "string", "nullable": true},
        "effective_at": {"type": "timestamp_tz", "nullable": false},
        "first_available_at": {"type": "timestamp_tz", "nullable": true},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      }
    },
    {
      "schema_ref": "a_share_security_master_pit.v1",
      "dataset_type": "security_master_pit",
      "primary_key": ["exchange", "code", "effective_from"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "board": {"type": "string", "nullable": false},
        "security_type": {"type": "string", "nullable": false},
        "listing_at": {"type": "timestamp_tz", "nullable": true},
        "delisting_at": {"type": "timestamp_tz", "nullable": true},
        "effective_from": {"type": "timestamp_tz", "nullable": false},
        "effective_to": {"type": "timestamp_tz", "nullable": true},
        "published_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "status": {"type": "enum", "values": ["listed", "delisted", "not_yet_listed", "unknown"], "nullable": false},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "revision_id": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      },
      "constraints": ["effective_from < effective_to when effective_to is non-null", "include delisted instruments within declared scope"]
    },
    {
      "schema_ref": "a_share_security_status_pit.v1",
      "dataset_type": "security_status_pit",
      "primary_key": ["exchange", "code", "status_type", "effective_from"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "status_type": {"type": "enum", "values": ["ST", "risk_warning", "suspended", "resumed", "board", "listed", "delisted"], "nullable": false},
        "status_value": {"type": "string", "nullable": false},
        "effective_from": {"type": "timestamp_tz", "nullable": false},
        "effective_to": {"type": "timestamp_tz", "nullable": true},
        "published_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "revision_id": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      }
    },
    {
      "schema_ref": "a_share_price_limit_rules_pit.v1",
      "dataset_type": "price_limit_rules_pit",
      "primary_key": ["exchange", "code", "trade_date"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "trade_date": {"type": "date", "nullable": false},
        "security_type": {"type": "string", "nullable": false},
        "board": {"type": "string", "nullable": false},
        "limit_up_price": {"type": "decimal_string", "unit": "CNY/share", "nullable": true},
        "limit_down_price": {"type": "decimal_string", "unit": "CNY/share", "nullable": true},
        "rule_id": {"type": "string", "nullable": false},
        "rule_version": {"type": "string", "nullable": false},
        "effective_at": {"type": "timestamp_tz", "nullable": false},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "provider_id": {"type": "string", "nullable": false},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      }
    },
    {
      "schema_ref": "a_share_corporate_actions_pit.v1",
      "dataset_type": "corporate_actions_pit",
      "primary_key": ["exchange", "code", "action_id", "revision_id"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "action_id": {"type": "string", "nullable": false},
        "action_type": {"type": "string", "nullable": false},
        "announcement_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "record_date": {"type": "date", "nullable": true},
        "ex_date": {"type": "date", "nullable": true},
        "effective_at": {"type": "timestamp_tz", "nullable": true},
        "cash_per_share": {"type": "decimal_string", "unit": "CNY/share", "nullable": true},
        "share_ratio": {"type": "decimal_string", "nullable": true},
        "adjustment_factor": {"type": "decimal_string", "nullable": true},
        "factor_version": {"type": "string", "nullable": true},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "revision_id": {"type": "string", "nullable": false},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      }
    },
    {
      "schema_ref": "a_share_financial_statements_pit.v1",
      "dataset_type": "financial_statements_pit",
      "primary_key": ["exchange", "code", "statement_type", "period_end", "field_id", "revision_id"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "statement_type": {"type": "string", "nullable": false},
        "period_end": {"type": "date", "nullable": false},
        "published_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "revision_at": {"type": "timestamp_tz", "nullable": true},
        "revision_id": {"type": "string", "nullable": false},
        "field_id": {"type": "string", "nullable": false},
        "value": {"type": "decimal_string_or_null", "nullable": true},
        "unit": {"type": "string", "nullable": true},
        "currency": {"type": "string", "nullable": true},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      },
      "constraints": ["period_end is not a substitute for published_at or first_available_at"]
    },
    {
      "schema_ref": "a_share_moneyflow_pit.v1",
      "dataset_type": "moneyflow_pit",
      "primary_key": ["exchange", "code", "event_period_end", "measure_id", "revision_id"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "event_period_start": {"type": "timestamp_tz", "nullable": false},
        "event_period_end": {"type": "timestamp_tz", "nullable": false},
        "measure_id": {"type": "string", "nullable": false},
        "value": {"type": "decimal_string_or_null", "nullable": true},
        "unit": {"type": "string", "nullable": false},
        "provider_published_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "received_at": {"type": "timestamp_tz", "nullable": false},
        "revision_id": {"type": "string", "nullable": false},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      }
    },
    {
      "schema_ref": "a_share_dragon_tiger_pit.v1",
      "dataset_type": "dragon_tiger_pit",
      "primary_key": ["exchange", "code", "trade_date", "trigger_reason", "revision_id"],
      "fields": {
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "trade_date": {"type": "date", "nullable": false},
        "trigger_reason": {"type": "string", "nullable": false},
        "published_at": {"type": "timestamp_tz", "nullable": true},
        "first_available_at": {"type": "timestamp_tz", "nullable": true, "null_effect": "pit_unverified"},
        "revision_id": {"type": "string", "nullable": false},
        "seat_detail_status": {"type": "enum", "values": ["included", "not_licensed", "not_provided"], "nullable": false},
        "raw_record_hash": {"type": "sha256_hex", "nullable": false},
        "provider_id": {"type": "string", "nullable": false},
        "provider_version": {"type": "string", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      }
    },
    {
      "schema_ref": "a_share_decision_snapshot.v1",
      "dataset_type": "decision_snapshots",
      "primary_key": ["decision_id", "code"],
      "fields": {
        "decision_id": {"type": "string", "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "exchange": {"type": "string", "enum": ["SSE", "SZSE"], "nullable": false},
        "forecast_at": {"type": "timestamp_tz", "nullable": false},
        "feature_cutoff_at": {"type": "timestamp_tz", "nullable": false},
        "universe_snapshot_id": {"type": "string", "nullable": false},
        "universe_snapshot_sha256": {"type": "sha256_hex", "nullable": false},
        "candidate_status": {"type": "enum", "values": ["selected", "not_selected", "excluded", "unknown"], "nullable": false},
        "eligible": {"type": "enum", "values": ["true", "false", "unknown"], "nullable": false},
        "rejection_reasons": {"type": "array<string>", "nullable": false},
        "rule_version": {"type": "string", "nullable": false},
        "feature_spec_sha256": {"type": "sha256_hex", "nullable": false},
        "model_sha256": {"type": "sha256_hex", "nullable": true},
        "source_bundle_ids": {"type": "array<string>", "nullable": false},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      },
      "constraints": ["feature_cutoff_at <= forecast_at", "retain selected and rejected universe rows"]
    },
    {
      "schema_ref": "a_share_label_5m.v1",
      "dataset_type": "labels_5m",
      "primary_key": ["decision_id", "code", "horizon"],
      "fields": {
        "decision_id": {"type": "string", "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "horizon": {"type": "enum", "values": ["5m", "15m", "30m", "60m"], "nullable": false},
        "forecast_at": {"type": "timestamp_tz", "nullable": false},
        "target_at": {"type": "timestamp_tz", "nullable": false},
        "observed_through_at": {"type": "timestamp_tz", "nullable": true},
        "maturity_at": {"type": "timestamp_tz", "nullable": true},
        "label_status": {"type": "enum", "values": ["pending", "matured", "matured_missing", "source_incomplete", "outside_session", "ineligible", "ambiguous_path", "invalid"], "nullable": false},
        "missing_reason": {"type": "string", "nullable": true},
        "label_value": {"type": "decimal_string_or_null", "nullable": true},
        "label_class": {"type": "enum_or_null", "values": ["down", "neutral", "up"], "nullable": true},
        "label_definition_id": {"type": "string", "nullable": false},
        "target_bar_source_ids": {"type": "array<string>", "nullable": false},
        "target_bar_sha256": {"type": "sha256_hex_or_null", "nullable": true},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      },
      "constraints": ["forecast_at < target_at", "matured requires maturity_at and label", "matured_missing requires complete watermark through target_at"]
    },
    {
      "schema_ref": "a_share_label_multiday.v1",
      "dataset_type": "labels_multiday",
      "primary_key": ["decision_id", "code", "horizon"],
      "fields": {
        "decision_id": {"type": "string", "nullable": false},
        "code": {"type": "string", "pattern": "^[0-9]{6}$", "nullable": false},
        "horizon": {"type": "enum", "values": ["1d", "3d", "5d"], "nullable": false},
        "forecast_at": {"type": "timestamp_tz", "nullable": false},
        "target_at": {"type": "timestamp_tz", "nullable": false},
        "maturity_at": {"type": "timestamp_tz", "nullable": true},
        "label_status": {"type": "enum", "values": ["pending", "matured", "matured_missing", "source_incomplete", "ineligible", "invalid"], "nullable": false},
        "missing_reason": {"type": "string", "nullable": true},
        "gross_return": {"type": "decimal_string_or_null", "unit": "fraction", "nullable": true},
        "net_return": {"type": "decimal_string_or_null", "unit": "fraction", "nullable": true},
        "execution_status": {"type": "enum", "values": ["not_evaluated", "eligible_to_order", "blocked_t1", "suspended", "limit_locked", "no_trade", "rejected", "partial_fill", "filled"], "nullable": false},
        "label_definition_id": {"type": "string", "nullable": false},
        "baseline_id": {"type": "string", "nullable": false},
        "source_record_ids": {"type": "array<string>", "nullable": false},
        "row_sha256": {"type": "sha256_hex", "nullable": false}
      },
      "constraints": ["hold horizon counts exchange trading sessions, not calendar days", "net_return requires a versioned cost/execution model"]
    }
  ]
}
~~~

The registry's nullable first_available_at fields are permitted only to faithfully represent data gaps; null sets PIT status to unverified and blocks PIT performance admission. A provider must not replace unknown time with retrieved_at or published_at.

## Machine 准入语义检查（JSON Schema 之外）

验收器逐批执行并把错误列表写回 manifest 的 assessment.reason_codes。以下项目任意一个失败，不能标为 performance_eval_ready：

1. 所有 relative_path 在收件根目录内、文件存在、byte_size/row_count 与 manifest 一致、SHA-256 匹配；按 schema_ref 解析字段并核对 null count。
2. 所有记录键唯一：bar 为 exchange × code × trade_date × bar_start_at；日线为 exchange × code × trade_date；状态/规则按 code × effective interval；标签为 decision_id × code × horizon。
3. 时间全部带偏移；交易日和 bar 窗口按版本化交易所日历校验。5m 预期槽位按真实交易时段/半日市/停牌规则计算，不用固定每日根数。
4. PIT gate：每一个用于特征的源记录有 first_available_at，且 first_available_at <= feature_cutoff_at <= forecast_at。新闻或财报公告时间不能替代首次到达；供应商当前历史修订值若无 as-known 时间线，PIT=unverified。
5. 完整性 gate：按交易日、交易所、证券状态报告 expected/observed/missing bars；只有 complete_verified 水位证据覆盖 target_at，才可把缺少精确目标行写成 matured_missing。单纯存在较晚 bar 不能反证更早时段完整。
6. 标签 gate：每期限分开计 pending/matured/matured_missing/source_incomplete/outside_session/ineligible/ambiguous_path/invalid；逐期限记录 target_at 与 mature_at。5m、15m、30m、60m、1d、3d、5d 不合并成一个分母。
7. 证券池 gate：每个决策时点重建当时可知的上市/退市、板块、ST、停复牌、风险警示与有效涨跌幅规则；已退市证券必须包含在声明范围中。当前存活股票列表不满足此门。
8. 公司行动 gate：每个价格与收益标签明确未复权/复权规则和因子版本；如果价格调整可能穿越预测/成交窗口，按 frozen protocol 统一变换，保留 raw source values。
9. 多日决策 gate：候选、未通过行、正式研判快照和基线以 decision_id/证券/cutoff 完整关联。旧 backtest_recommendation 不得按代码近似关联正式研判 JSON。
10. 交易费用 gate 单列于预测 gate：费用、税费、滑点模型、撮合/未成交、涨跌停、停牌与 T+1 可卖数量版本清楚；没有盘口只能将 fill 标为 bar-level simulation，不得称为真实成交或已建模队列。
11. 许可 gate：local_storage、offline_research、model_training、derived_output_display、public_service、redistribution 分别需明确 allowed/prohibited/unconfirmed。任何本次用途是 unconfirmed，则性能评估阻塞；只读查看公开页面不等于获得数据许可。
12. 测试集状态 gate：每个历史日期标记 previously_viewed / exploratory / frozen_unseen / prospective。已看过、曾据以调参或门槛改动的时期不可标盲测。预登记 hash、模型 hash、特征/标签定义 hash 与 split hash 必须一并保留。

### 统计/时间范围声明

- 本规范只定义资料能否准入和怎样留下成熟分母，不给模型通过阈值。
- 60 个确认性交易日是 2026-10-22 的 5m 预登记项目门槛，不是通用统计保证；若用于该预登记，必须同时记录独立日期、覆盖交易状态和未见窗口依据。
- 信号评估分母按完全相同且成熟的决策行配对；交易日内多只股票、同股票重叠 horizon 均非独立观测。概率质量、方向覆盖、预测准确、点预测和交易 P&L 分开报告。
- 若确认性测试日期已查看，manifest 中 assessment.admission_status 最多是 exploratory_only；不得重命名为 blind test。

## 给数据供应方的精简交付清单

请先确认用途许可及字段/覆盖，不要先交 Token 或批量拉全量。

1. **用途与书面许可：**分别说明本地保存、离线历史回测、模型训练、派生预测/报告展示、公开服务和原始/派生数据再分发的许可范围、期限及条款版本。
2. **市场范围：**沪深主板、历史起止日期、年度/交易日覆盖，含退市证券；分列 SSE/SZSE、停牌、ST/风险警示、IPO/规则特殊期，不用当前上市列表代替。
3. **价格：**逐股票日线及连续 5 分钟 OHLCV/成交额；含区间开始/结束、时区、原始复权口径。询问是否可提供 1 分钟/逐笔；如可，说明构造 5m bar 的许可与规则。
4. **时间血缘：**provider event/publish time、首次可取得时间、客户接收时间、回补/修订时间与 revision ID；若历史 first_available_at 不提供，请书面明确并说明是否提供逐版本快照。
5. **完整性：**按证券 × 交易日列 expected/observed bar 数、停牌/无交易/供应商缺口/下载缺口原因及可验证 complete-through 水位。提供午休、半日市和临时交易时段规则。
6. **PIT 配套：**有效日期证券主表、上市/退市/板块/ST/停复牌状态、逐证券日涨跌停规则与价格、公司行动/分红/送配及复权因子版本、交易所日历和规则版本。
7. **非新闻特征（若需）：**财报实际披露时间与修订史；资金流定义、单位、区间、首次可得时间；龙虎榜事件发布日期/首次接口可见时间/历史修订。各数据产品单独报价和样例。
8. **成交效用（可选，独立报价）：**Level-1/Level-2 报价/逐笔成交授权，字段频率、时间戳和完整性；历史手续费税费版本、滑点或撮合数据。没有 Level-2 时请勿声称队列/盘口冲击可重放。
9. **交付样例：**先交沪深各两只的短时间样例，最好包括曾 ST、停牌、退市或复权事件日期；同时交字段字典、缺失报告、许可文本和 sha256。小样验收后再讨论全量。
10. **格式与资源：**CSV/Parquet/JSONL、编码、decimal 精度、批量/API 限额、频率、更新窗口、schema 版本和变更通知机制。

## 来源与对应关系

- 隔离副本：docs/research/data_source_coverage_and_intake_checklist_2026-10-22.md — 当前已接入/候选供应商、许可边界、数据包字段清单与小样建议。
- docs/acceptance/LAB_BASELINE.md — 隔离副本文件范围、生产数据只读聚合的出处与数据文件缺口。
- docs/acceptance/round2_intraday_sqlite_inventory_2026-10-21.md（生产报告，只读参考）— 两个库分开统计、5m 样本/快照行数、标签键计数和 source/run/成熟度字段缺口。
- docs/acceptance/round2_multiday_sqlite_inventory_2026-10-21.md（生产报告，只读参考）— 正式任务行数/通过组缺失、运行库日线频率、旧机会榜与决策 ID 不匹配。
- docs/acceptance/round4_intraday_t1_crossaudit_2026-10-21.md（生产报告，只读参考）— 双时钟、逐期限成熟/缺失状态、complete watermark 与执行分层。
- docs/acceptance/round4_multiday_readiness_crossaudit_2026-10-21.md（生产报告，只读参考）— PIT 股票池、公司行动、交易日历、费用/滑点与正式决策关联的硬阻塞。
- 本文只新增 manifest 文档；没有生成 manifest 实例、更新学习索引、访问生产数据库、运行测试、采集、训练或评分。

