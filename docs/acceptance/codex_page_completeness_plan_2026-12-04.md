# 600460 士兰微研判页完整性审计与修复方案（2026-12-04）

## 范围与结论

本次只做源码和契约审查，并写入本方案；没有修改业务代码、数据库或 Docker，没有重启容器、访问线上任务或复跑页面。任务 3cd97f5b9d99、49.5 完整研判分、48.4 风险分、正式三日方向“看涨”等运行结果，均来自提问者提供的实测记录，本次未独立核验。

静态代码表明，问题不只是“少下载几份数据”，而是三类根因并存：

1. 真实字段缺口：流动性分项需要近 20 日换手率，但标准 OHLCV 表没有该字段；归一化过程也会丢弃上游即使提供的 turnover_rate。
2. 状态/展示混淆：原模型 partial 被送入评级枚举；研究候选未配置按异常原因展示；评分证据字符串被前端按数字格式化；准入计算与页面分数可能不是同一份状态对象。
3. 数据“采到”不等于“可计入方向性依据”：公告、财报、资金流仍需来源、原文/链接、日期、个股关联、方向核验、时效和去重同时通过。

目标应是：600460 页面每项都有真实值，或有精确、可追溯的未计入原因；“已核验未上榜”等事实要和“采集失败”分开。不能为消除空白而补零、造评级、放宽来源核验或让研究候选冒充正式预测。

## 1. 图 1 和图 6：原模型 partial、评级 None、“等级None不在通过列表中”

### 源码结论

- 原评分汇总器按所有正权重、已配置分项计算覆盖。只要有有效分项但仍存在缺项，状态就是 partial，并保存部分分；完整 total_score、rating 和正式 recommendation 仅在所有配置分项可用时生成。见 analysis/opportunity_scorer.py:121-209。
- 契约要求的是该模型模板中全部有效权重分项齐全；不能仅凭“86%覆盖”断言可以生成正式评级。实际分项数取决于评分配置，不一定固定为 9 项；应以本轮模板和 missing_dimensions 为准。
- analysis/comprehensive_score_filter.py:166-179 没有先识别“不完整评分”，直接把 rating=None 送入评级白名单，产生“等级None不在通过列表中”。这是错误的错误表达，但不是将 partial 提升成评级的依据。
- 页面已有“原模型部分参考分……仅供参考，不参与正式分、评级、排序或推荐”的显示逻辑，见 webui/templates/stock_analysis_home.html:4905-4908。重点应消除 None 被错误分类为“评级不在列表”，而不是补一个假评级。

### 建议

1. 原模型过滤前按状态分流：full 才进入评级和总分门槛；partial 显示“原模型评分不完整，暂不评级”并列出缺项；unavailable 显示数据或计算原因。
2. rating=None 应表现为未评估/评分不完整，不当成一个非法评级类别。
3. 若以后希望高覆盖 partial 也能正式评级，需新版本化定义部分评分算法、缺失维度处理、阈值重标定及样本外验证。当前合同明确隔离部分分和正式分。
4. 逐项对照 600460 的原模型模板，确认用户列出的 sector、events、dragon_tiger、liquidity 是否确属该模板缺项，不能把 70/20/10 缺项列表直接代替原模型清单。

## 2. 图 2：70/20/10 四个缺项

### 2.1 technical.liquidity（技术组内部权重 5%）

这里有字段传递问题，也有真实历史数据缺口。

- _score_liquidity 要求近 20 根有效成交额和近 20 根有效换手率；两项没有同时核验时返回 None，而不是默认 50。见 analysis/opportunity_scorer.py:3548-3616、3712-3727。
- 历史日线归一化只保留 timestamps、OHLC、volume、amount，没有保留 turnover_rate；即使适配器交来该列，也会被丢掉。见 analysis/opportunity_scorer.py:1233-1257。
- 日线仓储 ohlcv_repo 的标准字段只有时间、OHLC、volume、amount，没有 turnover_rate。见 data_store/ohlcv_repo.py:15-16、31-59、65-79。
- 页面显示的当日换手率 2.41% 只证明有一个时点值；流通市值 401.87 亿也只是该分项的另一输入，均不能替代 20 日序列。

修复建议：

1. 查清最近 20 个已完成交易日的适配器原始响应是否含换手率、单位、流通股本口径、日期和 source clock；对比进入 _normalize_historical_df 前后的列集合。
2. 若适配器有该字段，修好映射、归一化和可追溯存储；若没有，接入确实提供历史换手率的授权来源。另一种做法是逐日用成交量和该日 PIT 流通股本计算，不能拿今天股本回算历史。
3. 成交额、换手率和市值的单位分别核验。不要用最新一天填 20 天，不要复制相邻日、插值或默认值。
4. 只有 20 日数据合同满足后，才让该因子进入评分；不足就保留明确原因。

### 2.2 information_sentiment.sector（信息组内部 15%）

提问中的跨零点问题与源码相符。_score_sector_sentiment 用本地日期 pd.Timestamp.now().date()，把早于自然日的 as_of 都视为 historical anchor。因此北京时间 2026-12-04 凌晨研判 2026-12-03 时，会把“上一交易日刚收盘的最新完成日”误判成历史锚点。见 analysis/opportunity_scorer.py:4058-4106。

应按交易所日历及收盘完成时点判断，而不是按墙上自然日。最新已完成交易日可读本地同日快照，但 source_as_of、received_at 和快照内容必须不晚于研判截止；更早日期仍只能用相应日期 PIT 本地快照，不能回退实时板块数据。

scripts/backfill_verified_sector_metrics.py 可作为本地回填方案，但依赖条件严格：

- 要求同日 PingAn terminal 资金流和 PingAn 行业成分快照；文件哈希、导入时点、单位、来源口径及明细表对账都要通过。见 scripts/backfill_verified_sector_metrics.py:65-198。
- 要求同锚点且 basis_reference_status=known 的 QFQ 批次，检查前一日和目标日的 OHLC；需要形成数据血缘。见同文件:201-260、265-405。
- 指标与 lineage 成对入库，已有冲突不覆盖。脚本支持 dry-run，见同文件:409-485。

建议先做只读预演：python scripts/backfill_verified_sector_metrics.py --trade-date 2026-12-03 --dry-run。检查有效成分数、600460 所属行业、跨源异常、QFQ 来源/批次、映射和资金文件哈希。只有预演满足合同且异常已解释，才写入 sector_daily_metrics 与 lineage；否则报告缺哪类输入或校验失败。最后修正 anchor 判断，确认页面实际消费 2026-12-03 本地快照，而非东财实时数据。

### 2.3 information_sentiment.dragon_tiger（信息组内部 10%）

当前实现把“查询失败/来源不完整”和“窗口内没有上榜”分成 unavailable/partial 与 verified_empty。_score_dragon_tiger 对 verified_empty 返回 score=None、available=False，不把未上榜造为 50 分。见 analysis/investor_sentiment.py:441-482、analysis/opportunity_scorer.py:4626-4656。

按当前评分合同，verified_empty 是有效的“无上榜事实”，但不是方向评分值；因此该维度不计入加权分。页面应显示“已核验：窗口内未上榜；无方向性龙虎榜信号”，区别于“龙虎榜源未取得”。当前函数注释声称“对已观测记录或已核实空结果计分”，但空结果分支实际返回 None；建议让注释与实际语义一致，或另行设计版本化政策，不能偷偷填 0/50。

补齐 2026-12-03 的流程应查全市场：

1. 交易日收盘后采集各来源全市场榜单所有分页，记录目标日期、请求时间、响应状态、总量/页数和原始响应摘要。
2. 对 Eastmoney、Sina 等来源分别检查分页完成和覆盖情况。断页、超时、空串或单股查询均不能证明全市场空榜。
3. 以完整榜单确认 600460 是否出现；若未出现，存储日期、范围、来源、完成凭证和空结果标记。
4. 如仅有单一来源或响应不完整，仍标 partial。当前先保持 no-score 语义；若要让“完整榜单中未上榜”变成中性分，须经版本化的评分政策和跨样本验证批准。

### 2.4 information_sentiment.events（信息组内部 35%）

权重大不代表必须伪造一个事件。没有明确方向或当前不存在合格事件时，应保留“无可计入方向事实”；不能自动转成偏多，也不能默认 50。

## 3. 图 4 和图 8：60+ 条资料核验计入 0

review_evidence.py 明确禁止合成事实和把分数改造成事实。支持/反驳每一条需要来源、有效原文/数据链接、明确日期、个股关系、时点新鲜、方向明确、来源与方向核验通过，并且不能乱码、重复或冲突。普通资料有效期 45 天、资金 15 天、财报 220 天。见 analysis/review_evidence.py:1-17、126-208、363-420。

来源具体卡点：

- **巨潮/上交所公告**：官方域名只证明来源域。公告方向核验要求官方 PDF 原文可读、正文不少于 120 字并含目标代码；标题“年度报告/董事会决议”本身没有方向。见 data_store/public_news_adapter.py:436-510、analysis/news_verification.py:22-55。库中最新公告若停在 2026-08-25 且标“公告来源待核”，应检查 URL host、source_excerpt_kind、body_status、正文哈希与逐条排除原因；仅重写状态字段不构成核验。
- **东方财富财报**：财务表格可被读取，不代表已经成为方向证据。当前代码把同一财报期营收/净利同比合并成一条；需有来源、链接、实际发布时间，字段方向明确。正负方向不一致标 conflict。报表期末日不能冒充披露时间。见 analysis/review_evidence.py:300-309。
- **资金流**：PingAn 终端流向被标记为 neutral、无外链，并明确排除为方向依据。见 analysis/review_evidence.py:311-338。另一类供应商流入数据即便有数值，也须确认来源、日期、URL和方向均可验证；当前通用新闻核验器未必识别资金 API 的来源合同。见同文件:339-356、384-408。
- **技术指标**：均线、MACD、量价分不是独立外部事实，不能拆成多条凑 5 条。
- **去重**：同一公告转载、同一报告多个财务字段合并，60 次查询可能最终只有很少独立事实。

先导出本轮 60+ 条的 source、URL host、published_at、relation、原文类型/哈希、核验状态、方向、重复引用、时效和 exclusion_reasons，并按原因汇总。不要盲目重抓所有来源。

对公告，只重采 600460 官方代码对应的 CNINFO 元数据和 PDF，核验披露时间不晚于 as_of、官方域、PDF 魔数/大小、正文提取、正文代码命中和文本哈希；再核验已发生事实及方向。财报保留报告期与真实披露时间，方向冲突不强行定性。资金流使用独立字段合同，保存代码、单位、交易日、采集/入库时点、来源原始记录和可复算值。若真实独立正向依据不足 5 条，继续显示 0/5 并 fail closed。

## 4. 图 3：五日历史成熟 4、同评分身份匹配 0

当前服务优先要求同一股票至少 20 个成熟结果，否则要求同一历史评分档至少 30 个；它是描述性频率，不是概率校准。严格模式还要求 score_contract_version 和 scorer_manifest_hash 完全一致。见 webui/services/scoring_health_service.py:520-535、678-720。

“成熟 4、匹配 0”不能通过放宽阈值解决。最小调查是导出这 4 条的股票、anchor、目标第五个后续交易日、QFQ contract、标签成熟状态、评分合同版本、manifest hash、来源与排除原因，并与当前本轮身份逐行比较。缺失身份只有在原冻结记录可证明时才能恢复，不能把当前 hash 回填到旧记录。

如需 retrospective_replay，应建立独立回放任务：按历史日重建当时可见的 QFQ、股票池/ST、板块、公告/资金/指数及发布时间；用当时评分代码和哈希；五日后用真实收盘行情形成成熟标签；记录 origin=retrospective_replay、输入哈希和排除分母。它是回放研究，不是当时真实归档的前瞻预测，不能默认与 live 样本混算。其他研究回测脚本不等于已有可填充此页面指标的生产回放路径。

## 5. 图 5：风险 48.4·中、市场周期“10年12月季节性”和静态提示

按提问者实测，如果本轮快照中的指数及 10 年历史季节输入确实完整，那么“非主要定期报告窗口/加息降息按央行公告”等是事件说明文本，不是新的行情数据缺项。风险 48.4 是规则风险分，不是亏损概率。

源码存在门槛说明不一致：market_seasonality_service.market_calendar_context 要求同月样本至少 8 年才纳入评分，见 webui/services/market_seasonality_service.py:205-292；页面帮助文案却说至少 5 年，见 webui/templates/stock_analysis_home.html:4887。修复时应让提示文本与实现统一为 8 年，并把静态事件提示与实际数据覆盖状态分开显示。只有指数或历史样本缺失才标数据不足。

本次没有读取 600460 线上结果快照，因此“10 年样本完整”是提问者报告，不是本次独立核验结论。

## 6. 图 7：正式三日 B0/B1 看涨但出现 candidate_model_not_supplied

这是两个独立链路。DailyReviewBatchService 对可执行股票会运行冻结本地快照 runner；正式 B0/B1 不依赖 KG trial 模型，候选状态可如实为 candidate_model_not_supplied。见 webui/services/daily_review_batch_service.py:114-127。

T4 是知识图谱研究候选模型，未配置正式 trial snapshot 时本来就没有候选方向。页面把原因码放得醒目是显示层问题，不代表正式预测失败。建议主页面保留正式三日方向，把候选栏改为“研究候选模型未配置，不影响正式预测”；原因码留在展开的研究详情中。

不要为演示临时拟合。fit_trial_candidate() 要求冻结 trial_spec、预注册、PIT cutoff，并从 forecast_snapshot、成熟 label_event、factor_observation 账本装配训练数据；样本数由冻结配置决定，且要有正负两类。见 research/knowledge_graph/service.py:6240-6339、research/knowledge_graph/factor_model.py:345-387。满足训练条件后也只能先记为 trial/research；未经验证不能校准或晋升。

## 7. 图 9：研判链详情页两个展示问题

### 7.1 “评分证据验证状态: NaN · available”

后端 quick_review_observability 将评分证据状态按字符串输出，例如 research_only，见 webui/services/quick_review_observability.py:126-129。前端却对 audit.scores 每个 item.value 都执行 Number(...).toFixed(1)，所以字符串变成 NaN。见 webui/templates/stock_analysis_home.html:5097-5103。

应按类型显示：有限数字才转成小数，字符串直接转义显示，null 显示“未取得”；必要时给后端 lineage 增加 value_type。不能把状态转成数字或隐藏状态。项目有 webui/stock_analysis_home.html 和 webui/templates/stock_analysis_home.html 两份模板，实施时应确认主模板和部署副本同步。

### 7.2 页面 49.5，但准入项显示“研判分缺失或无效”

准入函数在分数是有限值且低于门槛时会显示“研判分 X < 门槛 Y”；只有输入为 None/无效时才显示缺失。见 webui/services/stock_push_service.py:83-112。

批处理在 core.py:5933-5953 只有 score_status 恰好为 full 才把 assessment.score 交给准入；页面行从 result_df 读取分数，并可能使用 core.py:5266-5268 先前按代码缓存的 admissions。两边若状态枚举、任务快照或字段来源不同，就可能一边显示数字、一边按 None 判定。

先对同一 task id 核对 assessment.score、assessment.score_status、result_df 研判分、stock.decision_score、admission.check_details.score 和配置门槛。统一完整状态枚举；数值和准入必须消费同一冻结分数对象。若确为完整分 49.5，结果应继续失败，但显示“49.5 < 当次门槛”。StockPushService 默认 min_decision_score 是 70，并非 85；只有运行配置确实设为 85 才显示 85。门槛只能取当次配置/admission.thresholds，不能在页面写死。

缺少完整状态时仍要 fail closed，显示“研判分不可用/状态不一致”及数据链路，不得为了修正文案改成通过。

## 8. 推荐的单股修复顺序

### P0：固定本轮快照

从提问者给出的任务 ID 只读导出：as_of、行情交易日、QFQ contract/anchor、各评分状态/来源/缺项、证据 items 与排除原因、admission.check_details/thresholds、正式 B0/B1 forecast_id 和归档回执、候选模型状态。确认所有截图来自同一任务、同一代码版本。

### P1：修确定性代码问题和字段链

1. 原模型先按 partial/unavailable 分流，再做评级过滤。
2. 保证 turnover_rate 若来源存在，就在适配器、归一化、存储和评分间完整传递；否则补真正的历史数据源。
3. Sector 使用交易日历判定最新完成交易日；对 2026-12-03 先 dry-run 回填并核验 lineage。
4. 修复评分证据类型渲染及两份模板同步。
5. 准入分和页面分使用同一个 score object；状态枚举统一；按运行配置显示门槛。
6. candidate_model_not_supplied 改成非错误级研究状态文案，但保留详情原因。

### P2：补可核验数据

1. 按因子逐个补近 20 日历史换手率及 2026-12-03 行业快照，写库前对来源、日期、单位、QFQ anchor、哈希、重复/冲突做验证。
2. 龙虎榜先证实全市场分页完整，再判定 available 或 verified_empty。
3. 证据按 rejection reason 分类，只重采缺少字段的公告/财报/资金流；各用对应核验合同。
4. 真实独立正向事实不足 5 条时维持 0/5 和准入失败。
5. 先审查已有 4 条五日样本的身份；无可比成熟记录时显示不足，不放宽门槛。

### P3：单股验收

- 原模型完整时有真实 total_score/rating；不完整时原因是数据缺项，不再写“等级None”。
- Liquidity 展示近 20 日换手率/成交额的来源、单位、时点和有效根数。
- Sector 明确使用 2026-12-03 本地快照及 lineage，无未来数据。
- 龙虎榜区分 available、verified_empty、partial、unavailable。
- 每条支持依据都能追溯原文或结构化原始记录；不足 5 条明确展示原因。
- 五日历史展示成熟数、同身份匹配数和样本门槛。
- 季节性展示样本年数、指数来源和 as_of；帮助提示与代码均为 8 年门槛。
- B0/B1 正式预测有状态、方向、快照 ID、归档回执；T4 候选分开展示。
- 研判链无 NaN；页面分与准入分项一致；49.5 显示低于当次配置阈值，而非分数缺失。

## 9. 必须避免的处理

- 不把原模型 partial 分数伪装成正式评级。
- 不用最新换手率伪造 20 日序列。
- 不把 verified_empty 龙虎榜误作接口失败或默认中性评分。
- 不把“来源官方”自动当作利好；公告须核验事实和方向。
- 不把订单规模代理说成机构身份或主力意图。
- 不把回放样本混入前瞻归档样本。
- 不把 candidate_model_not_supplied 当作正式三日预测失败，也不从 B0/B1 反推 T4。
- 不因页面希望完整而把 49.5 的准入失败改成通过；应修复错误原因和不同数据对象之间的分数断链。

## 源码索引

- 原模型聚合与完整分门槛：analysis/opportunity_scorer.py:121-209；原模型过滤：analysis/comprehensive_score_filter.py:155-179。
- 流动性归一化/评分：analysis/opportunity_scorer.py:1233-1257、3548-3727；OHLCV 存储：data_store/ohlcv_repo.py:15-79。
- Sector 日期锚点：analysis/opportunity_scorer.py:4058-4106；适配器：analysis/sector_api.py:837-910；本地回填：scripts/backfill_verified_sector_metrics.py:65-260、409-485。
- 龙虎榜：analysis/investor_sentiment.py:441-551；analysis/opportunity_scorer.py:4626-4725；来源适配器：data_store/dragon_tiger_adapter.py:216-276。
- 公告与证据：data_store/public_news_adapter.py:436-510；analysis/news_verification.py:22-55；analysis/review_evidence.py:126-208、300-420。
- 五日频率：webui/services/scoring_health_service.py:520-535、678-720。
- 季节性：webui/services/market_seasonality_service.py:205-292；页面提示：webui/templates/stock_analysis_home.html:4887。
- B0/B1 与 T4：webui/services/daily_review_batch_service.py:114-127；T4 账本：research/knowledge_graph/service.py:6240-6339、research/knowledge_graph/factor_model.py:345-387。
- 研判链前后端与准入：webui/services/quick_review_observability.py:91-129；webui/templates/stock_analysis_home.html:5097-5103；webui/services/stock_push_service.py:77-136；webui/core.py:5933-5990、5266-5275。

