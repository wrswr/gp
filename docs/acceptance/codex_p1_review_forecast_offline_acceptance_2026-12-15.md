# 当前批量研判与日线预测契约离线验收

日期：2026-12-15  
范围：仅更新离线测试与本验收记录。未修改生产业务代码、CI、调度、数据库、部署或运行配置；没有执行生产采集、写库或外部 AI 请求。

## 结论

已将引用已删除 `analysis.decision_framework`、旧 70/20/10 分数和旧预测历史概率的过期断言迁移到当前真实入口。回归覆盖研究因子隔离、`DailyReviewBatchService` 正式冻结、日线预测 POST 路由，以及批量结果对退役评分列的清除。

最终 Python 关联回归：**45 passed, 1 skipped**。唯一 skip 是既有 before/after 对照测试要求 `P2_BEFORE_ROOT`，当前环境没有该独立基线目录；测试自身报告原因，没有删除、禁用或改写该条件。页面脚本：两个均通过。

## 旧测试与当前契约的对应关系

| 原测试/断言 | 过期点 | 当前替代与验证 |
|---|---|---|
| `test_daily_factor_contract.py::test_d13_decision_passes_evidence_through_without_changing_legacy_fields` | 导入已经删除的 `analysis.decision_framework`，并要求继续返回旧 score/risk/coverage 字段。 | 新 `test_d13_research_factors_do_not_change_batch_risk_or_formal_freeze` 计算 `daily-p0-v1` 研究证据，比较加入与不加入该证据时 `build_review_context` 的风险、风险因子、警示及支持依据；实际调用 `DailyReviewBatchService.run`，验证冻结 QFQ 输入引用进入正式 runner 与归档。无候选模型时正式 runner 仍执行，候选状态保持 `no_output`，不阻塞正式 B0。旧评分字段不再生成。 |
| `test_daily_forecast_api_contract.py::test_legacy_decision_assessment_matches_frozen_before_oracle` | 读取已删除的 `decision_framework.py`，硬编码其 SHA 与 70/20/10 旧输出；源码哈希不是当前正式预测合同。 | 新 `test_current_daily_forecast_api_ignores_research_factor_payload_for_formal_snapshot` 对实际注册 POST 路由使用同一冻结行情，分别提交有/无研究因子载荷。对比正式预测输入引用/哈希、模型引用、目标日合同、预测 horizon 结果、review 与持久化状态，均相同；KG 候选如实为 `not_configured`，正式预测仍可生成，载荷不回流，且没有旧 score/framework。 |
| `test_batch_directional_score_propagation_regression.py` 的旧分/历史概率断言 | 依赖不存在的 `formal_factor_release_service` 和 `analysis.decision_framework`，并要求将旧综合分映射成“5日上涨概率(历史)”等字段。 | 改为当前 `_run_batch_analysis_job` 隔离回归：输入中故意带入旧综合评分、评级、未校准分、部分分及历史概率，断言保存结果会删除这些退役列、没有 `decision_assessments`，且候选未配置独立显示。证券简称与身份适配均用本地测试替身；行情 quotes 替身在任何外呼时立即失败。 |
| `review_home_regression.cjs` 的 `data-six-day-type` 与旧预测预览断言 | 当前页面将条件路径拆到 `lumo_conditional_scenarios.js`；实际表格用“实际日线/事后实际”，不再生成旧的 `data-six-day-type` 标记或调用旧 preview 来画未来路径。 | 更新为加载实际条件路径模块并提供完整合成 OHLCV、已知 QFQ 锚点和批次引用。核验三条实际日线、无同池排名时明确待核且不设主线、显示非概率/非逐日预测声明、无 `NaN/Infinity`、不调用旧预测 preview；另覆盖过期行情阻断和缺复权合同不画条件线。 |

## 执行结果

### Python

命令：

```powershell
$env:KRONOS_USER_DIR = 'D:\电子书\服务器\.pytest-user-contracts'
& 'E:\lumo-trade\.venv-intraday\Scripts\python.exe' -m pytest -p no:cacheprovider tests/test_daily_factor_contract.py tests/test_daily_forecast_api_contract.py tests/test_daily_review_batch_service.py tests/test_batch_assessments_regression.py tests/test_batch_directional_score_propagation_regression.py -q -rs --basetemp='D:\电子书\服务器\.pytest-review-contracts'
```

结果：`45 passed, 1 skipped in 13.77s`。skip：`tests/test_daily_factor_contract.py:280`，原因是 before/after 合同对照需要 `P2_BEFORE_ROOT`。未将该项计作通过。

### 页面

- `node tests/review_home_regression.cjs`：通过，输出 `PASS: current three-day comparison, concise B0-only rows, scoring-vs-collection status and lazy-loading for large batches`。
- `node tests/test_c6_daily_forecast_ui.cjs`：通过，输出 `C6_DAILY_FORECAST_UI_OK scenarios=12`。
- `git diff --check`（本次修改的测试文件）：通过；只有 Git 提示文本文件换行格式将来可能转换为 CRLF，没有空白错误。
- 在本轮目标测试文件、相关批量回归和页面回归中，`decision_framework`、旧源码哈希 oracle 与旧分传播断言已清除。

## 一次测试偏差与处置

第一次单独运行旧批量回归时，测试没有提供证券简称，当前批量入口因此调用 `WATCHLIST_SERVICE.quotes` 补简称；外部行情适配器出现连接超时（日志含 Eastmoney 与 Tencent `ConnectTimeout`），任务按身份核验失败退出。此次没有请求外部 AI，也没有取得/写入行情或写数据库，但它违反了本次“离线测试不外呼”的测试隔离目标。

随后修正测试：显式提供本地简称、将身份适配器替换为离线夹具，并把 quotes 替身设置成“如被调用即失败”。修正后的单测通过；合并最终回归的执行也通过。该初次超时保留在此记录中，不作为数据源故障结论。

## 未覆盖边界

- 本轮是隔离测试和模板/组件回归，不是浏览器连接生产服务的在线端到端验收，也未验证实时数据库内容。
- before/after P2 基线目录缺失，不能声称该比较已完成。
- 其他测试文件中如仍有历史功能或独立实验依赖旧模块，不属于本次已执行集合；后续应单独按当前合同迁移，不应恢复旧框架。
- 晚到 QFQ worker 接线仍按授权状态搁置；本次未重试、未绕行。
