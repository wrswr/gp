# A股前瞻持续证伪旁路设计与实现

日期：2026-11-03

## 范围与冲突隔离

当前“皇帝”窗口仍在推进 C6/F4 的来源、点时股票池和归档证据工作。本改动只新增离线旁路模块，不修改 C6/F3/F4/F5、现有采集器、数据库、预测服务、页面或供应商接入。项目已有五分钟影子采集和归档评估，本模块不再造采集器或预测档案。

新增文件：

- `research/ashare_forward_monitor.py`：假设卡和每日监控汇总的纯函数。
- `scripts/monitor_ashare_forward.py`：显式 JSON 输入的只读 CLI，只向 stdout 输出。

## 目标

把新逻辑的评估重心移到未来未见交易日：先冻结假设、版本、适用范围、目标、简单基准和护栏，再记录每日运行结果。监控只给出继续影子观察、关注或暂停复核等操作状态；它不自动调参、不替换正式模型，也不宣称预测有效。

## 假设卡合同

必填字段：

- `schema_version`：`ashare-forward-monitor-v1`
- `hypothesis_id`、`registered_at`、`model_version`、`feature_version`
- `scope`、`mechanism`、`expected_effect`
- `target_definition`、`baseline_definition`
- `horizons`、`expected_sessions`
- `guardrails`：`minimum_scored_coverage`、`minimum_scored_per_session`、`minimum_review_sessions`、`consecutive_breach_sessions`、逐指标 `max`/`min` 阈值
- `metric_definitions`：逐个说明单位与计算式，避免相同指标名代表不同口径
- 可选 `condition_buckets`：仅允许在冻结卡中预先声明的市场状态/波动分组

卡片的 canonical SHA-256 会进入报告。它用于发现文件内容变化，不证明注册时间、签名人、股票池或数据来源真实。

每日观测每个“日期 × 期限”一条，必须提供版本、带时区的最后预测时间、请求总数、四种状态计数（`scored`、`label_pending`、`source_missing`、`forecast_rejected`）、冻结卡声明的条件分类及指标字典。四种计数必须恰好等于请求总数。缺失日期保留为缺档；未到期日期由 `--completed-through` 排除在当前待交付分母之外。所有观测都需晚于假设卡声明时间，最后预测时间需落在对应的上海交易日内。

示例假设卡片段：

```json
{
  "schema_version": "ashare-forward-monitor-v1",
  "hypothesis_id": "volume-expansion-5m-v1",
  "registered_at": "2026-11-04T08:00:00+08:00",
  "model_version": "candidate-a",
  "feature_version": "features-a",
  "scope": "沪深主板；仅适用于预先定义的正常连续竞价时段",
  "mechanism": "放量可能反映短时参与度变化，预期只检验其对预定义目标的增量关系",
  "expected_effect": "对冻结基准的多分类 Brier 改善；不等于交易盈利",
  "target_definition": "按项目既定五分钟目标标签计算；标签及噪声带版本冻结",
  "baseline_definition": "同一目标、同一股票、同一日期的冻结类别先验",
  "horizons": [5, 15],
  "expected_sessions": ["2026-11-04", "2026-11-05"],
  "condition_buckets": {"market_regime": ["risk_on", "neutral", "risk_off", "unknown"]},
  "guardrails": {
    "minimum_scored_coverage": 0.8,
    "minimum_scored_per_session": 100,
    "minimum_review_sessions": 20,
    "consecutive_breach_sessions": 2,
    "metrics": {"brier_gain": {"operator": "min", "threshold": 0.0}, "interval_score_pp": {"operator": "max", "threshold": 1.5}}
  },
  "metric_definitions": {
    "brier_gain": "冻结基准的多分类 Brier 分数减候选模型 Brier 分数；正值表示候选更低",
    "interval_score_pp": "80%区间分数的逐样本均值先按交易日平均；单位为百分点，越低越好"
  }
}
```

## 市场状态切换建议的取舍

建议把状态识别先作为**分层观察和失效预警**，再考虑策略切换：

- 初期优先用可解释、当时可得的观测量描述风险偏好、风格相对强弱、成交集中度、市场广度和流动性；每个分组规则写入假设卡，保留 `unknown`。本模块按预声明状态输出分组均值和天数，样本不足时不作结论。
- HMM/GMM 可作为独立挑战者研究。潜在状态的事后命名容易形成故事；若使用全样本平滑状态，可能把未来信息带回过去。任何线上状态只能使用截至当时的过滤概率，并单独记录状态不确定性与切换频率。
- 1–2 周滚动因子收益很容易被短期噪声主导。先监控不同状态下的因子表现；冻结权重模型做挑战者比较，通过新的前瞻窗口后再讨论权重切换。监控器不会自动追涨最近有效的因子。
- 政策资讯要保留原文、来源、首次可用时间和事件类别。关键词/大模型情绪不能代替“超预期程度”；市场可能在正式发布前已定价。
- 波动率目标、仓位上限、止损和熔断属于组合/执行风险管理。当前项目的 forecast-only 范围不据此自动下单；固定 5% 回撤线也不能脱离账户、成本、流动性和持仓期限直接设为通用规则。

因此本轮新增状态分组监控，不增加自动因子加权、HMM/GMM 状态切换、新闻爬取或仓位控制。

上例阈值仅演示合同格式，**不是推荐的正式验收值**。实际运行必须先结合指标定义、当前产品目标和可接受的误报/漏报成本，由项目负责人冻结阈值。

## 状态解释

- `continue_shadow`：本监控区间未触发预设护栏，继续观察；不代表效果已确认。
- `watch`：出现单日护栏异常或应有的归档缺失，人工检查数据、市场状态和预测输出。
- `pause_and_review`：连续异常达到预设天数，暂停将该假设用于产品解释，复核原因；不自动更改模型。
- `insufficient_observation_window`：完整、无护栏异常的观察日尚未达到卡片所设最低数。
- 报告始终将 `effect_status` 标为 `not_confirmed`，并显式标记来源与注册时间未认证。

指标汇总先按日产生，再对日期等权平均，避免股票很多的某一天压过其它日期。预声明的市场状态分组只给描述性均值和覆盖日期数；模块不估显著性、不估净收益，也不把样本内探索结果升级为正式策略。

## 使用

将卡片和标准化观测保存为独立 JSON 后：

```powershell
python scripts/monitor_ashare_forward.py `
  --card hypothesis-card.json `
  --observations daily-observations.json `
  --completed-through 2026-11-05
```

读取适配器仍需按项目当前冻结归档合同单独评审。此模块不会自行访问 SQLite、供应商、模型服务或生产 API，也不会擅自把不同来源或不同标签口径拼接。

## 下一步运行纪律

1. 在第一条新预测生成前冻结完整假设卡，并把卡片哈希放到独立只增归档。
2. 冻结期内不改权重、特征、阈值、标签或股票池；新想法另建挑战者卡片与版本。
3. 每日核对完整请求分母、成熟标签、数据失败和护栏状态；市场状态分类必须使用当时已可用字段。
4. 先用一段影子运行确认流程和数据质量，再按预设窗口检查预测增量；若护栏触发先暂停和诊断，不在同一评估窗口内改参后重新报通过。
5. 交易效用还需另外评估 T+1、涨跌停、停牌、延迟、手续费、滑点、仓位和机会成本。这个模块只负责前瞻监控合同，不模拟成交。

## 当前限制

- 暂无生产接线；输入是调用方整理的每日摘要，来源真实性和时间戳真实性未认证。
- 现有影子采集结果目前不足以单独支持稳定性结论；新监控工具本身不会增加有效市场样本。
- 护栏是运维复核规则，不能替代预注册统计分析、独立样本外确认或实际交易效用评估。
