# W4 M0/M1 研究特征接线任务卡（2026-11-11）

## 目标与边界

将已经冻结的 M0/M1 配对 manifest 接到研究侧 feature-observation 行集；只读取调用方提供的账本行，不联网、不拟合、不生成正式预测，不触碰 B1、5 分钟、70/20/10、推荐、交易或正式评分。

## 接线合同

- 每个共同行必须按 `anchor_at + instrument_id` 读取精确 observation ledger revision，并核验 `record_id`、`revision`、`payload_sha256`、`created_at`、factor version、transform version、instrument/anchor 和 PIT availability。
- `feature_ids` 中任一因子缺失、重复、unknown、版本/时点/哈希不一致，该行拒绝；M1 缺 `industry_breadth_3d` 时不产生样本，不能填 0 或退回 M0。
- 结果携带 `requested_common_n`、`assembled_n`、`excluded_n`、逐原因分母和 `samples_sha256`；`formal_chain_touched=false`、`raw_score_eligible=false` 固定保留。

## 验收与限制

- 合成测试 `tests/test_paired_feature_assembler.py`：3 passed / 0 failed。
- 覆盖 M0/M1 研究行均可组装、M1 广度缺失阻断、观测账本哈希篡改拒绝。
- 未使用真实 provider/model、未启动服务、未训练模型；真实来源授权、PIT 数据、成熟标签和效果验收仍 `pending/unknown`。

## 文件所有权

- 代码：`analysis/research/paired_feature_assembler.py`
- 测试：`tests/test_paired_feature_assembler.py`
- 文档：本任务卡、`docs/implementation/DEV_FEATURE_ITERATION_PROGRESS_20261110.md`
- 不修改正式 assembler、daily forecast、页面或生产 registry。

## 文件 SHA-256

- `analysis/research/paired_feature_assembler.py`: `D36305F6B47AA4A4F408C338F5BE61847407641BCB0965E7A11B5AA13D1CF1BC`
- `tests/test_paired_feature_assembler.py`: `4AFA3E0E97767353D1D3CE72FEAEFF4693B4BCF8E4A23905281986CD75F6C107`
