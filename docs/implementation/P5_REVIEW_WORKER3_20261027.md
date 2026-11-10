# P5 Worker3 只读复核（2026-10-27）

## 范围与结论

本轮针对 W1 冻结的 `scripts/research_daily_forecast.py` SHA-256 `43ae09b95dc3befcba6cd41acbc2e76b96fdbb031786cc3ba031aa9759d4b2b7` 做只读复核。文件为 1,076 行、54,441 字节；复核起止 SHA 见文末。核对 split 顺序/半开区间、registration payload 绑定和登记时序、purge 对分母及误差/P0 指标的影响、Asia/Shanghai 日期比较、600460 lineage 与文件实测哈希、fail-closed 和 JSON 报告语义。未运行测试或脚本；只更新本报告。

**结论：本轮指定检查项通过静态复核。** 三段 split 有顺序和不重叠检查；注册载荷绑定 experiment、records SHA、factor version、date block 与固定指标/阈值/规则；validation/confirmation 缺 lineage 文件或 hash 时拒绝；records 文件字节 SHA 在 manifest 和注册载荷两处核对。target 跨块样本仍在完整分母、被误差评分和 P0 adapter 排除。日期按 Shanghai 时区比较。600460 已知 source/spec/windows hash 与本地冻结文件一致，登记值会与路径实测哈希比对。

## 指定项目复核

- **development / validation / confirmation 三段及顺序：通过。** 要求恰好三个命名块；每块须 `start < end`；半开区间之间不重叠（`:236-257`）。另要求 development、validation、confirmation 起点递增，且 `development.end <= validation.start`、`validation.end <= confirmation.start`（`:258-266`）。选择的 `date_block` 必须与对应 split 的 block_id 和范围完全相同（`:268-278`）。块可首尾相接，也可留 purge 间隔。
- **split_registration 绑定：通过结构与字段一致性检查。** `registration.sha256` 覆盖 canonical payload；payload 绑定全部 date_blocks 的 canonical SHA、当前 split/block、边界、anchor/purge 规则、experiment_id、records SHA 和 factor_version（`:279-307`）。固定 primary metric、horizons、direction threshold、meaningful improvement、tail tolerance、最低样本量/日期块数均必填并检查有效范围（`:308-324`）。
- **登记时序与可信度：时序通过，可信签署未实现且已明确披露。** validation/confirmation 的 `registered_at` 必须早于块首日的 Shanghai 午夜（`:325-332`）。无可信 attestation verifier；审计状态明确为 `declared_unverified_no_trusted_attestation_verifier`，全局 `effect_status` 仍为 `not_confirmed`，原因提示真实性需外部审计且未执行预登记改善检验（`:445-455, 792-794`）。因此结果没有把自哈希冒称为外部授权。可信签名/不可变时间戳仍是实际效果确认前的外部限制。
- **records JSONL SHA 双重核对：通过。** 实际读取 records 文件字节并与 manifest `input_sha256` 比较（`:229-231, 995-1000`）；注册载荷的 `records_sha256` 还必须等于同一 manifest hash（`:296-307`）。输出保留 manifest、records 文件 SHA 和核对说明（`:798-806`）。
- **lineage 声明与实测 SHA：通过，验证/确认 fail-closed。** JSON 报告分开输出 `manifest_declared_source_lineage`、`measured_source_lineage_sha256` 和验证状态（`:350-382, 447-455, 805-813`）。传入 `source_lineage_files` 时严格要求三个路径键，路径按 manifest 所在目录解析，逐个实际读取 SHA 并与声明 hash 对比；缺路径、缺对应 hash、文件不可读或 mismatch 都报错。validation/confirmation 必须同时有三项 lineage hash 和三项实测文件 hash，否则拒绝（`:356-382`）。`verified` 表示文件字节 hash 匹配声明值；registration 仍单独标为无可信 attestation，不表示外部授权。
- **600460 已知开发集 guard：通过。** 源/spec/windows 三个已知 SHA 固定于代码（`:35-38`）；命中任一已知 lineage 而 dataset_kind 非 development 即拒绝（`:343-349`）。另以 `code=600460, horizon=3, anchor<=2026-10-26` 拒绝已见历史窗口进入 validation/confirmation（`:431-437`）。这是普通 slot 的时间范围兜底；validation/confirmation 还必须提供 lineage 文件，不能省略 hash/path 来绕过。
- **Asia/Shanghai 时点比较：通过。** 带时区的 as-of 先转换至 UTC+08:00 再取日期（`:151-164`）；universe/input as-of 不得晚于 anchor（`:391-396, 470-472`）；登记时间亦转换至上海时区后比较（`:325-328`）。
- **跨块 label purge 与完整分母：通过。** anchor 必须属于被选块 `[start,end)`；`target_date >= end` 记入 purge keys（`:407-430`）。逐期限保留 `requested_slot_denominator`、purged 数及 purge 后 eligible denominator（`:748-766`）。`_is_effective` 排除 purge keys，因此 B0/B1/C1 误差配对不包含跨块标签（`:570-581, 688-736`）。
- **P0 factor adapter purge 过滤：通过。** CLI 仅把未 purge 的 requested slots 和对应 records 子集传给 `diagnose_factors`；如果全 purge，则不调用 adapter，并返回 `not_confirmed`（`:1003-1022`）。因此 IC/RankIC、分组收益和换手不包含跨界槽。`p0_factor_coverage` 是输入值可用率，按全部 requested rows 汇总并含 purge 槽（`:751-779`）；它是完整性覆盖而非因子效果统计。

## 600460 冻结数据身份核对

- `lab_tmp/600460_three_trial_20261026_source.json` 中 `data.code=600460`、500 根日线、观察范围 2024-09-27 至 2026-10-26；源文件 SHA-256 为 `E68F9515FA3104EEFABE833E4D7EF383C810045BF4BDCF0B22CC18A329E57D7D`。
- `frozen_spec.json` 的 `input_sha256` 与上述原始源文件 SHA 相同；声明 `horizon_sessions=3`、`primary_stride=3`、`minimum_past_returns=20`。生成器逐 anchor 建立 3-session windows，再以 `all_windows[::3]` 取 primary 子集。
- `all_mature_windows.json` 有 477 条，anchor 范围 2024-11-01 至 2026-10-21，target 范围 2024-11-06 至 2026-10-26。诊断标为 `overlap_descriptive_only.n=477`、`primary_nonoverlap.n=159`。窗口 JSON 每行无 code/ticker/exchange、horizon 或 stride 字段，身份依赖 source/spec/生成器哈希链。诊断说明 `data_as_known_at_historical_time=false`，因此它是开发材料，不是历史时点确认数据。
- 未找到该窗口转换成 P5 JSONL 后的快照；本复核不推测转换产物 SHA。当前脚本要求 validation/confirmation 提供实际 source/spec/windows 文件路径并核对 SHA。

## 限制

`split_registration_status=declared_unverified_no_trusted_attestation_verifier` 和 `effect_status=not_confirmed` 是正确且必要的限制。当前代码可以检查登记载荷自洽、登记声明时间早于块首日，以及 source lineage 文件字节与声明 hash 一致；它不能单独证明登记者身份、登记当时未回填，或数据提供方授权。取得可信签名/不可变登记凭据并完成预登记改善检验前，不能声称预测效果已确认。

## SHA-256

| 文件 | SHA-256 |
|---|---|
| `scripts/research_daily_forecast.py`（复核起始） | `43AE09B95DC3BEFCBA6CD41ACBC2E76B96FDBB031786CC3BA031AA9759D4B2B7` |
| `scripts/research_daily_forecast.py`（复核结束） | `43AE09B95DC3BEFCBA6CD41ACBC2E76B96FDBB031786CC3BA031AA9759D4B2B7` |
| `analysis/factor_diagnostics.py` | `28134F8511288449DEE870FEF8832B1CA4574E3D4E62F59942AD9EFD1A2A88AA` |
| `docs/implementation/P5_TASK_CARD_20261027.md` | `F5F8C375A9F4D8F2382F0C1964A39F844FBFE40A0049684396DAC2207D3DB43D` |
| `analysis/daily_forecast_service.py` | `89224520319890971892B3AA9D576B790CEDD9348460A8CAC8D239C9CC7D6F2F` |
| `analysis/factors/daily.py` | `83CA695BF3CE2D0A2B26248A384372B5D706B153ABC37F70E246D89570320A0E` |
| `analysis/factors/registry.py` | `FCF83B952E949F608C8604B54CDE3ED64E1A7E1E0D0C00842086880695554B43` |
| `analysis/quant_contracts.py` | `2E993552F7587EEE1EAB80150ED45E2C5492147C281DEDC3574F2783D020E76C` |
| `lab_tmp/600460_three_trial_20261026_source.json` | `E68F9515FA3104EEFABE8334E4D7EF383C810045BF4BDCF0B22CC18A329E57D7D` |
| `lab_tmp/600460_error_diagnostic_20261026/frozen_spec.json` | `F6D3FD3E0E7CC08889F1CFC0CD30E1FD80365E09BB6D8CDF922DC6875BD50B3D` |
| `lab_tmp/600460_error_diagnostic_20261026/all_mature_windows.json` | `B75E929953FE50AC77440E95EA6F4CFA20E50FE22295DD5A81E5494878095ADD` |
| `lab_tmp/600460_error_diagnostic_20261026/diagnostics.json` | `14363C7BB999167CAD7EBADE71B12A3BB6DAEDAE1E320397543A166975583561` |
| `lab_tmp/analyze_600460_errors_20261026.py` | `E35D33DA009E2C82695DBA0C3A5BACADD28828A420EEEDC0778D37685EC9691D` |
