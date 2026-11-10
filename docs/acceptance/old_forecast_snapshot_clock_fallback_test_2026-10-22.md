# R1/10：旧预测快照时间元数据回退回归

日期：2026-10-22  
范围：仅 `E:\lumo-trade-lab-20261022`；仅新增一项测试，未修改服务、预测目标、概率、标签或评分逻辑。

## 隔离证明

运行前的只读预检解析结果：

- SQLite：`E:\lumo-trade-lab-20261022\lab_tmp\r1-old-snapshot-20261022\data\isolated.sqlite`
- 用户目录：`E:\lumo-trade-lab-20261022\lab_tmp\r1-old-snapshot-20261022\user`
- 结果目录：`E:\lumo-trade-lab-20261022\lab_tmp\r1-old-snapshot-20261022\results`
- pytest 临时目录：`E:\lumo-trade-lab-20261022\lab_tmp\r1-old-snapshot-20261022\pytest-basetemp`
- pytest 依赖：`E:\lumo-trade-lab-20261022\lab_tmp\target-clock-ui-20261022\pydeps`
- `TUSHARE_TOKEN` 为空；所有测试串行，未启用 xdist。

预检断言所有解析路径都位于本轮 `lab_tmp` 内。测试内数据库 fixture 将 SQLite 切换到 `tmp_path`，该路径位于上述 pytest 临时目录下。

## 基线与改后结果

两次使用相同的测试命令：

```powershell
python -m pytest -p no:cacheprovider --basetemp "E:\lumo-trade-lab-20261022\lab_tmp\r1-old-snapshot-20261022\pytest-basetemp" tests/test_intraday_calibrated_model.py -q
```

- 基线：`19 passed in 2.98s`；串行单个 pytest Python 进程；命令墙钟 `15.79s`。
- 改后：`20 passed in 2.95s`；串行单个 pytest Python 进程；命令墙钟 `6.63s`。
- 前后使用同一隔离目录和同一测试命令；耗时差异主要在进程启动/环境运行时间，pytest 自身报告的测试时间相近。

## 真实差异

只修改 `tests/test_intraday_calibrated_model.py`，新增 `test_legacy_frozen_snapshot_missing_clock_metadata_is_enriched_on_read`（函数起始第 179 行）：

1. 通过现有服务生成并冻结一个 11:30 锚点预测。
2. 在隔离 SQLite 中移除该冻结 JSON 的新展示字段，模拟旧版快照，但保留原 `target_at`。
3. 再通过服务读取同一冻结预测，断言响应补齐 `13:05` 目标、95 分钟墙钟跨度、午休标记和严格墙钟 `11:35` 无交易K线状态。
4. 断言读取后快照 JSON 仍与读取前完全一致，证明兼容回退不改写历史冻结内容。

**生产代码差异：无。生产目录和数据库未访问、未修改。**

## 本轮边界

本测试证明服务层的旧快照读取兼容，不验证预测准确率，也不改变预测行为。本轮只完成分配的兼容性回归子任务；10轮计划中其他并行交付未在此报告中判定完成。

