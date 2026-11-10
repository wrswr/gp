# R2 source admission gate 独立一致性审查

日期：2026-10-22  
范围：只读对照 source admission gate、BaoStock 既有审计/5m 输入合同、新闻前瞻试验方案及 worker1 当前 v1.1 SQL/检查脚本；最多列出五项可能影响准入、PIT 或成熟度的矛盾。未改他人文件、未访问生产、未运行测试。路径均相对项目根。

## Findings

### 1. 权限未知的 gate 状态与既有拒收语义不一致 — 高

- **证据：**`docs/acceptance/source_admission_gate_r2_2026-10-22.md:64,170,178-180` 将 permission=`unknown` 判为 `NON_EVALUABLE`；同一报告 `:189-201` 又因当前 manifest 限制把训练/生产/再分发请求判 `REJECT`。既有 [BaoStock 字段映射](baostock_field_intake_mapping_r2_2026-10-22.md) `:97-99` 把未确认授权定义为 `REJECT_RIGHTS_UNCONFIRMED`；[5m 输入合同](baostock_5m_bar_input_contract_r2_2026-10-22.md) `:177` 也把 rights `unconfirmed/prohibited` 列为包/用途拒收。新闻计划 `docs/research/pit_news_forward_validation_and_rights_plan_2026-10-22.md:38,45` 规定未获授权默认 blocked、当前无授权记录时不开采集。worker1 v1.1 的 `lab_tmp/specs/pit_news_forward_trial_v1_1.sql:26-32` 只存非空 terms hash 与二态 permission；`verify_pit_news_forward_trial_v1_1.py:63-65` 用固定占位 hash 建立授权样例。
- **风险：**调用方可能把“权限未知”当作可留在 `NON_EVALUABLE` 分母的普通样本，或把任意 64 位 hash/`allow_* = 1` 当成有证据的授权，造成用途误放行。
- **可验收修正：**把**请求准入状态**与**样本/标签状态**分开：未确认权限对该用途必须 `REJECT_RIGHTS_UNCONFIRMED`（不进入模型分母）；只有已授权 run 内的数据质量未知才可标 `NON_EVALUABLE`。准入记录须引用可校验的条款文件 hash、版本、授权主体/产品/字段/用途及证据 URI；占位 hash 应无法通过授权门。

### 2. 新闻派生特征可以早于来源捕获时间，造成 PIT 误放行 — 高

- **证据：**v1.1 `capture_event` 仅校验 `first_seen_at <= captured_at <= stored_at`（SQL `:49-61`）。`derived_feature` 只校验 `processing_ready_at <= stored_at`（`:118-131`）；其 rights trigger 检查权限时间，却未要求 `capture_event.captured_at <= processing_ready_at`（`:133-152`）。预测 gate 只要求 `processing_ready_at <= feature_cutoff`、`stored_at <= manifest.created_at`（`:289-302`）。新闻方案明确这几个时钟不同，且 `decision_at` 不早于 `processing_ready_at`（计划 `:38-40`）。
- **风险：**若写入一条 `processing_ready_at` 早于 `captured_at` 的派生特征，SQL 的预测 gate 仍可能允许其进入更早 cutoff 的预测，形成反事实时间穿越。
- **可验收修正：**在派生特征入库触发器增加 `capture_event.captured_at <= processing_ready_at`；若依赖正文，再要求对应正文 `stored_at <= processing_ready_at`。验证用例应尝试“ready 早于 capture / 正文存储”，两者均须硬失败；正常先捕获、后处理、再预测的顺序通过。`provider_available_at` 若为空，不得用它或 `publisher_published_at` 代替本地 `first_seen_at`/`captured_at`。

### 3. 5m PIT gate 漏检本地收取时刻，且 bar 时间枚举未对齐 — 高

- **证据：**gate `:80-83,99,169-173` 要求 `first_available_at <= feature_cutoff_at`，虽要求保留 `received_at`，却没有对“本系统当时可见”校验 `received_at <= feature_cutoff_at`；历史 as-known revision 也写成“所需时”才回放。5m 合同 `docs/acceptance/baostock_5m_bar_input_contract_r2_2026-10-22.md:38-48,121-123` 明确实际系统回放必须同时满足供应商首发和系统收取不晚于 cutoff，且 cutoff 后修订不能替换旧版。另 gate 使用 `bar_start/bar_end`（`:71-82`），5m 合同枚举为 `interval_start/interval_end`（`:38-40`），没有规范映射表。
- **风险：**历史供应商虽已提供、但本系统在预测后才收到的回补行可误进实际系统回放；不同枚举若被静默转换，可能把结束时间误读为起始时间或反之。
- **可验收修正：**实际系统模式要求 `first_available_at <= cutoff AND received_at <= cutoff`，并要求选取 cutoff 时已知 revision；缺历史 receipt/revision 时该决策 `NON_EVALUABLE`，回补只能标 `retrospective_only`。固定枚举映射 `interval_start ↔ bar_start`、`interval_end ↔ bar_end`；未知或冲突拒绝进入 PIT 评估。反事实“假设可调用供应商”必须是独立 estimand。

### 4. 逐行 hash 的字节语义互相冲突 — 中高

- **证据：**gate `:120-128` 把 `row_sha256` 定义为规范化字段/时区/小数/空值的 canonical row hash；5m 输入合同 `docs/acceptance/baostock_5m_bar_input_contract_r2_2026-10-22.md:48` 把 `row_sha256` 定义为原始记录字节 hash，并要求若另算规范化 hash 要分别命名、固定序列化。
- **风险：**同一字段可能因 CSV 换行/小数格式差异报出误拒收，也可能只验证规范化值而丢失原始行级证据。
- **可验收修正：**拆为 `raw_record_sha256`（原始记录字节）和 `canonical_row_sha256`（规范化字段），分别冻结编码、字段顺序、时区、小数和空值序列化；文件 SHA 继续覆盖原始文件。对一行仅改变空格/换行的样例，raw hash 应变化、canonical hash 是否变化按固定规范唯一确定。

### 5. 标签“成熟状态”与 outcome 类别混用，SQL 缺少成熟证据 — 高

- **证据：**gate `:143-160` 定义 `pending/mature/matured_missing/source_incomplete/invalid`；5m 合同 `docs/acceptance/baostock_5m_bar_input_contract_r2_2026-10-22.md:169,181,188` 使用 `pending/mature/no_trade/missing_data/non_evaluable`，并要求实际 `maturity_at` 与水位。新闻计划 `docs/research/pit_news_forward_validation_and_rights_plan_2026-10-22.md:60-62,109-111` 将 `up/neutral/down` 与 `no_trade/non_evaluable` 分开。worker1 v1.1 SQL `lab_tmp/specs/pit_news_forward_trial_v1_1.sql:359-383` 只有 `label_class` 和 `resolved_at`，没有 `maturity_state`、`target_end`、来源完整水位或 label hash。
- **风险：**`matured_missing` 可能被当成可评分类别或与 `missing_data` 不一致；SQL 中一个 `resolved_at` 可被误当成熟证明，即使目标窗口来源并不完整；`no_trade` 与未成熟也无法由该表区分。
- **可验收修正：**正交存储 `maturity_state` 和 `outcome_class`。`matured_missing` 只在完整水位覆盖 `target_end` 且目标应存在但缺失时映射到 `missing_data`；已证实无成交可为 `mature + no_trade`；来源未完整一律 `source_incomplete/non_evaluable`。Outcome 入库须绑定 target definition/version/hash、水位与真实 maturity time；仅 `mature` 且非 `no_trade` 的有效预测标签进入方向指标分母。

## 审查结论

当前 R2 gate 的总体 NO-GO 与既有 BaoStock 结论一致；以上是规格接口/门控语义的修正要求，不表示样本数据或模型已有新结果。优先修复 1、2、3、5；逐行 hash 命名也应在实现前统一。报告只供 lab 规格审阅，不授权采集、训练或生产使用。
