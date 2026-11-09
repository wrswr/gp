# A股研判优化第一轮：条件规律与预测区间审计

## 目标、冲突检查和范围

本轮目标：在不与当前 C6 开发冲突的前提下，增加独立的条件分组、同样本区间比较工具及可复现测试，建立后续A股规律验证的入口。不是对全部系统优化的完成声明。

2026-11-03检查发现：聊天“皇帝”处于 active，最近正在同一 `E:/lumo-trade` 修改 C6 签名预注册/评估接线；“六部尚书之首”处于 idle。进程查询当时未发现命令行匹配 lumo/trade/calibrat/backtest 的 python/node/git/codex 进程；这不能证明没有其他编辑器或后续启动的进程。目录无 Git 元数据。未向其他聊天发送消息或中断其工作。

因此本轮仅新增独立文件，避开 C6 文件、应用配置、模型、数据库和服务。此前10月审计不直接代表11月代码；最新 C6 已实现部分归档与验证基座，本轮不重复建设其签名信任/确认性统计功能。当前产品计划为 forecast-only，交易效用只作为未来研究问题，不新增下单、组合或执行功能。

## 已实现

- `research/ashare_condition_interval_audit.py`：纯离线函数。
- `scripts/audit_ashare_condition_intervals.py`：显式输入文件 CLI，以独占创建方式写结果，不覆盖旧报告。
- `tests/test_ashare_condition_interval_audit.py`：手算区间评分、按日等权、缺基准/缺观测/缺条件组、输入迟到、预测晚于目标、重复样本、哈希变化和CLI测试。

同一协议内所有 case 对应同一目标定义、价格口径、候选和基准版本；混合期限必须拆成不同协议。case 含 code/anchor_at/target_at 和预定义条件类别，重复证券/锚点/目标拒绝。全部请求样本保留在分母，缺失结果、未成熟标签和拒判显式计数。只有候选、基准、真实值都有效的相同行才作配对比较。

指标包括两者的区间覆盖、宽度及 interval score。中心区间分数为：

`IS = upper-lower + 2/alpha*(lower-y)`（y低于下界）；高于上界时替换为`2/alpha*(y-upper)`；区间内只计宽度。alpha=0.2代表名义80%中心区间。越低越好；配对增益=基准IS-候选IS，正值表示候选较好。

先算每个上海交易日期内均值，再算日期等权均值。仍同时保留逐日样本数和完整分母，不把高度相关的分钟行当独立试验。全缺失日期不进入数值均值，因此必须与缺失计数一起解释。当前不估计置信区间、显著性或多重检验通过状态。

## 输入合同与运行

协议字段：schema_version=`ashare-condition-interval-v1`、data_kind（synthetic/retrospective/prospective_unverified）、registered_at、evaluated_at（均带时区）、hypothesis、target_definition、price_basis、candidate_version、baseline_version、alpha、condition_names、cases。

case字段：case_id、code、anchor_at、target_at、conditions（必须覆盖全部condition_names；未知值显式写unknown）。

观测字段：case_id、status（scored/label_pending/source_missing/forecast_rejected）。scored另需forecast_created_at、candidate_available_at、baseline_available_at、conditions_available_at、label_available_at、actual_pp、candidate_interval_pp及baseline_interval_pp。所有收益、上下界均为同一目标的百分比点，不是人民币价格。

candidate_available_at和baseline_available_at表示对应模型输入的最晚可用时间，连同条件输入必须不晚于anchor；预测生成须在anchor后且严格早于target，标签可用时间不早于target且不晚于evaluated_at。条件实际生成规则和历史成员证据仍需上游提供，不能事后按收益改组。协议中的registered_at只是声明；完整case/条件清单可来自后续冻结归档，哈希不能证明它事前已经存在。

调用示例（输入需自行由可信归档适配；当前未接生产）：

```powershell
.\.venv-intraday\Scripts\python.exe scripts/audit_ashare_condition_intervals.py --protocol protocol.json --protocol-sha256 <canonical-sha256> --observations observations.json --output new-report.json
```

canonical-sha256由模块digest函数生成，对JSON内容规范化后计算，不是原文件字节哈希。data_kind会进入报告；无论结果多好，effect_status始终not_confirmed。声明时间和哈希不证明来源真实、价格口径一致、权威股票池完整或具有组织预注册资格。协议Hash应另外冻结保存，本工具不代替C6正式审批。

## 后续优化顺序与可证伪假设

1. 核实数据：为正式归档编写独立只读适配器，逐项核对目标时间、实际标签、单位与基准输入，不使用线上失败后筛剩下的股票作为完整分母。
2. 冻结规则定义：放量延续、超跌反转、板块扩散、事件预期差各立独立协议；先固定特征计算、分组边界、期限、基准和失效标准，不依据本次结果挑最好组合。
3. 先研究量价：比较相对同一时段量能与后续风险的关系，按事前价格位置、板块相对强弱、涨跌停状态分组。不能把分组差异直接解释为吸筹/洗盘或因果。
4. 评分消融：以同日同池样本比较原评分和移除新闻/资金/角色后的候选。冻结70/20/10基线，不根据已看结果直接改正式权重；统一缺失规则，评分与覆盖率分开。
5. 复核概率/点位/区间各自增益；再由现有C6确认性评估链进行独立前瞻验证。组间结果是探索性结果，不自动升级为正式推荐。

## 验证与实际效果边界

只使用隔离合成fixture和临时目录。报告中的人工示例用于验证算术与分母，不能解释为真实股票效果或策略准确率提升。没有运行真实Kronos、抓取供应商行情、改变正式阈值或使用生产数据库。

下一阶段真实规律验证依赖实际归档的语义和可用数据。没有相应证据时保留未确认状态，不用合成数据填补真实性缺口。
