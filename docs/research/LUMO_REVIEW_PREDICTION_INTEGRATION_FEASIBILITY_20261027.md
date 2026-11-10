# Lumo Trade 研判与预测能力整合可行性及实施方案

日期：2026-10-27（Asia/Shanghai）  
版本：v1，可实施设计。状态：方案交付；尚未按本文件实施代码、安装资源或产生新预测成绩。  
适用项目：`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`。下文代码路径均相对此根目录。生产 `E:\lumo-trade` 保持只读。

依据：原W0—W7技术方案、10月26日因子/Qlib/Skill方案v3、GitHub资源比较、600460误差审计及10月27日现有调用链只读复核。

## 1. 决策与交付目标

**可行。采用平台统一数据与证据合同，将现有研判、三日预测、盘中预测接到共用的因子、模型、区间、解释和审计接口。**

首期实现六项能力：

1. 同一份有来源、有截止时间的数据生成研判与预测，数据失败时有明确原因。
2. 研判显示因子证据、模型排序和影响因素，保留各自的目标与验证状态。
3. 三日曲线分别预测未来第1/2/3交易日，允许不同期限给出不同方向。
4. 各期限提供可校准区间，报告真实覆盖率及区间宽度。
5. 每次预测留存原值，后来按期限与真实K线对照。
6. 用同一研究/审计程序验证候选，稳定后封装两个Skill。

资源按职责接入。Qlib做离线研究；Alphalens或Diagnostic做因子诊断；MAPIE做区间候选；LightGBM贡献接口做解释；日历和表格校验补时间与输入可靠性。重复框架设置替代关系，不能让它们同时决定同一字段。

本地实现完成、实验有效、客户默认启用、生产发布分别验收。当前没有证据承诺某个未来准确率或利润。

## 2. 能力与资源的最终安排

| 能力 | 首期技术选择 | 替代/后续资源 | 进入业务逻辑的方式 |
|---|---|---|---|
| 行情获取与标准化 | 现有来源优先级、`ohlcv_fetch.py`、K线服务 | 原有可用行情源 | 每次请求按客户配置选择与回退，统一单位/复权/截止 |
| 表格质量 | 现有校验加统一规则集，研究批次评估Pandera | 直接pandas校验 | 只有满足任务必要字段的数据进入对应因子/预测 |
| 交易时间 | 现有calendar仓储与来源版本，exchange_calendars辅助 | 对应交易所公开安排/业务源 | 显示已确认交易日，解析预测目标；不凭日历声称个股K线完整 |
| 因子计算 | 平台确定性P0因子，复用已存在指标 | 经验证后增加P1/P2 | 研判、训练、推理使用同一公式版本 |
| 因子诊断 | Alphalens Reloaded适配器 | ML4T Diagnostic二选一 | 生成按日IC、分组、换手与覆盖报告，决定候选资格 |
| 多股模型 | Qlib + LightGBM，独立离线环境 | 相同合同的简单回归基准 | 输出同日同池rank_score，先在研究区呈现 |
| 三日点预测 | 旧规则复现、零收益基准、收缩候选；固定三期限回归 | Qlib三期限模型；skforecast可替换实现 | 输出三个独立累计收益目标，统一服务计算价格 |
| 收盘区间 | 按期限的简单残差分位数基准 | MAPIE时序区间候选 | 中心线固定后比较校准方法，使用已成熟残差 |
| 解释 | 规则贡献；LightGBM内置pred_contrib | SHAP高级分析 | 解释真实模型输出，字段携带目标和单位 |
| 统计审计 | 现有配对日期块方法 | arch独立核对 | 判断误差改善可信程度，防止仅凭局部案例晋级 |
| 漂移观察 | 滚动MAE、区间覆盖和输入分布 | River影子告警 | 有足够成熟日期后监测，不自动改模型 |
| 通用时序模型 | 保留统一模型适配接口 | Chronos限额对照 | 具体权重与前瞻证据满足后才形成候选 |
| TimesFM | 当前3.0下载权重不进入商业生产清单 | 核验可用许可的版本或其他模型 | 不作为当前工程完成条件 |

上述资源已在前两份报告中逐项核验；官方依据集中在本文第14节。首次安装选定版本后仍需验证环境与API，源码可行不等于本机已跑通。

## 3. 目标架构及请求流

```mermaid
flowchart TD
  UI[快速研判 / 历史回看] --> ORC[统一研判编排服务]
  ORC --> DATA[现有来源选择 / 标准化 / 数据合同]
  DATA --> SNAP[冻结输入及截止时间]
  SNAP --> FACTOR[共用因子计算]
  FACTOR --> RULE[现有研判与风险证据]
  FACTOR --> RANK[冻结的多股排序模型]
  FACTOR --> PRICE[三日逐期限模型]
  SNAP --> MINUTE[既有盘中期限模型]
  PRICE --> BAND[各期限区间校准]
  RANK --> EXPLAIN[规则或模型贡献解释]
  PRICE --> EXPLAIN
  RULE --> RESULT[统一结果合同]
  BAND --> RESULT
  EXPLAIN --> RESULT
  MINUTE --> RESULT
  RESULT --> LEDGER[预测快照 / 标签 / 复盘]
  RESULT --> UI
  LEDGER --> AUDIT[统一审计程序 / Skill]
  EXPORT[冻结历史数据与特征] --> TRAIN[离线Qlib / 因子诊断 / 校准]
  TRAIN --> REGISTRY[候选模型与证据登记]
  REGISTRY --> RANK
  REGISTRY --> PRICE
```

请求处理顺序：解析股票、时间模式和来源配置→检查线上数据获取→验证必要字段→冻结输入→计算可用因子→调用已登记模型→记录预测→组织展示。数据失败在模型之前终止，返回精确来源及原因，不返回上次研判冒充本次结果。

离线训练不在用户点击路径中运行。已训练模型的推理与结果读取留在业务服务适配层；诊断器、Qlib和训练环境不可用时，不影响普通行情和已稳定模型入口启动。

## 4. 数据合同：先保证各模块分析同一件事

### 4.1 输入身份与时间

每份输入记录：`code / exchange / period / request_at / data_as_of / last_bar_at / received_at / provider / adjustment / unit_version / batch_id / input_hash / completeness / provisional`。

`request_at`与接收时间是实际发生时间；`data_as_of`是可用于本次分析的信息截止。历史回看独立记录历史截止及今天生成时间，标记为 `retrospective_reconstruction`；当时真实留存的记录才是 `prospective`。历史行情今日可补取，过去真实接收版本若没有记录不能凭今天的数据重建为事实。

现有平台授权按用户确认配置使用。实际失败分为401/403、缺凭据、超时、供应商空结果、格式/单位不符、字段覆盖和版本不明；每种原因有单独代码。授权状态不能替代真实获取结果，也不把网络或格式问题笼统归为未授权。

### 4.2 获取和缺失处理

在线当前研判按用户要求检查线上数据；指定源及允许的回退源均失败则 `data_status=unavailable`，终止本次分析，页面不保留旧结论。历史模式显式使用对应历史合同；不偷偷把当前缓存改称实时结果。

必要行情字段成功但可选财报/资金/指数缺失时，只停受影响的因子，显示覆盖与原因。价格、日期或复权不满足当前模型合同则该模型不运行，普通有效事实仍按页面合同显示。amount全零不推导VWAP，缺失不填成有效零。

OHLC采用同一复权；成交量与金额采用既有标准单位。收益标签与图上价格都要引用同一价格基准；公司行动导致不可比时单列，不能当成普通市场跳空训练。

### 4.3 开市与时间轴

市场休市/盘后不是普通个股研判拒绝条件。显示“行情截至、生成时间、最近已确认开盘日”。目标日由已核验的对应市场日历解析；年份越界或来源冲突则显示第N个交易日及日期未确认。

交易所日历、证券停复牌、K线完成水位是三类证据。日历库只补第一类，不能把unknown证券时间线改成trusted。盘中模型继续遵循其原先交易分钟/墙钟及输入新鲜度合同。

## 5. 研判逻辑具体怎么加

### 5.1 新增统一量化证据对象

新增 `QuantEvidence`，由平台计算与模型适配服务构建，包含：

```text
input_ref, feature_version, coverage, missing_reasons,
factor_values[], factor_diagnostics_ref,
market_context, rank_signal, forecast_ref,
explanation, evidence_status
```

首批因子固定为3/5/20日收益、20期均线偏离、ATR14/close、20期对数收益波动。公式、窗口是否含当期、标准差自由度、缺失规则写入注册表。P1量价形态与指数相对收益逐组验证；财务与新闻PIT合同满足后再加入历史训练。

`analysis/panel/features.py` 和 `analysis/decision_framework.py` 都消费这份证据，避免相同因子在页面、规则和模型里分别实现。已有规则计算逻辑迁移时先保持输出一致，并保留版本对账。

### 5.2 Qlib信号接入与70/20/10的关系

第一阶段：`build_decision_assessment`返回原研判及独立 `quant_evidence`，页面增加“量化研究信号”。它可以显示排名、风险和与原结论的分歧，但不凭模型名称获得正式推荐资格。

第二阶段：只有排序信号完成确认后，才注册一个合成实验，将它放入现有“技术/量化证据”子维度，比较“旧框架”与“仅替换该子维度”的完整链路。70/20/10和其他子维度保持本次实验冻结；不把原技术指标与使用同一指标的模型预测重复加分。若只获得预测收益改进而没有排序证据，不能自动改综合排序。

合成器权重、缺失处理与分数映射必须是有版本的配置，在训练/验证阶段确定后冻结。缺模型时按已登记的服务策略处理并显示覆盖，不临时归一化成“信息齐全”分数。用户可查看各维度原值及覆盖，规则排序继续标注其真实验证状态。

### 5.3 同日股票池必须固定

rank_score与百分位引用完整的 `universe_id / universe_as_of / universe_hash`。用户只查询一只或十只股票时，不能仅在这次请求股票内重新计算百分位，造成同一股票的等级随查询同伴变化。

模型使用预先冻结、适合任务的同日股票池；需要市场截面处理时先有完整截面快照。没有合格股票池只展示未比较的原始模型分数，不展示“全市场前X%”。历史股票池包含当时上市状态，避免只用今天仍存续股票。

### 5.4 解释与新闻事实

规则输出具体触发证据；LightGBM输出基准项和特征贡献。解释必须携带模型哈希、因子版本、期限和单位，贡献与模型输出可对账。因子相关性影响贡献分配，不能写成真实行情因果。

现有 `quick_review_llm_service.py` 只根据事实与贡献对象生成可读说明，保持来源引用，不修改数值、补猜缺失消息或生成无依据概率。模型贡献与公告/行业事件证据分别呈现，不能把量价预测自动转换成新闻原因。

## 6. 三日预测逻辑具体怎么改

### 6.1 服务端统一入口

增加 `analysis/daily_forecast_service.py`，先复现现有前端漂移公式，再让页面和离线审计调用同一入口。前端 `renderThreeDayScenario` 改为渲染已计算数据，不再自行训练、校准或推理。

收盘版本冻结 `y_h=C[t+h]/C[t]-1`，h=1、2、3。返回三个累计收益及 `price_h=anchor_price*(1+return_h)`。允许第一天上涨、第二天下跌、第三天反弹；这些点是各目标日收盘估计，不能伪装成预测出的日内OHLC。

盘中未完成日线另标provisional；首期收盘模型使用已完成且满足输入合同的最后日线。当天盘中行情与资讯仍可用于适用的当前研判，但须显示与收盘预测不同的截止。盘中起点的三日模型若实施，另注册目标版本。

### 6.2 固定实验序列

| 版本 | 中心线/模型 | 单项问题 |
|---|---|---|
| B0 | 三期限0收益 | 是否优于维持起点价 |
| B1 | 当前漂移公式 | 迁移正确、保留当前基线 |
| C1 | B1漂移乘预注册λ | 抑制外推能否减少误差 |
| M1 | 同P0输入的三期限简单回归 | 少量因子是否有增量 |
| M2 | Qlib/LightGBM分别预测三个期限 | 非线性模型是否优于M1和基准 |

λ候选按前版方案限额登记。M1/M2使用相同股票/日期/特征/目标，并记录训练损失与评估指标。若Qlib版本的LGBModel使用MSE训练，报告其与主要MAE评估目标的区别；更改训练目标属于另一个实验。

Qlib默认标签和标签标准化不能直接用于原始收益。`daily_return`保留原始收益量纲；`cross_section_rank`单独训练和返回分数。每次只查询一个股票时不能临时对这个股票做横截面标签标准化。

三期限可用三个单目标模型实现；skforecast仅作为同合同的替代实现比较。预训练模型采用同一接口留扩展点，首期不因其加入而扩大完成范围。

### 6.3 中心线与区间独立

固定中心线后，比较当前区间、简单残差分位数、MAPIE候选。按h分别校准，使用校准时刻已成熟的残差；h=3结果未成熟不得更新h=3校准器。跨股票合并需固定尺度与分组，按交易日期验证依赖。

返回 `interval_target=close / nominal_coverage / lower / upper / calibration_n / calibration_as_of / interval_method_version`。缺足够校准证据时显示未校准情景；不把±1σ直接标成80%可信区间。

第一版区间含义是各目标日的边际收盘范围，不表示整条三日路径同时具有相同覆盖。真实日内高低范围若要预测，需独立目标和标签，不能用收盘带代替。

## 7. 五分钟与盘中期限怎么接

首期将现有 `webui/services/intraday_prediction_service.py`、`analysis/intraday_calibrated_model.py` 的结果映射到统一展示和审计外壳，保留原特征、期限、模型哈希及输入新鲜度合同。

可立即获得的共用能力是状态说明、原预测引用和成熟结果复盘。日线rank_score不进入盘中概率，日线ATR不直接替换已有波动分档，避免特征版本与模型不匹配。

后续如要改善盘中模型，注册独立数据与实验：按5/15/30/60分钟分别计算Brier、log loss、方向覆盖/命中和点误差；MAPIE只作为对应期限区间候选，使用真实已成熟盘中标签。盘后展示历史盘中预测不倒造新的“过去预测”。

## 8. API、快照和缓存

### 8.1 API接入位置

已确认现有Robyn入口为 `webui/robyn_app.py`，包含 `/api/stock-kline/:stock_code` 与 `/api/intraday-review/:stock_code`；综合研判主要在 `webui/core.py` 调用 `build_decision_assessment`。接入应复用这些服务层，避免在Robyn和兼容入口各写一份模型逻辑。

新增服务接口建议：

```text
ReviewOrchestrator.review(request) -> ReviewResponse
DailyForecastService.predict(input_snapshot, model_ref) -> ForecastSnapshot
FactorService.compute(input_snapshot, factor_set_ref) -> FactorFrame
FactorDiagnosticsAdapter.analyze(frozen_factor_data, labels) -> DiagnosticReport
IntervalCalibrator.predict(point_result, calibration_ref) -> IntervalResult
PredictionAuditService.score(forecast_refs, label_batch_ref) -> AuditReport
```

以上为拟实现接口，不是当前已存在API。需要新增日线HTTP路由时，在同一Robyn入口注册，并调用上述服务；先核对现有任务协议，再确定最终URL，防止方案与真实路由脱节。

### 8.2 响应合同

```text
schema_version, request_id, code, analysis_as_of, generated_at,
data_status, input_ref, missing_reasons,
review:{legacy_assessment, quant_evidence, coverage, validation_status},
daily_forecast:{forecast_id, origin, anchor, horizon_results[], model_ref},
intraday_forecast:{existing_run_ref, horizon_results[], applicability},
explanation:{method, contributions, citations, output_unit},
audit_ref
```

每个期限记录 `target_horizon/target_at/point_return/point_price/interval/label_state`。概率、历史频率、排序分数、收益估计分别命名，禁止一个 `success_rate` 混装多个口径。

### 8.3 存储和幂等

复用现有行情数据库与输入引用。日线快照使用独立 `daily-forecast-v1` 命名空间，复用JSONL序列化、锁和追加写基础设施。W4策略净收益服务不直接评分日线价格，不伪造net_return或成交成本以通过校验。

预测创建后不可变；pending写状态事件，成熟标签及修订保留版本、替代关系和来源。旧预测、当时原始评分和修订后评分均可查询。

同一请求重试以request_id及输入/模型/目标合同哈希幂等；输入或模型版本变化生成新forecast_id。缓存键包含来源、数据版本、截止、因子/模型/目标版本；缓存可减少重复计算，不能跳过客户要求的当前线上获取检查。

## 9. 模型和证据准入

模型状态：`experimental → shadow → validated → retired`，每次转换记录证据。固定注册表包含任务类型、适用证券/周期、训练截止、模型/因子哈希、目标定义、依赖版本、校准引用和确认报告。

`validated`只对声明的任务、股票范围、期限和数据条件有效。预测表现通过不自动打开策略推荐门；策略收益仍需交易规则、成本和执行证据。候选训练结束不能自动更换客户默认模型。

Qlib环境、诊断器与业务环境各自锁依赖。LightGBM按可信本地产物加载，业务请求不执行陌生模型携带代码。禁用候选或回退模型引用不改变历史快照。

Alphalens和Diagnostic选择一个主诊断器。Diagnostic当前源码Python要求较高，单独评估环境；如果不能低成本接入，使用Alphalens及现有验证器继续交付。第三方工具改变版本后必须核对标签与指标合同。

## 10. 验收合同

### 10.1 工程验收

先固定10只日线股票、3个预测起点和3个期限，共90个股票×起点×期限槽位，作为页面/API/离线一致性与异常处理样本。股票名单、日期、数据批次在实施首次运行前冻结。这个小样本只验证工程，不用于声称预测准确率。

必测：正常行情、全部源失败、可选字段缺失、复权冲突、日期缺失、停牌、金额全零、未来数据污染、标签未成熟、同请求重试、模型不可用、缓存输入更新、标签修订及兼容旧W4记录。

通过标准：相同输入/模型结果一致；过去预测不受后来输入变化影响；失败不返回旧判断；任何缺失有精确原因；来源失败与模型未验证不混淆；原有稳定功能启动与结果可对账。每包实现后验证当前包，再做一次固定集成回归，避免积累到最后才发现接口不一致。

### 10.2 研究验收

1. 已看过的600460窗口作为开发集。训练、校准、验证和确认按日期隔离，同日股票放同一集合；标签区间跨界样本清除。
2. 主指标为三日收益误差 `MAE_pp=100*mean(abs(predicted_return-actual_return))`，分母是该期限有效股票×起点数。另报人民币误差、RMSE、尾部误差。
3. 与B0、B1相同样本配对。按共同日期块计算改善区间；最低有意义改善δ、样本量、块长和尾部退化容忍值在确认前登记。
4. 同时报全部请求中的输出覆盖、输入缺失和标签未成熟数量，不能只保留容易预测的样本。
5. 方向报告命中数/有方向成熟数及方向覆盖；区间报告覆盖、宽度和区间评分；排序报告日级IC/RankIC、分组表现和换手。
6. 未达到登记条件则“未证明改善”，不进入默认版本；外部数据不足列责任字段与重审条件，不降低门槛。

因子排序验证、三日点误差验证、盘中概率验证分别生成报告。方法改变后新版本重新确认，不把工程90槽位或当天200股票数当作独立交易日数量。

## 11. 实施工作包与顺序

下表路径为建议，实施前检查等价模块，优先复用；每个文件设唯一写者。

| 包 | 主要文件/模块 | 交付与完成条件 | 依赖 |
|---|---|---|---|
| P1 输入与响应合同 | 既有K线服务/标准化；拟 `analysis/quant_contracts.py` | 必要字段、截止、状态、单位与哈希对账；不改来源优先级语义 | 现有W0/W1 |
| P2 因子共用 | 拟 `analysis/factors/daily.py`、`registry.py`；对接panel/features | 固定P0公式与缺失mask；线上/研究共用 | P1 |
| P3 三日后端与留档 | 拟 `analysis/daily_forecast_service.py`、`data_store/daily_forecast_repo.py` | B0/B1可复现，三期限记录不可变、目标与原预测可查 | P1 |
| P4 页面与编排 | 既有core/robyn入口/快速研判模板；拟编排服务 | 低分/看跌可见，时间与数据失败清楚，原预测/实际对照 | P2/P3 |
| P5 因子研究与基准 | 拟 `scripts/research_daily_forecast.py`、诊断适配器 | B0/B1/C1与因子诊断报告，完整分母 | P2/P3 |
| P6 Qlib逐期限与排序 | 拟 `research/qlib_adapter.py`、独立依赖锁与runner | M1/M2同特征；排序股票池固定；模型登记完整 | P5及数据条件 |
| P7 区间与解释 | 拟区间校准器、解释适配器 | 简单区间/MAPIE同中心线比较；贡献重建模型输出 | P3/P5；模型解释依赖P6 |
| P8 盘中统一展示/复盘 | 既有intraday服务与前端 | 兼容原模型合同，只映射响应与审计引用 | P4 |
| P9 晋级与Skill | 拟模型登记/审计服务、`.agents/skills/` | 固定报告可重现，晋级/回退留记录，Skill调用真实程序 | 对应runner稳定后 |

实施路径：P1→P2/P3→P4，先产生可见交付；P5完成基线；数据满足后P6、P7分别做单因素候选；P8做兼容整合；P9封装稳定流程。P2和P3只有接口冻结、文件不重叠时才可并行。

每包有三种完成标记：代码实现完成、工程验收通过、效果确认通过。不得用其中一项替代其他两项。Qlib安装故障不阻塞P1—P5交付；没有成熟结果则仍可完成工程并保留效果待确认。

### 工作量与外部等待

尚未进行安装烟测和逐函数实施估算，因此不承诺一个小时完成全部集成。工程、研究与日历/股票池准备分别记录耗时；模型效果确认需要真实可用的确认日期与成熟标签，不能通过增加CPU或并发缩短交易日等待。实施第一包后按实际结果更新剩余估算。

## 12. Skill接法

按已审查的Skill设计，在稳定CLI上建立 `lumo-factor-research` 与 `lumo-prediction-audit`，分别运行注册实验和复盘评分。共享平台的确定性因子、目标和指标，禁止Skill重新算另一套公式或根据结果自行改权重。

Skill输出包括实际命令、输入/产物哈希、完成状态、分母、缺口与报告链接。仅创建SKILL.md不会给Web应用增加预测能力；Web调用同一服务接口，Skill是研发操作入口。程序不存在或结果未成熟时如实报告，不制造成功日志。

## 13. 预期提升与不能提前承诺的部分

| 项目体验/能力 | 预期提升 | 证明方式 |
|---|---|---|
| 当前研判 | 看到有效事实、量化证据、看跌原因与覆盖 | 页面/API合同验收 |
| 三日曲线 | 逐期限预测，摆脱只能单调外推的结构限制 | 三个目标独立、公式统一；误差改善另验 |
| 风险说明 | 区间目标和校准证据明确，高波动可适当调宽 | 同目标覆盖/宽度/评分 |
| 多股研究 | 因子可比较、模型排序有固定股票池 | 同日同池诊断和未见确认 |
| 预测复盘 | 原始预测不会随刷新变化，可逐期核对真实K线 | 不可变记录、成熟标签和修订链 |
| 错误定位 | 能区分源、格式、缺字段、模型和时间问题 | 异常样本及返回码 |
| 后续优化 | 可用同样runner比较新模型并复现失败 | 冻结实验、审计与Skill报告 |

能通过工程兑现的是一致性、可追溯性、错误说明和明确接口；准确率、成本后收益与未来区间覆盖须实验确认。目前3.90/3.58个百分点仅为600460开发基线，不是新方案的预期成绩。

## 14. 官方依据及关联文档

- [Qlib](https://github.com/microsoft/qlib)：多股研究与数据/模型工作流；其默认标签仍需按本项目改写。
- [MAPIE](https://github.com/scikit-learn-contrib/MAPIE)：区间及不确定性估计；实际时序校准遵循本文目标和成熟合同。
- [Alphalens Reloaded](https://github.com/stefan-jansen/alphalens-reloaded)、[Diagnostic依赖定义](https://github.com/ml4t/diagnostic/blob/main/pyproject.toml)：诊断选择及独立环境要求。
- [exchange_calendars XSHG实现](https://github.com/gerrymanoim/exchange_calendars/blob/master/exchange_calendars/exchange_calendar_xshg.py)：交易所时间与预计算年份边界。
- [Pandera](https://github.com/unionai-oss/pandera)、[arch](https://github.com/bashtage/arch)、[LightGBM贡献API](https://lightgbm.readthedocs.io/en/stable/pythonapi/lightgbm.Booster.html)：质量、统计与解释接口。
- [skforecast](https://github.com/skforecast/skforecast)、[River](https://github.com/online-ml/river)、[Chronos](https://github.com/amazon-science/chronos-forecasting)、[TimesFM](https://github.com/google-research/timesfm)：替代与后续资源；权重和代码许可分别核验。
- 项目内前置文档：`LUMO_FACTOR_QLIB_SKILL_IMPLEMENTATION_PLAN_20261026.md`、`LUMO_GITHUB_RESOURCE_FIT_REVIEW_20261026.md`。

本文件在前两份选型报告基础上冻结接入职责、调用合同和实施顺序；若后续代码审查发现不兼容，以最小范围修订并记录差异，不能悄悄扩大范围或降低验收标准。
