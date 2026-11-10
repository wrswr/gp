# Lumo Trade：GitHub 资源深度比较与接入取舍

日期：2026-10-26（Asia/Shanghai）  
交付类型：研究选型与技术方案补充。未安装第三方包、运行预测实验或修改业务代码。  
项目根目录：`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`。下文源码路径相对此目录。  
对应主方案：`docs/research/LUMO_FACTOR_QLIB_SKILL_IMPLEMENTATION_PLAN_20261026.md`。

## 1. 结论：有可用资源，应按缺口选择

这轮比较了12项资源，包含对Qlib的复核。**最值得补入方案的是：因子有效性诊断、预测区间校准、交易时间辅助和模型解释。** 它们分别回答“因子有没有用”“区间是否可信”“三天具体是哪三天”“模型为什么给出这个结果”。

建议的精简组合：

- 平台继续拥有数据、快照、标签和API合同。
- 因子报告先评估 Alphalens Reloaded；ML4T Diagnostic 作为更完整但环境成本更高的替代项，二选一。
- MAPIE 作为区间候选适配器，先与平台简单残差分位数基准比较。
- Qlib 继续作为多股票研究候选；单股三日期限的直接模型先用已有研究依赖实现，skforecast只作为可选对照。
- 已选择 LightGBM 时先用其内置特征贡献；需要更复杂图表或交互分析时再加SHAP。
- exchange_calendars 可补交易所时间查询；Pandera、arch、River按明确工程或研究缺口选用。

以上是项目适配判断。README中的算法能力、模型基准或星数不能证明在600460或A股上有效；目前没有任何新增样本外预测成绩。

## 2. 本地已有能力与实际缺口

| 本地模块 | 只读复核所见 | 对资源接入的约束 |
|---|---|---|
| `webui/templates/stock_analysis_home.html:3093` | 三日情景仍在 `renderThreeDayScenario` 计算；价格漂移与区间展示混在页面流程中 | 先统一后端合同，再接外部模型；不能让新框架再次提供另一套页面公式 |
| `analysis/panel/features.py` | 已有多项技术面、财务和资金字段 | 外部因子库须提供增量价值；不重新堆叠同义指标 |
| `analysis/decision_snapshot_service.py:272` | 成熟策略结果检查 `net_return`；配对比较也是净收益 | 外部价格预测不能塞入策略收益字段，仍按主方案日线合同落盘 |
| `data_store/calendar_repo.py` | 只有日期与 `is_open` 的基础仓储 | 日历库可辅助计算；需要额外来源/版本/覆盖范围，不能凭库输出冒称权威证券时间线 |
| `data_store/bar_timeline_adapter.py` | 可信个股时间线仍要求停复牌、完成水位等证据 | 安装交易所日历不能解除全部缺口 |
| `data_store/ohlcv_fetch.py` | 已有各源日线格式适配、标准单位和总请求截止 | Pandera只能验证标准表，不能替代字段/单位转换或破坏来源优先级与截止时间 |
| `scripts/research_intraday_walkforward_20261021.py` | 已有按日期块计算的bootstrap与时间切分研究逻辑 | arch等首先作为独立核对工具；不为安装新包重写已存在功能 |
| `requirements.intraday-research.txt` | 已将scikit-learn列为离线研究依赖 | 简单三期限回归可先实现，不能把Qlib安装变成前置阻塞 |

## 3. 十二项资源的比较结果

“优先”表示值得做小规模接入验证，尚未表示已选定生产依赖。许可证为本次查看默认分支或官方文件的结果，实际引入应锁定版本并保留对应声明。

| 资源 | 补什么缺口 | 接入判断 | 核实的许可/环境要点 |
|---|---|---|---|
| [Qlib](https://github.com/microsoft/qlib) | 多股特征、模型和滚动实验 | 保留为离线研究组件 | [MIT](https://github.com/microsoft/qlib/blob/main/LICENSE)；与UI分开锁依赖，默认标签需要替换 |
| [MAPIE](https://github.com/scikit-learn-contrib/MAPIE) | 收盘区间校准、动态区间候选 | 优先研究，先验证区间而非更换中心线 | BSD-3-Clause；不同版本API有变化，需固定版本 |
| [Alphalens Reloaded](https://github.com/stefan-jansen/alphalens-reloaded) | IC、分组收益、换手、因子诊断 | 当前pandas研究环境的优先候选 | [Apache-2.0](https://github.com/stefan-jansen/alphalens-reloaded/blob/main/LICENSE)；维护重点已转为修复和兼容 |
| [ML4T Diagnostic](https://github.com/ml4t/diagnostic) | 因子诊断、带清除的时间验证、选择偏差分析 | Alphalens的替代项，先离线比较 | [MIT及依赖](https://github.com/ml4t/diagnostic/blob/main/pyproject.toml)；当前源码要求Python>=3.12,<3.15，涉及Polars等依赖 |
| [exchange_calendars](https://github.com/gerrymanoim/exchange_calendars) | 交易日、午休、目标交易日计算 | 辅助适配候选 | Apache-2.0；XSHG为预计算假日日历，须检查覆盖边界 |
| [Pandera](https://github.com/unionai-oss/pandera) | 标准数据表类型、范围、跨列规则校验 | 研究批次优先，运行时按收益决定 | MIT；已有校验满足时不增加第二套规则源 |
| [arch](https://github.com/bashtage/arch) | 日期块bootstrap核对、波动率对照 | 先作为研究验证候选 | [项目自带宽松许可](https://github.com/bashtage/arch/blob/main/LICENSE.md)，保留声明；有编译依赖，需检查Windows包 |
| [skforecast](https://github.com/skforecast/skforecast) | 直接多步预测和回放工具 | 单股三日的可选对照，非第二个必装框架 | 软件BSD-3-Clause；文档采用不同许可，不能整篇搬入商业文档 |
| [SHAP](https://github.com/shap/shap) | 局部/全局特征贡献解释 | 后置；基础贡献先用LightGBM已有接口 | MIT；新增解释依赖与计算成本需衡量 |
| [River](https://github.com/online-ml/river) | 模型误差与数据分布变化监测 | 有足够成熟历史后再做影子监测 | BSD-3-Clause；当前ADWIN实现涉及Rust扩展，核查预编译包 |
| [Chronos](https://github.com/amazon-science/chronos-forecasting) | 通用预训练时序模型对照 | 后置、限额实验，不默认接入 | 仓库Apache-2.0；具体权重模型卡及训练数据范围仍需单独核验 |
| [TimesFM](https://github.com/google-research/timesfm) | 通用时序模型对照 | 当前3.0下载权重不纳入商业生产接入清单 | 代码Apache-2.0；[README明确3.0下载权重另用非商业、非生产许可](https://github.com/google-research/timesfm#license-notice-for-pretrained-weights) |

## 4. 最值得加入的能力与具体接法

### 4.1 因子诊断：先判断有用，再进入组合

Alphalens支持因子IC、收益分组、换手与分组分析。它的维护者说明继续处理兼容/错误修复，新开发转向ML4T Diagnostic。后者提供更完整的统计和验证能力，但当前依赖要求更高。见[Alphalens维护说明](https://github.com/stefan-jansen/alphalens-reloaded#maintenance-and-new-projects)、[Diagnostic能力与环境](https://github.com/ml4t/diagnostic)。

**Lumo接法：**增加可替换的 `FactorDiagnosticsAdapter`，消费平台产出的 `date/code/factor/target_return/label_state/input_hash`。返回统一的日级IC、分组表现、换手、缺失损失和有效分母；图表与第三方返回结构不进入业务API合同。

采用平台已冻结的成熟远期收益，优先走能接收预计算forward_returns的入口，避免第三方再次按不同日历计算标签。[Alphalens的 `get_clean_factor`](https://github.com/stefan-jansen/alphalens-reloaded/blob/main/src/alphalens/utils.py) 提供相关接口。对每个被清洗掉的样本记录原因；不能通过放宽 `max_loss` 隐藏大规模缺失。

初始研究池不足或因子大量同值时，不强分五组、不通过随机打散同值制造排序。日级IC缺样本或恒定因子时记为不可计算，不能补成0。行业中性化仅在具有对应时点行业信息时评估。

**收获：**平台能回答“动量因子近期有用吗”“哪个因子在震荡阶段失效”，而不只显示一串指标。单股600460自身无法构成同日横截面IC证据；单股仍用三日期限误差审计。

**选择：**先比较固定版本Alphalens能否满足现有报告；若必须增加清除验证/多重检验并接受独立Python3.12进程，再评估Diagnostic替代。两者不同时成为必经依赖。选择偏差统计也不能替代未见确认集。

### 4.2 MAPIE：让区间可校准

MAPIE官方时序实现支持EnbPI/ACI候选；源码明确按单输出处理，部分方法要求块bootstrap。它提供区间方法，不提供A股收益保证。[官方时序源码](https://github.com/scikit-learn-contrib/MAPIE/blob/master/mapie/regression/time_series_regression.py)。

**Lumo接法：**`IntervalCalibrator` 接收已经固定的中心预测、期限、只在当前时刻已经成熟的历史残差和尺度因子；返回区间、校准样本数、目标覆盖、实际验证覆盖、平均宽度与版本。中心线保持固定，只比较“现有区间→简单残差分位数→MAPIE候选”。

第一版可先实现固定时序校准集的残差分位数基准，随后限额比较MAPIE；无需为得到一个区间立即引入复杂自适应训练。日线h=1/2/3分别校准。h=3残差只能在第三个目标日结束且数据成熟后进入更新，不能提前在第一天拿最终结果更新区间。

多股票同日残差相关，不能把200只股票当成200个独立日期。若采用跨股合并校准，须冻结波动归一化和分组方式，并按日期检验覆盖。ACI或块方法在分布变化下的表现须实测，不展示无条件“80%保证”。区间过宽、非有限值或校准样本不足均返回明确状态。

**新增必须写清的口径：**每个期限80%边际覆盖，不代表整条三日路径80%同时覆盖。首版只显示各日区间并逐日评估；只有专门完成同时覆盖校准后，才能展示三日联合概率范围。

**收获：**高波动时有机会给出更合理的风险范围；是否有效由覆盖、宽度、区间评分共同决定，不能通过任意扩带“提高成功率”。

### 4.3 交易日历：补时间显示和目标日计算

exchange_calendars的XSHG实现包括上海时区、9:30开盘、11:30—13:00午休、15:00收盘，并采用预计算节假日。此次查看的默认分支说明覆盖至2026年，不能据此默认2027年也可用。[XSHG源码](https://github.com/gerrymanoim/exchange_calendars/blob/master/exchange_calendars/exchange_calendar_xshg.py)。

**Lumo接法：**在现有calendar仓储外增加查询适配器，返回 `market/sessions/coverage_start/coverage_end/source/version/confidence`。交易所公开安排或可信业务源核对后才能提高可信级别；社区日历只能标为辅助候选。沪、深、北市场按对应来源分别确认，不能把XSHG自动改名成所有市场。

页面可显示“最近已确认开盘日”“行情截至日期”“未来第N个交易日”。日历越界或冲突时使用明确序号和状态，普通已获取行情的研判继续可见。

**限制：**交易所开市不等于某只股票没有停牌；日历也不证明该股分钟K已完成。原 `StockBarTimelineAdapter` 的证券停复牌与完成水位要求保留。日历适配不应重新成为盘后研判拦截器。

### 4.4 模型解释：优先复用已有LightGBM能力

若后续采用LightGBM，官方 `Booster.predict(pred_contrib=True)` 能输出特征贡献及基准项，基础解释无需立即安装完整SHAP。[官方API](https://lightgbm.readthedocs.io/en/stable/pythonapi/lightgbm.Booster.html)。更复杂的解释图和交互再评估[SHAP](https://github.com/shap/shap)。

**Lumo接法：**模型适配器返回 `model_hash/feature_version/horizon/output_unit/base_value/contributions`。价格收益回归按收益量纲解释；排序模型按排序分数解释。页面显示主要推动/压低模型结果的特征，校验基准项加贡献是否重建该模型输出。

解释只说明模型如何利用输入，不能把“波动率贡献为负”写成股票下跌的因果证明，也不能补猜某条新闻导致行情。相关因子贡献分配会受解释方法影响，解释方法和背景版本应留档。

**收获：**客户能看到这次结果为什么与上次不同；开发者能定位偏差是否由动量、均线偏离或缺失字段驱动。解释本身不提高准确率。

## 5. 能用，但应控制引入范围的项目

### 5.1 Pandera：校验数据，不重复造适配器

Pandera可对pandas等表格做类型和规则校验，适合检查冻结研究批次。[官方API示例](https://github.com/unionai-oss/pandera)。

接在现有来源适配之后，检查主键唯一、时区、正价格、OHLC关系、非负成交量、复权与来源标识。它不识别供应商“手/股”的真实含义，单位转换仍由现有适配器负责；同样不能从数值猜出历史接收时间。

采用结构化错误返回，并保留原始批次引用；禁止默认丢弃错误行后悄悄算出一个“成功”结果。可选字段失败只停对应因子；必要行情字段无法满足输入合同时停止预测。若现有标准化校验已覆盖同一规则，继续复用，避免两处规则版本漂移。

### 5.2 arch：验证改进是否可靠，波动率模型后置

arch具有时序bootstrap及多种波动率模型。[官方bootstrap文档](https://bashtage.github.io/arch/bootstrap/bootstrap_examples.html)、[官方项目](https://github.com/bashtage/arch)。

平台已有日期块bootstrap。首要用途是用独立实现对照配对误差改善的区间，保持同样日期块、随机种子、统计量与样本权重。MovingBlock、Circular、Stationary方法并不相同，不能更换方法却宣称复现同一数字。跨股票按共同日期块抽样，不各自独立重采样。

GARCH/EGARCH可作为ATR/EWMA之后的波动候选；它们估计波动，不能自动预测上涨方向。只有数据长度、收敛与区间评分支持时才晋级，避免为三日中心线问题加入无必要模型。

### 5.3 skforecast：三步直接预测的可选实现

skforecast兼容scikit-learn模型，具有直接多步预测工具。[官方项目](https://github.com/skforecast/skforecast)、[ForecasterDirect源码](https://github.com/skforecast/skforecast/blob/main/skforecast/direct/_forecaster_direct.py)。

适合用作“针对一只序列分别预测未来1/2/3步”的比较入口。必须把步映射为平台定义的交易日和目标，不能补日历自然日、填周末价格，不能使用预测时尚未知的未来成交量或未来新闻作为外生变量。

首版用三套固定回归模型也可实现同一目标；如果skforecast没有减少足够维护工作，不新增依赖。Qlib偏多股研究，skforecast偏时序建模；同一期不要求两者同时成为主模型管理器。

### 5.4 River：监测“最近失效”，暂不自动学习交易

River提供在线学习与漂移检测，ADWIN比较窗口统计变化。[官方项目](https://github.com/online-ml/river)、[ADWIN源码](https://github.com/online-ml/river/blob/main/river/drift/adwin.py)。

可在成熟误差流上做影子监测：按模型/期限分组，输入日期聚合的误差或相对基准损失，而非把高度重叠的每条预测当独立观测。记录告警阈值、重复告警数与检测延迟。

数据分布变化可以较早发现，但预测误差漂移必须等待标签成熟。告警表示需要复核，不代表已经识别牛熊状态，也不触发自动改阈值、再训练或替换模型。现阶段先展示滚动MAE与覆盖率即可，足够成熟日期后才考虑新依赖。

## 6. 通用时序大模型为什么后置

Chronos和TimesFM都提供预训练时序预测资源，适合以后做限额对照。上游通用基准成绩不能直接转成A股三日成绩，也不能承诺捕捉公告与跳空。[Chronos](https://github.com/amazon-science/chronos-forecasting)、[TimesFM](https://github.com/google-research/timesfm)。

当前应先解决数据截止、原预测留档、统一评分和简单基准。之后若研究，冻结具体权重哈希、训练语料/时间可核实范围、输入归一化、随机性、推理资源与目标合同。无法排除权重看过历史确认段时，那段只能作为历史诊断，仍需冻结后的前瞻记录确认。

TimesFM尤需按版本区分：官方README明确代码许可与权重许可不同，3.0下载权重限制非商业、非生产；云服务条款不能视为本地权重商业许可。当前不把它列为本项目商业上线候选。旧版权重也不能仅凭代码许可自动推断全部使用条件。

## 7. 与现有技术方案的合并方式

不新增十二个必做模块。保留主方案T1—T8，只把可替换能力放进原工作包：

| 原工作包 | 补充资源 | 首次交付的最小范围 | 扩大引入的条件 |
|---|---|---|---|
| T1/T2/T7a 统一预测、留档、显示 | 日历辅助；统一解释字段预留 | 日线预测ID、截止/生成时间、原预测与实际对照 | 日历来源/年份核验完成后显示确定日期 |
| T3 因子合同 | 可选Pandera | P0因子、缺失原因、主键/单位校验 | 现有校验维护成本证明需要该包 |
| T4 因子与基准审计 | Alphalens或Diagnostic；可选arch对照 | 一个冻结因子、一个固定期限报告 | 多股数据和同日股票池满足，指标与平台标签对齐 |
| T5 Qlib研究 | LightGBM内置贡献；skforecast仅备选 | 固定特征、三个期限、简单回归对照 | 同样本确认有增量；安装/运行成本可接受 |
| T6 区间 | 简单残差分位数→可选MAPIE | 各日边际区间与覆盖/宽度/评分 | 无未来更新，足够校准数据，明显优于简单方法 |
| T7b/T8 信号与Skill | 使用统一结果合同，不直接暴露第三方类 | Skill调用已存在runner，解释来源与证据 | 稳定程序后封装；不能自动晋级模型 |

River、Chronos、TimesFM不增加当前完成条件；它们属于有明确触发条件后的备选。

### 第一阶段的依赖预算

业务Web入口不强制导入Qlib、诊断器、MAPIE、SHAP或River。离线程序产出通用JSON/Parquet结果，通过受控适配层读取。第一轮最多选择一个新增能力包做验证；新包没有明确收益就退出，继续用现有pandas/numpy/scikit-learn实现。

Qlib研究环境优先按原方案锁定；如果选Diagnostic，需要单独评估Python3.12及其依赖，不能在Python3.11现有环境强装。第三方模块缺失时，普通行情与已稳定功能仍能启动；候选研究入口明确报告环境未就绪。

## 8. 每个资源接入时的验收要求

1. **合同一致：**相同股票/输入截至/期限/复权/标签/分母；第三方自行计算出的另一口径须另行标注。
2. **时间安全：**修改未来K线、未成熟标签、未来公告，不得改变过去预测；校准更新只能使用当时已成熟结果。
3. **小样本与缺失：**恒定因子、全零金额、缺日期、停牌、重复行、源单位差异须产生明确结果，不得静默伪造字段或删掉失败请求。
4. **解释一致：**贡献的单位与模型目标相符；贡献合计能对账；解释不生成因果断言。
5. **工程可退出：**依赖锁定、产物版本与哈希可核对；禁用候选不改变旧预测快照或破坏服务启动。
6. **效果独立：**安装成功、报告出图、接口通过均不等于准确率提高。仍须同样本基准、未见确认数据和完整覆盖率。

这些是后续实施验收定义，本轮尚未执行上述测试。

## 9. 项目将得到什么

| 客户或开发问题 | 接入后可争取的具体改善 | 是否能仅凭工程保证 |
|---|---|---|
| “为什么这次看跌？” | 展示模型实际使用的主要量价贡献与时间版本 | 解释可对账可以保证，解释代表市场因果不能保证 |
| “三天的范围可信吗？” | 披露各日区间校准样本、覆盖和宽度 | 可审计可以保证，未来覆盖必须验证 |
| “这么多因子到底有没有用？” | 同日同池IC、分组、换手和失效阶段报告 | 报告流程可以保证，因子有效性不能预设 |
| “开没开市影响为什么看不见结果？” | 日历只辅助显示目标日，普通有效行情可研判 | 按清晰显示合同可验收 |
| “数据拿到了为何仍失败？” | 区分网络失败、字段适配、单位、覆盖和模型条件 | 错误定位与必要字段校验可验收 |
| “最近是不是不准了？” | 滚动MAE、覆盖率与可选漂移提醒 | 成熟结果可统计，提前识别所有失效不能保证 |
| “换框架会不会变得更准？” | 用同一基准与数据验证增量，失败候选退出 | 比较机制可保证，准确率上升待确认 |

## 10. 核验方法与限制

本轮使用官方GitHub仓库、README、许可证、配置和相关源码，并只读检查本地实现。GitHub仓库API部分请求返回限流403，因此未取得所有仓库统一的最新提交时间；没有用不完整统计制作活跃度排行榜。这里的能力判断基于实际读取的文档/源码，不是本机安装或性能测试结果。

默认分支可能包含未发布变化，不能把其API、Python要求与旧发行包混用。实际引入前固定发行版或commit，再核验其许可证、依赖和最小行为。尤其留意：Alphalens维护方向、Diagnostic的Python要求、MAPIE API变化、日历年份范围，以及模型代码与权重的不同许可。

本次只形成资源比较与方案更新；没有下载模型、调用行情供应商、修改生产、安装依赖或运行准确率/性能实验。
