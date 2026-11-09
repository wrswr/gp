# C6 F4 扩展 Qlib 回测运行收尾（2026-11-02）

## 结论

扩展 F4 的隔离 Linux Docker/Qlib 运行成功完成，运行器退出码为 0，输出校验通过。冻结分母为 186,900 个日期/证券行，三个预测期限各保留完整分母，gzip 明细共 560,700 行，缺失/未成熟/不可评分样本保留在明细中。

本报告的状态仍为 **探索性历史回测，不构成正式预测效果验收**。样本来自公开 Qlib 数据，Qlib Alpha158/LightGBM 是比较基线；P3 是根据历史行情重新计算的回放分数，不是当时存档的真实预测。数据源的 PIT/复权/公司行动语义仍未得到独立证据确认。因此不能把本结果描述为 Lumo 线上预测准确率或实际可交易效果。

## 大文件与内存处理

- 公开数据集解压后 71,487 个文件、2,957,288,869 字节。文件 SHA-256 校验逐个以 1 MiB 块进行；完整数据树不会被整体读入内存。
- 约 12.9 MB 的 JSON 清单现在从文件对象解析，避免同时持有完整原始字节副本和解析对象。解析后的清单条目仍会保留在内存以执行路径/完整性比较。
- P3 JSONL 逐行读取；结果 JSONL 在 gzip 写入时逐行流出；压缩结果 SHA-256 也逐块计算。
- Docker 限制为 `--network=none`、只读根文件系统、非 root、只读数据/源码/输入、单次运行目录可写、2 CPU、5 GiB 内存、64 PIDs、7200 秒超时。
- 本轮运行期间抽样观察的最高容器用量约 2.26 GiB / 5 GiB；运行正常退出，没有 OOM。该数值是轮询观察的最高值，不声称是 OS 记录的精确峰值。

## 修复与测试

本轮首次尝试在 Qlib 加载数据后失败：`OneLabelDataset` 未暴露 Qlib `LGBModel.fit()` 所需的 `segments`。已在开发源码中透传 `dataset.segments`，并补充适配器测试断言。另将公开数据校验器改为文件流解析 manifest 和块哈希；runner 对 gzip 证据使用块哈希，避免 `read_bytes()` 将完整大文件一次性载入内存。

- F4 相关定向 Docker 单元测试：**15/15 通过，0 failures，0 errors**。
- runner `bash -n`：通过。
- 本次报告哈希、gzip 行证据哈希和冻结输入在 runner 校验及独立分块复核中一致。
- 最终一回合：`f8520980-610f-4c65-9582-c899c0d85783`；签名及当前源码/runner/数据哈希均由一次性 payload 绑定。
- 完整运行日志：隔离目录 `lab_tmp/portfolio_c6_20261031/f4_extended_2024-02_2026-08_20261102/runner-logs/f8520980-610f-4c65-9582-c899c0d85783.log`。
- 失败尝试均保留：此前 runner 环境/MLflow 路径失败，以及本轮 `e67e9591-eb83-47d2-a559-60ad3157ac2f` 的 `segments` 适配缺陷；其无效输出未计为通过。Docker 测试挂载遗漏导致的 setup errors 也未计入测试分母。

## 冻结输入和产物哈希

| 项目 | SHA-256 |
|---|---|
| 最终 run ID | `f8520980-610f-4c65-9582-c899c0d85783` |
| 审批 payload | `e94ba6deb9fb1a6591dc00454d733f01de8dc57cb445386aae54e124191f041f` |
| 审批签名 | `549df102bf559b18c4f0dbe81ab6b86d3da1e7120723b2b5a589d73965e8657d` |
| runner | `8ad9433728f132dc269adf4862d85c9a416a7ef79280823c50e9a0d6de5a944c` |
| Qlib evaluator | `4df6fcffc9bf1c76757fa36791e43deeb2e58a4bb249f970fe99d2d2a871e95a` |
| public-data verifier | `5b612d6fb2bf81d04d88a4b4dbe4f599cc8e0d833e283e3503e072544537f959` |
| intake manifest | `ec3c450ce17555a89cb657d3b80c5af12e196a75430864917b2cc63ae6965eba` |
| verified data tree | `f3f7efee0d37216788237516749afa32bcbc7097d1fdc8e06778ff137f241b6c` |
| data-integrity receipt | `399636a881ce377b3d7fad3fc3d85769b413c84866f76c8a7e20437d0d4b21a1` |
| frozen denominator | `3f7571aba10ec9fe47f3757b9278cd00b7bd9f70728975f84a5b7689d974b395` |
| P3 replay JSONL | `12b8cace7d560e15347c4006204c71f75707a7549dab71dc6ff4690a44544080` |
| result `report.json` | `69d74f784ea0ae5e5b18a8e7358bb39e75433479829f906c05f6f8d9bd7af1f9` |
| result `rows.jsonl.gz` | `48bb3bd81db9997f5223c26a6de0bf06e78ec77bc41eafa454ef1e4b5fc24c34` |

开发源码中的 evaluator、verifier 及测试已经位于 `E:\lumo-trade`。此开发目录没有 Git 元数据，因此这里记录的是文件级迁入/修改与哈希，不是 Git commit/merge。

## 结果摘要

全部指标仅针对 Qlib 数据集上冻结日期和同一批可评分样本。Rank IC 是逐交易日 Spearman 相关的均值；CI 按日期聚类 bootstrap。P3 使用 rank-only 指标，因为它是横截面 z-score，不能与收益率单位直接比较 MAE/RMSE。

| 持有期 | 请求行 | 同行可评分 | 保留为缺失/不可评分 | Qlib 方向命中率 | Qlib 日均 Rank IC（95% CI） | P3 回放日均 Rank IC |
|---:|---:|---:|---:|---:|---:|---:|
| 1 日 | 186,900 | 185,972 | 928 | 51.45% | 0.0533（0.0392 至 0.0676） | -0.0265 |
| 2 日 | 186,900 | 185,972 | 928 | 50.90% | 0.0409（0.0282 至 0.0536） | -0.0217 |
| 3 日 | 186,900 | 185,972 | 928 | 50.78% | 0.0334（0.0225 至 0.0446） | -0.0206 |

方向命中率略高于 50%，Qlib 日均 Rank IC 为正、随期限衰减，P3 回放 Rank IC 为负。这描述的是该数据集和研究代码的实验结果，不证明模型在 Lumo 当时可获得的信息上能预测这些结果。方向命中率也不是平台“研判准确率”。

## 下一步门

1. 由独立审查者复核当前 evaluator/source 哈希、指标定义、PIT/复权语义、缺失分母及结果解释；不能仅凭训练命令成功升级为正式效果验收。
2. 保持交易/组合能力不在本范围内。真实同期 Lumo 预测快照和合法、可审计的点时行情证据缺失时，不计算线上准确率。
3. 评审通过后，才决定是否继续 F5 只读/forecast-only 产品集成；不接订单、量化交易或组合执行。

## 开发树复验补充 — 2026-11-02

为确认当前开发树中的 F4 源码可复现，使用只读挂载 `E:\lumo-trade` 的 Linux 容器重新运行开发树 `tests/test_c6_f4_*.py` 定向单元测试：

- 命令入口：`/runner/run_tests.py`；开发源码挂载 `/src:ro`，测试脚本挂载只读；`--network=none`、只读根文件系统、非 root（UID 65532）、2 CPU、5 GiB 内存、64 PIDs，临时目录仅 `/tmp`。
- 镜像：`lumo-c6-f3-synthetic:libgomp-layered-20261101`，镜像 ID `sha256:1f8808cf926e7d386539a4728f0711f9d8b9c42a533bd6bf5b378e7640945b79`。
- 结果：**15 tests, 0 failures, 0 errors**；`F4_UNITTEST_SUMMARY tests=15 failures=0 errors=0`。
- 完整输出保存在隔离树 `lab_tmp/portfolio_c6_20261031/f4_extended_2024-02_2026-08_20261102/runner-logs/f4-dev-target-focused-20261102.log`，SHA-256 `23ed8a2b890ba2c04b8ffacCA60f9f939da5fe42579426a56f670840b2033bf6`。
- 开发树目标 evaluator/verifier 哈希仍分别为 `4df6fcffc9bf1c76757fa36791e43deeb2e58a4bb249f970fe99d2d2a871e95a`、`5b612d6fb2bf81d04d88a4b4dbe4f599cc8e0d833e283e3503e072544537f959`。
- Windows 主机 Python 的直接 pytest 收集因该解释器没有安装 Qlib，在导入阶段报 `ModuleNotFoundError: qlib` 并停止；这不是测试断言失败，不计入测试分母。相同开发树测试随后在上述 Linux 镜像内全部通过。

F4 代码与测试已在开发版树中，并有完整数据上的隔离执行证据及本次开发树定向复验。原始市场数据仍留在隔离数据目录：上游未声明清晰许可，且原始数据约 2.96 GB，不纳入开发源码/产品数据目录。该 F4 仍是探索性回顾研究；正式预测效果验收仍需独立确认数据 PIT、复权/公司行动语义及当时可用信息，不能用本回测代替线上预测准确率。

## F4 完整定向回归分母 — 2026-11-02

补齐 evaluator 既有前瞻合同套件后，在开发树只读挂载的同一隔离 Linux 镜像中，将所有 	ests/test_c6_f4_*.py 与 	ests/test_c6_forecast_quality_eval.py 一次性合并执行：**5 个测试文件、23 tests、0 failures、0 errors**。汇总标记：F4_DEV_FULL_FOCUSED_SUMMARY files=5 tests=23 failures=0 errors=0。完整逐项输出：隔离日志 lab_tmp/portfolio_c6_20261031/f4_extended_2024-02_2026-08_20261102/runner-logs/f4-dev-target-full-focused-20261102.log，SHA-256 $lh。

这确认 F4 evaluator/verifier/回放及现有预测质量 evaluator 的相关代码和测试已在 E:\lumo-trade 开发树中。原始 Qlib 数据和运行产物仍在隔离工作区，没有复制进产品树；代码验收与数据许可/分发是两个不同门。上游许可未确认，因此不把约 2.96 GB 原始数据作为开发版依赖或提交内容。完整数据运行已在前述批准的隔离 Docker run 中成功，结果哈希与分母见本报告上文。
