# P6 任务卡修订 2：点时边界、切分清除与完整分母

日期：2026-10-27（Asia/Shanghai）  
状态：修订合同；替代原任务卡中与本文件冲突的工程验收条款。原任务卡 `P6_TASK_CARD_20261027.md` 保持冻结、不改写。  
基卡 SHA-256：`D992EDFCB89A4D8F33449F206DF14C2C84D8F29B56E8EDFEE5748309387223EC`。

此修订源自 Worker 3/4 冻结前只读复核；不改变 P6 只做隔离研究、不得接入在线评分、不得触碰 P5/P7/P8/P9、无网络/安装/生产写入等边界。所有 worker 必须先 ACK 本修订，再继续工作。修订文件、实现和 review 重新完成并冻结前不得开始验收。

## A. 强制补充的输入合同

每个训练或评估样本行必须新增：

- `sample_origin_at`：该样本作出预测时真实可用的带时区时间；其日期应与样本 `trading_date` 对应。
- `label_end_date`：该样本目标所需的最后一个实际交易日。`daily_return` 的 h 期限目标按日历/交易日映射得到，不得用自然日加法猜测。
- `split`：只能是 `train`、`validation`、`confirmation` 之一。

`date_splits` 固定为 `train`、`validation`、`confirmation` 三个不重叠的闭区间，每项提供 `start`、`end`。三个区间必须严格按时间顺序排列；同一 `trading_date` 只能属于一个 split。每行样本必须落在且只落在其声明 split 的日期区间内。

可得时间校验改为逐样本：`available_at <= sample_origin_at`；`trading_date <= data_as_of.date()`；且数据截止、样本起点不得晚于批次生成/预测起点。声明可得时间晚于该样本起点一律 `FUTURE_AVAILABLE_AT` 拒绝，即使它早于当前批次起点也不能放行。

跨切分标签清除：标签结束日不得越过其所属 split 的结束边界；越界样本标成 `purged_boundary`，保留在请求分母并记录清除原因，不进入训练/校准/评估分子。任何训练/验证样本目标窗口接触确认区间，或 confirmation 日期/标签参与特征拟合、填补、筛选、调参时，拒绝整个研究任务。固定验证器必须确认所有证券在相同日期使用同一 split。

如果没有可信交易日序列，无法确定 h=1/2/3 的实际 `label_end_date`，必须拒绝/标记 `TRADING_CALENDAR_UNAVAILABLE`；不得用三个自然日代替。

## B. 完整计数合同

每次研究 run 和汇总产物都要提供不可变 `denominator_summary`：

```json
{
  "daily_return": {"requested": 90, "by_horizon": {"1": 30, "2": 30, "3": 30}, "valid": 0, "blocked": 90, "rejected": 0, "purged": 0, "missing": 0, "immature": 0},
  "cross_section_rank": {"requested": 30, "valid": 0, "blocked": 30, "rejected": 0, "missing": 0},
  "effect_status": "not_confirmed"
}
```

上述是合成工程验收的期望计数格式；状态分类必须互斥、可加总回请求数。有效数/已输出预测数不得替代请求分母。样例里的 90 和 30 来自冻结工程 fixture，绝非市场样本或准确率分母。对于单批次 runner，写每批次请求数及状态；协调者的 lab-only runner 汇总得到固定总数。

写文件失败时不得谎报已生成 manifest；runner 返回/抛出稳定错误码 `RUN_RECORD_WRITE_FAILED`，并把该失败记在仍可写的 lab-only 汇总中。若 P6 lab 也不可写，则明确标记无法留痕，不尝试写其他路径。

## C. 模型运行状态边界

Worker 4 指出当前 `qlib_runner.py` 没有训练/推理实现。Qlib 不可用及资源限制未强制使训练阻塞是合理的 fail-closed 行为，但 `MODEL_EXECUTION_NOT_IMPLEMENTED` 也必须明示为剩余功能阻塞。禁止因此宣称“P6 Qlib 模型已可运行”或效果已确认。本轮最多验收为 **P6 隔离适配/运行预检脚手架工程验收**；真正的 Qlib 训练/推理与效果确认保留待完成状态，另需有可信依赖、可强制资源的隔离运行环境及成熟点时数据后才解除。

## D. 复核及验收调整

Worker 3/4 需对修订后的最新实现重新审查并只写各自 review 文件；必须明确原 P1 已解决或仍存在。存在未解决 P0/P1 不得跑验收。协调者合成样本增加：可得时间晚于 `data_as_of`、晚于样本预测起点、同日跨 split、训练/验证标签越界、确认集泄漏、标签不成熟保留分母、依赖阻塞完整分母、输出文件写失败策略等用例。

仍执行“一次、单进程、串行”的冻结验收；修订轮的 adapter/runner/lock/reviews/fixtures/tests/guard/runner 哈希全部登记后方可运行。运行通过只说明适配/预检脚手架合同成立，不能代替 Qlib 模型训练推理验收或预测效果确认。任何修复需新修订合同及新轮次，不在同一轮内重跑。
