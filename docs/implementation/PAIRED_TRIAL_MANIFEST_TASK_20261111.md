# W3 M0/M1 配对样本清单任务卡（2026-11-11）

## 目标与边界

为 M0 基线和 M1（增加 `industry_breadth_3d`）建立同一 T/B 交集的研究清单；不训练模型、不生成正式预测、不改 B1、五分钟、70/20/10、推荐或交易链路。

## 输入合同

- 两侧每行以 `anchor_at + instrument_id` 定位，必须携带 `target_version`、成熟标签 `label_sha256`、本侧 `row_sha256`、本侧 `feature_input_sha256` 和 `feature_available=true`。
- 标签版本必须等于预注册 `next_3_valid_stock_bars_v1`；标签哈希或成熟状态不一致时该键排除，不可用另一侧结果补齐。
- `shared_design` 保存共同 `fit_data_cutoff`、训练行集、验证/确认 roster 和 universe 哈希；缺失仍保留在 manifest 中，不能隐式生成。

## 输出与失败边界

- 输出确定性 `m0_input_sha256`、`m1_input_sha256`、`common_rowset_sha256` 和 `manifest_sha256`；输入乱序不改变这些集合哈希，重复键仍进入排除分母。
- `status=ready` 表示所有键均配对；`status=partial` 表示有配对但存在排除；`status=blocked` 表示没有可配对行或合同缺失。
- 输出完整 `m0_requested_n`、`m1_requested_n`、`union_key_n`、`paired_n`、`excluded_n` 和逐原因计数；不填零、不回退旧 revision。
- M0/M1 trial 校验要求共同训练/验证/确认/universe 元数据和共享字段完全一致；仅允许候选 feature/factor/set、interaction 和 pipeline code hash 有差异，且只有 M1 可包含 `industry_breadth_3d`。

## 文件所有权与禁止范围

- 代码：`analysis/research/paired_trial_manifest.py`
- 测试：`tests/test_paired_trial_manifest.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改生产 registry、正式 daily forecast、页面、推荐、交易或既有 T0-T7 合同。

## 本地验证（合成输入）

- `tests/test_paired_trial_manifest.py`：4 passed / 0 failed。
- 覆盖乱序稳定哈希、非交集完整排除分母、标签/特征不一致阻断、M0/M1 共享设计和 M1 因子边界。
- 未联网、未调用真实供应商/模型、未启动服务；不代表真实数据、授权、成熟标签或效果验收。

## 文件 SHA-256

- `analysis/research/paired_trial_manifest.py`: `B238C20A54BF345195EF7DCA9576C33ED414B7FDDF27EE45FA2E93EDD054576B`
- `tests/test_paired_trial_manifest.py`: `42F7A46CFB3A4E3F55387C9DD40992E23E118B967F90C6D05092A888887FF6D8`
- `docs/implementation/PAIRED_TRIAL_MANIFEST_TASK_20261111.md`: `9B6CBB4390D6BDF0A783F19D6A24A9CE8717E9FBFD7946C3C2CBA9E7E907D581`
