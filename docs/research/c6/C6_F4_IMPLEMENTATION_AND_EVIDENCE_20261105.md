# C6 F4 前瞻合同/评估器当前树复核 — 2026-11-05

## 结论与范围

当前工作树的预注册合同、成熟标签/完整分母合同、质量指标重算器和 Qlib probe 辅助函数定向测试 **35 passed、0 failed、0 skipped**。该结果证明列出的本地接口/指标合同用例通过，不证明模型效果。符合冻结口径的同期 Lumo 预测与成熟标签仍为 **N=0**；F4 状态必须保持 `not_confirmed`，C6 整体不能验收。

本次没有生成或回放预测、没有运行 Qlib/模型、没有访问真实行情或 production DB，也未修改 F4 源码。测试运行在隔离工作树和临时 basetemp，使用合成 fixture。

## 检查结论

- `c6_prospective_forecast_contract.py` 的用例覆盖冻结 horizon/目标合同、PIT membership 的逐时点分母、缺失/无效/未成熟状态留在请求分母、未来特征与 cutoff 拒绝、标签结束交易日、跨 split purge、退市事件证据、标签到达时间及 row hash 校验。
- `c6_forecast_quality_eval.py` 对每个 horizon 保留完整请求 snapshot denominator，将未评分原因分开计数；只对明确 `scored` 且 finite 的预测/标签重算 MAE/RMSE 和 zero-return baseline。无足够独立日期时 uncertainty 不估计，且方向准确率分母排除零方向并单列。
- `research_c6_f4_daily_qlib_probe.py` 这组测试只检查 Qlib 二进制序列偏移解码和确定性样本抽取，不运行训练/预测，因此不计作效果测试。
- 真实确认期的 252 交易日尚未开始；合成或历史回放不能填补同期预测及成熟标签分母。

## 当前树测试收据

命令：

```powershell
$env:PYTHONPATH="<working>\tests;<working>"
<working>\lab_tmp\ui-venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp <new-run>\temp --rootdir <working> `
  <working>\tests\test_c6_prospective_forecast_contract.py `
  <working>\tests\test_c6_forecast_quality_eval.py `
  <working>\tests\test_c6_f4_daily_qlib_probe.py
```

最终 run：`c6v3/run-f4-20261105/current-tree-01/`

- 结果：35 passed、0 failed、0 skipped；pytest 1.25 秒，进程 3.90 秒，退出码 0；1 个已存在的 anyio/pytest deprecation warning。
- 日志 SHA-256：`a9c732982f4eb486cbcf721d36712c5b903f068eba2737ea562a8dd9045db434`
- 计时文件 SHA-256：`a5df2f3529b091dd944fc3a1bd4ebfded6af6e2813ca60a45306bd6c50d9a467`

## 源码/测试 SHA-256

| 文件 | SHA-256 |
|---|---|
| `research/c6_prospective_forecast_contract.py` | `706433b005f21a552fc3d9e214a0cd1d281c67219055f6840e871e7c7af0a17c` |
| `research/c6_forecast_quality_eval.py` | `85f17f7dd700626bca4214525f1456406ffbbcdc19df644e4eb0c4248060433c` |
| `scripts/research_c6_f4_daily_qlib_probe.py` | `c6a5e86636ce07fef5eceb501b1f0b6238924a975771788041dbf10b659f68ef` |
| `tests/test_c6_prospective_forecast_contract.py` | `ed3816231cb17ede0cfe989c557eaa1d7708dfc5b3111ef9d9eec99571abe5f0` |
| `tests/test_c6_forecast_quality_eval.py` | `2e1312508aa58928beabe9a53d0c8b92cf479accc9126c32546c9f2f04508825` |
| `tests/test_c6_f4_daily_qlib_probe.py` | `65d417e1102650482cc7a05672a89c02a8525a0b07ecb46eec5610275ca25856` |

机器可读清单：`C6_F4_EVIDENCE_MANIFEST_20261105.json`。剩余 F4 门为真实可信输入、同期不可变预测、成熟标签及完整 252 交易日确认，不是本地单元测试可以替代的条件。
