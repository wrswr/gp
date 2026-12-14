# v1.0 多因素研判与三日预测：dev 落地台账

更新时间：2026-11-15（Asia/Shanghai）  
目标基线：[`Lumo_多因素研判与三日预测渐进合流技术方案_v1.0_20261114.md`](../research/Lumo_%E5%A4%9A%E5%9B%A0%E7%B4%A0%E7%A0%94%E5%88%A4%E4%B8%8E%E4%B8%89%E6%97%A5%E9%A2%84%E6%B5%8B%E6%B8%90%E8%BF%9B%E5%90%88%E6%B5%81%E6%8A%80%E6%9C%AF%E6%96%B9%E6%A1%88_v1.0_20261114.md)  
分支：`dev`

> 本台账区分“源码存在”“调用链已接通”“工程已验收”和“预测效果已确认”。页面展示不代表因子已启用，代码提交不代表效果验证通过。

## 2026-11-15 实施推进记录

- 最新 dev 提交：`2b2f5a0 fix(research): bind candidate unit to model payload`；其前为 `c3eb4ea`、`4d5e6d4`、`8f33ba3`、`cb7f39d`、`23e0d09` 和 `a9723c4`。提交记录不代表 v1.0 全部完成。
- 修复候选方向闭环：冻结试验必须显式包含版本化 `candidate_direction_rule`（`raw_logit_threshold_v1`、有限阈值、平局弃权）；模型训练产物复制该规则，预测只按冻结规则生成研究候选 up/down/abstain。试验规则、模型副本、代码哈希、模型账本引用和目标版本在装配研究快照时一并核验。规则缺失/不匹配即弃权；`probability=null`、`formal_chain_touched=false` 保持不变。
- 真实调用路径不再因“direction 永远 unknown”而让候选模型无法进入配对方向评价；晋级仍需相同槽位、成熟标签、独立统计审查、覆盖率、人工审批，不会因本次修复自动进入正式评分/推荐。
- 验证：候选生命周期、API 和模型 payload 哈希绑定用例 `5 passed`；知识网测试全集 `438 passed`（截至 `2b2f5a0`）。无网络、真实供应商或真实模型调用；不构成预测效果结论。
- 页面：Kimi 设计图仅作为布局参考，已实现的两次 UI 切片提交为 `23e0d09`、`cb7f39d`。当前 DOM/browser 有加载模板的证据，但页面当时没有可展开的批量股票明细，故未验证候选诊断行的真实渲染样本。
- Docker：本轮执行 `docker compose build lumo-trade` 与 `docker compose up -d --no-deps --force-recreate lumo-trade`；新镜像 `sha256:6840952bca488f011f8757c6a7df27ef00f40ac7569541f839d9d36d9c78a20e`，容器 `running/healthy`，`/desktop/quick_review` HTTP 200，容器内知识网协议模块可导入。运行数据挂载保持不变；独立 EOD collector 未更新。注意 Docker 以整个当前工作树为构建上下文，镜像包含当时未提交的其他工作树源码改动，不等于仅由 Git commit `8f33ba3` 构建。
- 候选槽位的后端持久化现已由 `c3eb4ea` 提供，但 Quick Review/批量链路仍未把运行 cohort 和完整终态接到该 API，也未在 UI 展示候选 attempt 历史；候选并发尝试需要串行化约束/并发回归。
- 未闭环：正式研判/三日预测的 release-head 消费适配器还没有获批的正式分值映射合同；不能把未校准 raw logit 变成正式分数/概率。候选 UI 主调用链、容器新镜像回归、未来独立成熟真实标签效果仍待完成/验证。
- 工作区中仍有行情/采集、旧模块、风险场景和隔离留存清单等未提交改动；`c3eb4ea` 只提交候选槽位/尝试 API、合同、测试和本台账更新，没有将其他目录批量加入该提交。

## 本轮提交与界面参考

- 基线文档提交：`a9723c4 docs: freeze multifactor review and forecast v1.0 baseline`。
- 页面第一切片提交：`23e0d09 feat(ui): show review evidence and forecast candidates`。
- 页面第一切片后模板 SHA-256：`3E4AE151DB6F7EA64D329732989EC3FBEC28D767799E5F05B2D7B1C332D9B3A0`。
- 当前 UI：`http://127.0.0.1:7070/desktop/quick_review`；现有本地页面截图：[current-quick-review.png](C:/Users/Admin123/ego/lumo-v1-baseline-20261115/current-quick-review.png)。
- Kimi 对照稿：[lumo-quick-review-v1.png](C:/Users/Admin123/ego/lumo-v1-baseline-20261115/lumo-quick-review-v1.png)。Kimi 稿用于布局参考，不复用图中的示例股票值、评分、因子影响、新闻、样本量或状态作为真实应用数据。
- 容器只读核对：`lumo-trade` 使用 `lumo-trade:local`，启动时间为 `2026-11-14T08:20:04Z`，只 bind mount `E:\lumo-trade\runtime -> /data/user`，源码不 bind mount。因此源码提交不会自动进入当前运行容器；需独立构建/重建才会更新页面。本轮尚未重建。

## 2026-11-15 后续候选方向与槽位进展

- 最新提交：`2b2f5a0 fix(research): bind candidate unit to model payload`；其前 `c3eb4ea` 落候选槽位/尝试 API，`8f33ba3` 冻结候选方向与晋级门禁，概率保持未校准/空值。
- 候选槽位后端已提交：`candidate_unit` 使用请求 cohort × 股票 × 锚点 × 目标 × 候选模型的确定性哈希身份；不可变 `candidate_attempt` 追加 produced、abstained、no_output、blocked_data、protocol_broken、run_failed 状态，并可通过 `retry_of` 串接重试。失败原因只记录异常类型/安全原因码，不落异常正文。尝试绑定预测快照的记录 ID、revision、payload SHA-256；槽位绑定候选模型账本 payload SHA-256、代码哈希及 trial hash，读取时复核模型、槽位、尝试和预测快照的账本引用。
- 查询面：认证知识网 API 增加候选单元只读查询；`/status` 计数包括 candidate_unit / candidate_attempt。存储按候选单元过滤并以账本写入时刻排序，避免逐个查询时扫全表，并保留无 JSON1 SQLite 的过滤回退路径。
- 本次真实代码测试：新生命周期/API 用例 `5 passed`；完整知识网测试 `438 passed`。此前一次完整回归暴露 `_now()` 在主实现中为字符串且 unresolved 模型的可选哈希字段不能写 null，均已修复并重跑通过。未运行全仓回归、真实行情/模型、容器重建或效果评估。
- 未闭环：Quick Review / 批量任务尚未创建并持久化本次请求 cohort 的完整候选槽位，也没有 UI 显示全部候选状态和失败重试历史的端到端证据；因此目前 API 槽位能力尚未接通页面批量主调用链。候选并发尝试仍需串行化约束/并发测试后再视为闭环。正式 release-head 仍无经批准的 raw-score→正式评分映射，不接入正式评分；无独立成熟标签，效果 `not_confirmed`。

## 已核对的实际调用链

1. `webui/services/review_orchestration_service.py::run_review` 对当前、已准入且非临时的日线输入调用 `research.knowledge_graph.forecast.build_daily_research_candidates()`，返回值落在每只股票的 `candidate_diagnostics`。历史输入、未准入或未确认收盘数据返回明确 unavailable 状态。
2. `webui/services/daily_forecast_preview_service.py::build_preview` 是浏览器提供 K 线的临时 B0/B1 预览；不保存输入、不调用供应商。它只生成 B1 对应的 C1 参数敏感性行，没有载入冻结因子模型快照。
3. `webui/templates/stock_analysis_home.html` 的“研判链”详情此前未显示 `stock.candidate_diagnostics`；三日预览此前也未展示接口返回的 C1 候选。
4. `research/knowledge_graph/forecast.py::build_daily_research_candidates` 能产生 P0 因子观察、B0/B1、C1 和可选候选模型输出；候选模型必须通过版本、训练截止、输入可用性、预处理哈希与代码哈希检查。候选方向只按冻结试验里显式登记并绑定到模型的规则产出；raw score 未校准，不输出概率。
5. `research/knowledge_graph/service.py::get_daily_factor_release`、`change_daily_factor_release` 及 `promotion_cli.py` 实现了晋级证据校验、审批和发布/回滚账本。但静态搜索截至本次提交仅 CLI 调用 release 读取；正式研判和正式三日预测入口没有消费 release head。
6. `factor_model.py` 的模型状态明确记录 `direction_threshold: None`、`probability_status: uncalibrated`。晋级后如何将该训练产物映射到现有正式分数/方向接口仍不能凭 raw score 臆造，须补齐已冻结的输出映射/校准合同，再实现唯一适配器。

## 已完成实现

| 项目 | 状态 | 证据/边界 |
|---|---|---|
| 正式研判详情中的数据/分值快照 | 已提交 | 仅显示本次保存值，缺失显示“未取得”，不重算分数。 |
| 正式研判详情中的候选诊断区 | 已提交；真实可展开行尚未在浏览器确认 | 展示候选状态、P0观测/可用性/原因、模型状态/raw score/逐因子贡献、C1候选；候选不进入正式分或推荐。无值不填 0。 |
| 三日预览 C1 候选区 | 已提交代码 | 展示接口返回的 T+3 预设收缩情景，并声明它不是新因子/概率，也不挑选赢家。 |
| 当前运行容器的模板及后端更新 | 已重建、基础健康检查通过 | 镜像 `6840952b...`；健康和页面 HTTP 200 不等于真实批量结果/候选渲染已通过。 |

## 阻断与下一顺序

1. **页面行为回归**：Ego 浏览器当前没有可展开的研判明细行；需在不造数据的条件下，用真实存在的已保存任务确认三日卡片、研判链候选区、下跌/弃权/unavailable 状态都按完整性合同呈现。
2. **正式发布头的唯一消费适配器**：为 approved release 实现严格 fail-closed 的解析/版本/hash校验，然后接到正式研判/三日预测共同的唯一因子输入边界；release=baseline 时必须与旧输出逐值相同。多处 `calculate_comprehensive_score()` 调用不能各自复制发布逻辑。
3. **补齐候选槽位和快照**：把实际请求 cohort × 股票 × anchor 固定为候选单元；produced/abstained/no_output/blocked_data/protocol_broken/run_failed 均有一条终态，attempt/retry 另记。当前 UI 代码能显示传入数据，但尚无证据证明批量运行时该槽位完整持久化。
4. **候选到正式链的门禁**：候选方向使用预注册阈值仍是未校准研究输出。本轮未定义/验证正式评分尺度或校准映射；发布头不消费，不允许进入正式方向、分数、推荐或概率。需先有独立成熟样本、效果门禁和经审批的输出映射合同。
5. **配对评估与回滚**：运行前冻结 M0/M1、cohort、目标、成熟期、缺失/弃权策略、门槛和代码哈希；效果门槛、人工审批和新 release revision 成功后，才允许运行时使用。验证/数据库/结构损坏要阻断 release，不能回退到旧值并冒称当前版本已生效。
6. **全量工程验收**：以上实现冻结后再跑所需测试、前端交互、容器回归；未获得独立成熟真实标签时，效果仍为 `not_confirmed`。

## 本轮验证边界

- 已检查 `dev` 当前源码、页面接口调用、三日 preview 返回结构、模型权重合同、release CLI/runtime 引用以及 Docker 镜像挂载。
- 已在现有 Ego 页面看到历史批量结果；本轮未点击“研判个股”或“生成预览”。新镜像健康检查通过，但当前页面没有可展开的真实候选行，因此没有宣称 UI 端到端已通过。
- 知识网测试全集：`433 passed`；另含三日预览/研判服务在内的定向回归 173 项通过。未跑全仓测试、回测或真实效果检查；未请求真实供应商/模型。
- 当前容器已经包含本次代码，但由于按整个工作树构建，它还包含其他未提交代码。没有启动真实采集，也没有发布到线上。

## 2026-11-15 定时收盘数据路径与页面方向状态

- 用户确认：研判/预测继续使用盘后定时采集和本地落库；不同来源格式由项目适配层统一，不在页面请求时另起网页抓取或即时供应商请求。
- 已核对调用链：scripts/eod_collector_scheduler.py 的盘后任务调用 data_store.eod_market_data_adapter.fetch_eod_daily_batch()，适配层把新浪、东方财富/efinance、平安终端导出等来源归一成规范日线后生成不可变 EOD 快照；StockKlineService.get_payload(purpose="current_review") 先读该快照，未满足准入时不回退到页面即时取数。快速研判的当前模式注入的就是这个 STOCK_KLINE_SERVICE。
- 单位边界：规范快照/研判契约使用成交量“股”、成交额“元”；仅为兼容旧 market_daily 表，定时任务另写成交量“手”、成交额“千元”。不得把旧表字段直接当作规范预测输入，也不得在单位未声明时猜测换算。
- 页面：每个返回股票行都保留“三日走势”入口，不依赖推荐资格；新增清晰的“因子候选（研究）”状态及候选方向显示。只有模型返回状态为 candidate_score_only 且方向在 up/down/abstain 白名单时展示看涨/看跌/弃权；其他情况显示未产出/不可用并保留原因，不从原始分数推断方向。详情文字同步澄清候选方向是未校准研究输出。
- 静态核对：research/knowledge_graph/forecast.py 对候选方向的 limitations 描述此前错误声称“不输出方向”；现改为“方向与 raw score 都是未校准研究输出，概率为空，均非正式预测”，与函数返回契约一致。
- 本次没有运行 pytest、浏览器、容器或真实采集；因此只记录源代码路径和静态实现，实际页面渲染及运行容器更新仍待统一验收。定时任务的来源权限/字段完整门禁维持现有契约，没有伪造 ready 或 source authorization 状态。

## 2026-11-15 行情读取入口收敛与采集范围核对

- 新增 `data_store/market_data_service.py` 作为日线行情的应用层统一入口；它复用已有的日线路由、来源归一化、盘后批次适配器、不可变快照读取和旧行情表补数实现，不重复实现供应商传输或字段转换。
- 已将盘后 scheduler、盘后快照回读、研判补数任务、个股评分、分层 EOD 核对脚本、行情回填脚本和机会池日期补齐调用改为通过该入口；调用方不再直接选择日线供应商。`eod_market_data_adapter` 内部仍调用底层 `daily_market_data_service`，这是统一入口后的实现后端，不是另一个应用调用口。
- `analysis/opportunity_scorer.py` 中两个旧路径的未使用 `ohlcv_fetch` 导入已移除；旧兼容回退代码本体尚未删除，本轮没有改变其评分行为。
- 用户确认盘后采集名单限定沪深主板、排除 ST。当前代码前缀规则在 `data_store/stock_universe.py`，主板范围为深市 `000/001/002/003`、沪市 `600/601/603/605`；名单保存、批次请求和旧标准行情表写入均有范围过滤。
- 盘后批次先过滤非主板和名单中已标明的 ST，再复用 BaoStock 备用日线接口核对目标交易日的 `isST`。只有明确的 `0` 进入行情合并，`1` 和未知分别记入批次日志并留在请求分母。备用日线阶段复用同次查询结果。当前默认来源登记尚未确认 BaoStock 的日线研判用途，运行时若沿用该配置，无法确认的标的会被跳过。此项尚待统一运行验收。
- 通用图表/分钟 K 仍保留 `StockKlineService` 的展示适配路径；量化回测仍保留其原有历史行情实现。此次统一范围是研判/预测和盘后采集使用的日线 OHLCV，不把资讯、财务、资金流等不同数据合同强行并成同一种日线接口，也未改变量化交易逻辑。
- 静态复核确认统一门面的路由与范围过滤代码；未运行测试、编译、真实数据请求、采集或容器重建。工程行为和 ST 名称解析仍待后续回归验收；预测效果不在本记录中宣称。

## 2026-11-15T08:45:57 接手收尾与静态核对

- 客户窗口停止后由当前会话接手。盘后采集名单按用户确认的沪深主板、排除 ST 执行，不修改通用量化交易范围。
- 更正上一节 ST 核对路径：优先使用已落地的目标交易日平安终端导出名称（非空有效名称）；无该证据时才使用 BaoStock 同交易日 isST。0 允许继续，1 排除，未知保留为失败/待补原因，未冒称非 ST 或采集成功。BaoStock 配置或网络不满足时仍有缺口，未实采验证。
- 当前日线候选诊断在正式预测快照保存成功后，通过现有 append_status 追加 candidate_diagnostics 事件；绑定 request_id、forecast_id 与事件摘要。写入失败独立返回 candidate_persistence=failed 并记日志，不冒称候选已归档，也不覆盖正式快照。
- 页面独立运行按钮显示本次请求、预测编号、候选归档状态与事件摘要；重复运行复用引用区域，避免不断追加旧引用。它不覆盖原批次结果。
- 静态核对：git diff --check；调用链为 run_review → repository.append_status → 现有不可变追加流 → get_forecast/list_events。未执行 pytest/unittest/编译/回测/真实行情请求/采集/容器重建，不能视为动态验收。
- 剩余：完整批次候选槽位与失败重试历史尚未接通；无预测快照时诊断尚无独立持久化归宿；正式发布头消费及已冻结输出映射尚未完成；后续统一回归和浏览器验收仍需执行。

本轮文件 SHA-256：

- `data_store/eod_market_data_adapter.py`: `1162d3de1096f88b3b7e6ad0efb324a74e268ede0639f8efc34cd00d0c79917a`
- `data_store/reserve_daily_sources.py`: `9b54e7d7bfa686fa0da86bb72447affa9133632fae96a87f6df3d223153aacba`
- `data_store/pingan_terminal_source.py`: `326761e5d5237b2a6035f1ce6438235e6498a76c2743553c5a902f92667bbbfd`
- `data_store/market_data_service.py`: `2a9d1579d7d634297add041c9385c010a4610d3947f32ff0cd83e83cc5516997`
- `webui/services/review_orchestration_service.py`: `852f5b3ded0c05c15d49d2083b0e4d13360705ad853a446bfe167122ffcc4abd`
- `webui/templates/stock_analysis_home.html`: `a7e81c26339d5d04cf8387c04291092813a769cdffd22040a57802b0818a8084`

## 2026-11-15T09:20:28 批量日线候选接入（待统一测试）

- 调用链：core 批量 worker → DailyReviewBatchService → 冻结 cohort → 串行调用同一 run_review → 保存开始/终态事件 → details.daily_reviews → 股票行 → 原研判链候选区。低分、未推荐不影响名单。
- 复用 DailyForecastRepository 的严格 JSON、锁、路径检查与 fsync，名单不可覆盖；单条事件原子保存并校验摘要，避免逐只扫描整批。请求名单保留原始 tokens、唯一代码和执行名单。
- 请求槽位明确不是统计评价单元；没有绑定模型时 no_output，不能把 B0/B1 当成新模型成功。异常、缺数据、未安排执行分别保存。历史日期和仅采集请求不调用当前 runner。
- 应用日线研判读取 local_only 收盘快照；缺快照不进入后续供应商路径。通用图表默认行为保留。原有当日/ready/30根要求仍在，休市日适配另待核对。
- 已写4项待验用例：完整分母与异常继续、历史防串用、事件幂等/冲突/篡改、本地缺快照不访问供应商。未运行测试/编译/回测/真实请求/采集/容器。跟踪源码 git diff --check 退出0。
- 尚未完成：批量模型选择与 KG model/trial 绑定、重试恢复、评价配对、正式 release-head 输出映射与消费、统一回归及浏览器验收；效果 not_confirmed。原有客户改动保留，未批量提交。

- `data_store/daily_forecast_repo.py`: `dfb7df60372a500c2415dd232d3301f3d031dbc3eb4e740e38b9228a6131f3df`
- `webui/services/daily_review_batch_service.py`: `2f9873725e7f199c069a1064175bf07c03dd55d733ffd8727cc10b7b09bc3897`
- `webui/services/capture_kline_service.py`: `757cdbbd0aceeff9b097d42b5f0793856761f6d6093f4a0e60a3fa527d75f2d3`
- `webui/services/review_orchestration_service.py`: `852f5b3ded0c05c15d49d2083b0e4d13360705ad853a446bfe167122ffcc4abd`
- `webui/core.py`: `36ea739c7b56c2642b703ded0ef124c515df88ab1ef1a1302a752122b1310de6`
- `webui/templates/stock_analysis_home.html`: `fab915a371832f33b21bebc63e3b3d2b353b66eda39c0c0b300ec42b88053285`
- `tests/test_daily_review_batch_service.py`: `121b29ac489b358ebd0010b9da2927a7c9bbf10fed6a41c58118badaaaff74ce`

## 2026-11-15T10:05 批量全量预测槽位与页面状态补齐（待统一验收）

- 用户确认的盘后采集名单口径维持沪深主板、排除 ST；采集入口和证券范围过滤仍按 data_store/stock_universe.py 与 EOD 适配层执行。本次只调整批量研判结果展示，不扩大采集范围。
- Quick Review 完成结果现在按冻结 cohort 的完整代码名单生成三日预测/候选状态槽位，低分、未推荐、未执行和归档失败均保留一行。cohort 归档失败时退回显示原始已规范请求名单，并给出失败原因；不会把缺失槽位静默省略。
- 三日方向仅在实际返回快照 data_status=available 且 T+3 horizon availability=available、存在数值方向时展示；不从研判分或候选 raw score 猜方向。预测保存状态、候选方向和事件引用分列；方向可看跌/横盘/看涨。无输出保持“未产出”并展示原因。
- 股票名称先取批次结果，再取页面进程已有行情缓存；不为渲染逐股触发新行情请求。缓存无名称时明确显示“名称待获取（代码）”，保留完整行。
- 页面每页显示50个槽位；分页事件绑定当前区块并在翻页后重新绑定，支持连续翻页。结果全量已进入 job 结果对象，页面只分页渲染，不将推荐表的50行展示上限误作三日预测请求分母。
- 静态核对 git diff --check 返回 0。未运行 pytest/unittest、编译、浏览器、批量任务、容器或真实行情请求；因此这里只能报告源码接线和差异格式通过，页面行为与真实数据结果仍待统一验收。
- 本轮关键源码 SHA-256：
  - webui/core.py: 68DCC27970F3AC021A3E5B34D9960F3ADAF00B4BCBE607C04BBF66DBEDF22848
  - webui/templates/stock_analysis_home.html: 038F6546C5FB5219F3CFD0B9332B8F9CD3EA381E4CE5E6C868050FE033DB83E9
  - data_store/daily_forecast_repo.py: 25AAAEEB2E2AB3E424197AF9A7E05D1E0DC5D23DF1A5A57EB48268B3E12445A6
  - webui/services/daily_review_batch_service.py: 2F9873725E7F199C069A1064175BF07C03DD55D733FFD8727CC10B7B09BC3897
  - webui/services/capture_kline_service.py: 757CDBBD0ACEEFF9B097D42B5F0793856761F6D6093F4A0E60A3FA527D75F2D3


## 2026-11-15T10:53:56+08:00 接手后续批量结果与发布头状态接线

- 用户确认采集名单口径为沪深主板、排除 ST；现行统一名单 `data_store/stock_universe.py` 的主板前缀为 `000/001/002/003/600/601/603/605`。EOD 适配层先按代码/名称过滤，再以目标日平安终端名称或 BaoStock `isST` 复核；ST=1 或状态未知均不合并为合格日线。此范围仅用于当前盘后采集/研判名单，不扩入量化交易链路；本轮未触发真实采集。
- 新增知识网只读 `GET /api/research/knowledge/factor-release`，由主 Web 进程通过现有 in-process WSGI application service 读取 release head；没有 HTTP 外连。缺 token、读失败或状态损坏时返回明确状态，不把错误伪装为 baseline。
- Quick Review 每批只解析一次发布头，并把状态/说明写入正式研判结果行和分数说明。没有 release 时标明沿用当前 70/20/10；有 release 记录但正式分值映射未接通时明确写“本次仍使用现行评分”。新增 `webui/services/formal_factor_release_service.py` 提供执行代码，不接收页面提交的 delta/权重。当前只读状态适配，不改变正式分数、方向、推荐或三日预测。
- 页面现有候选诊断/全量股票槽位切片继续显示每只请求股票、失败/弃权/未产出状态及可用的三日方向；此轮未进行浏览器验证。Kimi 布局参考和 UI 切片在既有提交 `23e0d09`、`cb7f39d` 中有记录；当前没有新的 Kimi 设计交付物。
- 静态差异检查：`git diff --check` 对本轮 release API/core/helper 返回无空白错误；Git 报告 LF→CRLF 提示。未运行测试、编译、浏览器、容器、回测、供应商请求或采集。
- 本轮工作树文件 SHA-256：
  - `data_store/stock_universe.py`: `E436ABF8D3BD5163585AEC59EF62D863C434BC6FDB3A94264D0F8D5B150E90CA`
- `data_store/eod_market_data_adapter.py`: `1162D3DE1096F88B3B7E6AD0EFB324A74E268EDE0639F8EFC34CD00D0C79917A`
  - `research/knowledge_graph/api.py`: `ED64B66D0C13F9911CCCCA0337748A8684B3729BF55A41F21E7AB9F4DB8AC1E9`
  - `webui/services/formal_factor_release_service.py`: `4DFBB6F1FADAE152DCDD2D86E979C7397072A37EF9BBC468CE51E54C643B6850`
  - `webui/core.py`: `2C2AE2724AD8FE18350F864E99CA5D3B63F344E143665CB84904B9A524016DA3`
- 未闭环：release schema/evaluation 尚无正式输出映射合同；新发布头仍 fail-closed、不改变 70/20/10。Candidate model/trial 没有从明确选中的冻结试验绑定到 Quick Review，所以 candidate model direction 仍可能 no-output。统一测试、浏览器结果、独立成熟样本效果验收和正式映射仍待后续实现/统一回归。

## 2026-11-15T11:40:04+08:00 候选冻结模型显式绑定到快速研判批次（待统一验收）

- Quick Review 现从服务端环境读取可选的精确模型快照 ID `LUMO_KG_CANDIDATE_MODEL_SNAPSHOT_ID`；Compose 和 `.env.example` 已传递该配置。留空表示未配置，不自动挑最新模型；页面请求不能提交模型 ID、阈值或概率。
- 新增受知识网 token 保护的候选快照只读 API。它只调用既有 ledger/PIT/trial 校验器，并返回该精确模型及 ledger payload hash、trial ID/hash；缺模型、越过锚点、账本/冻结试验不匹配均返回 unavailable，不绕过现有验证。
- 当前研判编排仅在已准入、非临时的当前日线请求中解析候选模型，然后将它传给既有 P0/B0/B1/C1 候选计算；诊断仍追加在同一正式预测快照事件流。候选输出的 `probability` 仍为 null，加载失败保持方向 unknown/unavailable，不填默认概率，也不改正式 70/20/10 分数、方向或推荐。
- 批量 cohort manifest 记录精确模型快照 ID/绑定状态；槽位身份 hash 加入该 ID，切换模型不会与旧槽位混同。没有配置模型时完整请求分母照常保留，逐槽位明确 no-output。
- 静态证据：`git diff --check` 针对本轮目标文件退出 0；Git 仅提示 LF→CRLF。未运行 pytest/unittest、编译、浏览器、容器、回测、外部模型/行情请求或采集。没有宣称动态验收或预测改善。
- 当前文件 SHA-256：
  - `compose.yaml`: `20DC0FC0866264F1FE23FA03AF63CF90E1BBD41CB74A335771136652EA02643E`
  - `.env.example`: `8B6BC8BC8452679827138224E931D1A2B6E43F2D339D48EEB308DF21B3D75235`
  - `research/knowledge_graph/api.py`: `0F245DC67F8792759DED1A9D2BE332A20EE8795EC919EF5CD7D6C06179939A6B`
  - `research/knowledge_graph/service.py`: `C9CC4FBBA09C7F9B4756BA6F35E20396007782D3ECA33329B9FCE1D19AEFDD04`
  - `webui/core.py`: `9C9175B13E12AE8EF7F20C88D103749CADE8F38992D64CF12627C54AFA199763`
  - `webui/services/review_orchestration_service.py`: `2A279DEE0EBF2D203A5D785D5E51A41388A86F85AAFF9EF65F36C820DD8DAFCB`
  - `webui/services/daily_review_batch_service.py`: `19CBDE90B0202C1A281D73F6A94DCFB8149A3EA3D2155B9E5856A7542CBFA6EC`
  - `webui/services/knowledge_graph_candidate_model_service.py`: `CB7C79D89AC11A4B722B03CCE316D3B525C169CF2C8FB4DA87C2069D90900D39`
- 未闭环：运行容器尚未重建，候选模型 ID 尚未配置；当前 Quick Review 的自有批量 attempts 尚未与知识网 `candidate_unit/candidate_attempt` 原生生命周期统一；正式 release-head 仍无批准的输出映射，因子未改变正式评分；候选状态页面/浏览器、统一工程回归及成熟标签效果仍待验收。

## 2026-11-15T12:02:35+08:00 缺少候选模型截距时 fail-closed

- 静态检查发现候选 raw-score 路径使用 `weights.get("__intercept__", 0.0)`；模型/账本权重缺少截距时会被默认为零继续生成方向。已改为缺少截距即 `unavailable`，方向 `unknown`、概率 `null`，不计算 raw score。
- 新行为依赖代码哈希；旧模型若绑定旧 pipeline hash 将由既有 hash 门拒绝，需按新冻结代码重新训练/绑定，不自动兼容或回退旧模型。
- 本次未修改既有 70/20/10 公式、C1 预注册参数、其他历史规则；它们是旧链/冻结候选协议的既有值，并非缺数据概率兜底。新候选权重来自显式冻结试验训练产物；没有合格数据/模型仍保持 unavailable/unknown/null。
- 仅做源代码审阅与差异定位，未运行 pytest/unittest、编译、浏览器、容器、回测或真实数据请求；需统一验收补齐缺截距待测断言。
- `research/knowledge_graph/forecast.py` after this change SHA-256: `A59DFE65F98CA0C93E823E0C41FB5EEA59FC426612C07340629A9AF401A32BDE`.
## 2026-11-15T12:24:42+08:00 Quick Review 到知识网配对账本的静态接线审计

- `research/knowledge_graph/service.py::import_daily_bars()` 具有来源权限、证券身份和原始行归档检查；`research/knowledge_graph/api.py` 当前有 `/forecast/daily-candidate`，但没有调用该导入方法的 authenticated API route。Quick Review 输入由 `StockKlineService` 提供本地规范日线，尚未形成 KG `bar` 记录及其 `input_refs`，因此不能直接用现有 daily-candidate API 创建可用于配对晋级的 KG forecast snapshot。
- Quick Review 自有 cohort/attempt 仍在 `DailyForecastRepository` 追加保存；它保留完整请求槽位，但不等同 KG 的候选试验/标签配对账本。不得把“页面完成”或自有 attempt 当成 paired evaluation 已完成。
- 静态核对源码 SHA-256：`service.py` `C9CC4FBBA09C7F9B4756BA6F35E20396007782D3ECA33329B9FCE1D19AEFDD04`；`api.py` `0F245DC67F8792759DED1A9D2BE332A20EE8795EC919EF5CD7D6C06179939A6B`。本轮只读源码、未碰 runtime 数据；未运行测试、编译、容器、页面或外部数据请求。

## 2026-11-15T12:59:00+08:00 数据可获取性验证与成交额缺口补充

- 运行库 `runtime/data/lumo_data.sqlite` 只读盘点：日线 `1,321,416` 行、`2,820` 个证券代码，日期范围 `2024-09-26` 至 `2026-11-13`；OHLC、成交量无空值，成交额缺失 5 行，均为 `600028` 的 `2026-11-09` 至 `2026-11-13`。另一只抽样 `600699` 的本地行情可读，但新浪返回的成交额为空。
- 实际单票单日请求 `600699 / 2026-11-13`：东方财富请求发生 `ProviderTransportError`，其 efinance 备用返回空；新浪返回 1 行，来源契约为 raw/unadjusted，但成交额为空。Baostock 同日返回 1 行且成交额有值，未写入运行库。
- 对全部 5 个缺口请求 Baostock：返回 5/5 行均带成交额；每行 open/high/low/close/volume 与运行库原行逐项完全相等。通过 `data_coverage_repo.record_observation_only()` 追加不可变观测批次 `deca62f5-b51a-45c0-bb7b-b25076044a0c`（known raw/unadjusted、`raw_only`、5 行）；原 canonical `ohlcv` 未被更新或覆盖。
- `data_store/daily_market_data_service.py` 新增成交额字段补充：只读成功、来源授权可用于当前用途、复权契约明确为 raw/unadjusted 的补充观测；逐日要求 OHLCV 精确匹配；不同来源成交额冲突时保持缺失并标冲突。补充值只出现在统一行情读取结果，并携带来源批次/契约/载荷哈希引用；不改 canonical 行，不填默认价格、评分或预测概率。
- 按用户要求做了运行数据路径验证：`get_daily('600028','2026-11-09','2026-11-13', purpose='current_review', allow_fetch=False)` 返回 5 行，成交额非空 5/5，补充来源 `baostock`；验证时未再次请求网络，也未写 canonical 数据。上述是定向数据获取/回读检查，不是 pytest/unittest 全量回归。
- 数据缺口仍需持续监控；本次仅确认并处理当前运行库识别出的 5 个成交额空值。知识网 `bar` 账本仍未接 Quick Review 当前批次的输入引用，正式配对评价/模型效果也未验收。没有运行测试套件、编译、回测或容器重建。

## 2026-11-15T13:49:16+08:00 批量候选槽位与单股研判事件绑定

- 批量 runner 现在把 `cohort_id`、槽位哈希、`attempt_id`、目标版本和精确候选模型快照 ID 传给同一条单股研判入口。单股服务校验字段集合、ID 格式、槽位哈希、由槽位/attempt 重算的 request ID，以及模型 ID 与服务端冻结配置的一致性；冲突会拒绝，不会另造评价单元。
- 批量研判的候选诊断、已保存的候选事件及早退失败状态都保留同一 `batch_context`，因此页面结果和不可变批次状态事件可按 cohort/slot/attempt 对照。原正式预测和评分字段不改，批次槽位仍明确是请求槽位而非独立统计样本。
- 知识网新增受现有 research token 保护的晋级审批和 factor-release 写 API：审批只接受完整评价 ID、reviewer ref 与理由；发布/回滚要求预期 revision 与唯一操作字段，服务端仍复核通过评价/审批账本并追加不可变 release revision。响应显式 `formal_scoring_applied=false`；目前 release head 仍不会改写正式分数。
- 这一步只补上主应用批次与研判事件之间的精确关联，**没有**把行自动伪装成 KG 原生 `candidate_unit/candidate_attempt`，也没有生成配对效果或因子晋级结论。仍需完成 Quick Review 本地输入到 KG bar/input-ref 的有授权、PIT 可验证桥接，然后将同一 cohort 的 M0/M1 与成熟标签装配给冻结评价器。
- 验证边界：`git diff --check` 对本轮目标文件通过；未运行 pytest/unittest、编译、浏览器、容器、回测、真实行情/模型请求或采集，未宣称动态验收。
- 当前文件 SHA-256：
  - `webui/services/daily_review_batch_service.py`: `5F207F22B6636571471E7ABCF510F7BFBE3DBD027A2CABE498FDC93CE71ED95B`
  - `webui/services/review_orchestration_service.py`: `B09D8B377E44583B3DE3034D4D6A82B8C8D4AC38F4023C0B2804DC88EB91566E`
  - `research/knowledge_graph/api.py`: `BBB20C60C2EFEFEBC55FB3434D335323720B876BD1942811F3241C4AF3311B69`
- 剩余门槛：KG 运行库尚无 Quick Review bar 账本来源链；当前本地来源策略将 Baostock 的历史研究/模型训练用途保留为 pending，不能自动宣称授权；容器仍需在统一代码收尾后更新；配对评价尚无可证明成熟的前瞻标签，效果状态保持 `not_confirmed`。

## 2026-11-15T14:37:10+08:00 平安终端成交额缺口交叉核对

- 在平安证券金融终端 2.0 对 `600028 中国石化` 导出 2026-11-09 至 2026-11-13 日线，界面显示“不复权”，导出成功，共 5 行；原始文件及清单保存在 `runtime/data/intake/pingan_terminal/`。原始导出 SHA-256：`B0A43CAFEEF69BD9B6438B562BE8E1454B3114A5EF6CCE3267874971B97FA8D9`；清单 SHA-256：`F545F9E0E34B721B7155761FC4DDC7FAA838E7B77D892298AE1B8A92EAF7940A`。
- 当前正式导入脚本 `scripts/import_pingan_terminal_export.py` 的 dry-run 拒绝该历史 K 线文本：`无法识别导出编码或缺少股票代码表头`。此适配器针对带证券代码/名称列的终端表格导出，不适用于单股历史 K 线文件；本次没有绕过导入契约，也没有写入观测账本或 canonical `ohlcv`。
- 终端导出成交量是整数，逐日与规范缓存相差 -2、-3、+5、0、+4 股；终端成交额也是整数，和现有 BaoStock 原始观测的两位小数分别相差 +5.17、+49.25、+4.52、+5.50、+4.14 元。现有跨源补额要求 OHLCV 精确一致，因此这份较低精度的终端导出没有被提升为逻辑输入。
- 再按项目真实读取服务执行定向检查：`get_daily('600028','2026-11-09','2026-11-13', purpose='current_review', allow_fetch=False)` 返回 5 行，成交额补充 `requested=5, filled=5, unresolved=0`，均来自已存 BaoStock 观测批次 `deca62f5-b51a-45c0-bb7b-b25076044a0c`。因此 canonical 数据表仍有 5 个 NULL，但当前研判读取路径没有成交额缺口；未发网络请求，未改 canonical 行。
- 本次仅做终端导出、格式/精度核对和真实读取路径检查；未运行 pytest/unittest、编译、回测或容器操作。
## 2026-11-15T21:55:46+08:00 收盘快照知识网导入接口回归

- 修复 `/api/research/knowledge/market/daily-snapshot/import` 的交易所映射。SH/SSE 统一绑定 SSE，SZ/SZSE 统一绑定 SZSE；供应商证券代码后缀使用 SH/SZ。未知交易所返回 422，避免被当作成功空导入。
- 新增四项定向回归，覆盖快照原始行哈希和证券身份引用留存、篡改拒绝且不写账本、跨供应商字段来源保留完整拒绝分母、Flask 真实路由的 SSE 到 .SH 映射及无效交易所拒绝。
- 本轮用 .venv-webui Python 直接调用已有 12 项 T3 测试和新增 4 项测试，16/16 通过，失败 0，耗时 2.262 秒。未使用 pytest runner，不代表全量回归通过。全部临时合成数据，无网络请求、真实数据写入或服务启动。
- 测试明细位于 D:/电子书/服务器/scheduled_import_verification_20261115.json。当前源码 SHA-256 如下。
  - research/knowledge_graph/api.py — D66D29F9B7A0D5B2551B777A8528C759B6AC79915904DE3282103E35C5AF7D93
  - research/knowledge_graph/service.py — 76051A462DFDC4EFC781E889AB75CD5BF83E1D1264F9C3B3AB784767E136A7A2
  - tests/test_knowledge_graph_scheduled_snapshot_import.py — A2B528DBBE02515E68E4F9BD498A564F14BF2080AA1DC61464B83DBABF0EF595
- 调用链复核发现，当前 Quick Review 仍直接调用 build_daily_research_candidates，尚未自动调用收盘快照导入接口或 KG forecast/daily-candidate 归档接口。不能据本次接口测试宣称已完成自动端到端接入。后续需在采集落盘后建立 bar 账本并按同批快照绑定正式请求；不可在请求后回填账本并伪称请求前已存在。
- 剩余验收包括自动采集到 KG 账本桥接、相同目标期配对评价、因子发布对正式评分的实际应用与回滚、更新容器后的页面验证。没有新的真实成熟标签，效果维持 not_confirmed。责任人为本会话，关闭条件为真实调用链和对应回归证据齐全。

## 2026-11-15 收盘采集到知识网账本自动桥接

- 新增 data_store/eod_knowledge_bridge.py。读取同一份 ready 快照并验证原始内容哈希一次，按股票/交易所/来源分组，复用现有证券身份目录及 import_daily_bars 的来源、时点、单位和原始归档校验。没有有效身份的行明确计为拒绝；不生成证券上市日期或来源授权记录。
- scripts/eod_collector_scheduler.py 在不可变 manifest 写完后自动发布至主应用同一 KRONOS_USER_DIR/research/knowledge_graph 账本。独立 knowledge_graph 回执保存在 worker last_result_detail，不修改 manifest。单组失败保留完整分母；账本写入失败不抹去已成功的行情快照。非 ready 快照跳过发布。
- 单股接口和批量采集桥接共用已验证快照导入实现，批量过程不会按股票重复读取整个快照。原始归档失败不允许 bar 入账。
- 本轮直接调用 12 项已有 T3 测试和 8 项接口/桥接回归，共 20/20 通过，失败 0。覆盖真实 Flask 路由、原始行篡改、完整分母、缺身份、原始归档失败、调度器实际调用与失败保持，以及真实临时 SQLite 写入两次后仍只有一条 bar。不是 pytest 全量回归；无联网、真实服务启动或运行数据写入。
- 完整测试明细和当前源码 SHA-256 记录在 D:/电子书/服务器/eod_knowledge_bridge_verification_20261115.json。
- 仍未完成页面请求到 KG forecast/daily-candidate 的自动归档和配对评价装配。当前容器未更新，不能将 dev 源码验证当成运行容器已生效。实际运行库身份/来源登记与 ready 快照是否齐全必须按真实记录验收；效果保持 not_confirmed。责任人为本会话，关闭条件为采集—账本—页面请求引用实证贯通及回归通过。

## 2026-11-15 页面研判候选归档已接入，正式 pytest 定向回归

- webui/core.py 为主研判服务注入 candidate_archiver。ReviewOrchestrationService 在当前日线输入已接纳后，将同一 records/input_contract、来源快照引用、请求 ID、模型 ID 和批次信息送至知识网归档；回执写进同报告 candidate_diagnostics.knowledge_graph_archive，再进入既有候选事件持久化。
- 新增 knowledge_graph_review_archive_service.py，按真实账本和请求时刻解析唯一证券身份，通过主应用同进程受认证的 forecast/daily-candidate API 归档。缺身份、缺 token、请求失败和回执不完整均返回明确状态。归档失败保留已计算的原研判结果并记录失败，没有替代概率。
- 新增回归覆盖缺 token 时不初始化存储、真实 Flask/SQLite API 保留 unavailable 槽位、页面传递原始输入一致性、归档失败时保留预测及错误状态。
- 查实项目 .venv-intraday 已有 pytest 9.1.1。此前在 .venv-webui 安装 pytest 的尝试未成功，原因包括代理连接失败及官方索引未解析到版本；没有据此声称安装成功。改用已存在的项目测试环境。
- 正式命令为 .venv-intraday/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp D:/电子书/服务器/pytest_review_archive_20261115 tests/test_knowledge_graph_review_archive.py tests/test_review_orchestration_service.py tests/test_knowledge_graph_scheduled_snapshot_import.py tests/test_knowledge_graph_t3_instrument_bar_binding.py。最终 42 passed in 10.23s，退出码 0。
- 初次正式运行出现 8 项失败，其中 7 项为 Windows 沙箱默认临时目录过长，1 项为新测试人为设置未来生成时间导致归档拒绝。改用工作区短临时目录并修正测试时钟后原范围全部通过；未降低业务时间或来源校验。
- 仍需闭环实际运行的证券目录/来源登记、收盘快照及后续成熟标签。知识网当前把 anchor_at 同时用于信息截止与目标锚日，跨非交易日请求仍需显式区分交易日锚点再覆盖标签链路。容器未重建，未宣称页面运行版本已生效或预测效果改善。责任人为本会话。

## 2026-11-15 非交易日目标锚点与同报告归档回执

- 知识网保留 anchor_at 作为真实信息截止时刻，新增 metadata.target_anchor_date 表示已验证的最后一根日线日期。日线研判归档从通过账本逐行匹配的 P1 records 生成该日期，纳入 feature hash 与快照身份。日期晚于信息截止时刻会拒绝；旧快照继续沿用原 anchor_at 日期。
- P1 账本验证按显式交易日锚点读取行情，同时继续要求每条来源观测和账本记录在请求截止前已存在。标签服务与 build_label 共用 target_anchor_day，周日请求以周五为锚点，目标为之后前三根有效个股日线。没有将账本时间回写成过去。
- 新增三个目标锚点回归，覆盖周五到下周三成熟标签、旧快照兼容和未来锚点拒绝、周日请求匹配周五账本且拒绝未来写入的记录。与标签/配对分母、页面归档、研判、收盘桥接、T3 身份测试一起正式运行，52 passed in 7.69s，退出码 0。
- 页面单股候选运行结果新增知识网记录状态、快照 ID 和失败原因，与已有请求、正式预测和候选事件摘要一并展示。本次未做运行容器/浏览器验证。
- 剩余事项仍为实际证券目录和来源登记、真实快照导入与运行容器更新、配对评价装配与因子发布应用/回滚闭环。工程测试通过不构成真实样本效果提升。

## 2026-11-15 知识网逻辑完整回归与剩余工程门

- 对 tests/test_knowledge_graph*.py 运行正式 pytest 回归。首轮在 test_knowledge_graph_main_application.py 的主应用原生服务器 TestClient 集成测试处持续等待，仅已输出 6 个通过，未取得最终结果。确认进程命令包含本轮专用 pytest_kg_full_20261115 临时目录后停止对应 pytest；未将等待项记作通过。
- 设置 KRONOS_OFFLINE_TEST_MODE=1，将上述原生服务器测试单独保留，其余知识网测试使用 .venv-intraday Python + pytest 9.1.1、-p no:cacheprovider、工作区短临时目录 pytest_kg_domain_20261115 运行，最终 452 passed in 42.06s，退出码 0。覆盖候选单元/尝试、原始归档、来源时点、身份、检索、模型、标签、分母、试验协议、晋级审批和回滚，以及新增收盘桥接、页面归档和非交易日目标锚点。
- 未闭环的原生主应用测试保持未通过，不用领域测试结果替代它。后续需定位原生服务启动/退出等待并完成运行容器及浏览器验证。
- 对技术基线重新审计确认 R5 仍有源码缺口。formal_factor_release_service 当前遇到 released 发布头仍返回 formal_score_mapping_not_available，发布账本尚不能实际改变正式评分。需要将事前冻结的评分映射与获批模型、评估和正式评分合同绑定后，通过现有评分接口应用，并验证发布/回滚的真实行为。不得凭方向模型原始分任意构造上涨概率或给正式分添加默认系数。
- 当前真实 runtime/research/eod_snapshots manifest 数仍为 0，runtime/research/knowledge_graph/research.sqlite3 尚不存在。自动桥接源码已存在不表示已完成真实数据端到端。现有股票历史数据位于其他主运行库，不应将这两个缺口表述为全部本地行情缺失。

## 2026-11-16 真实页面验证、当前模式误判修复与行情缓存选择缺口

- 已构建 dev 工作树镜像 sha256:06c45460708bcdd57873b3495dfc1d099841ea9bf889b51a0e8ae1265b1b81fd，并更新 lumo-trade 与 eod-collector；应用 running/healthy，采集器 running。工作树包含尚未统一提交的其他源码，镜像不等同于纯 Git 提交构建。
- ego 任务空间 2 中打开 /desktop/quick_review，对士兰微 600460 提交一次页面研判。任务完成，但评分报 DailyRangeUnavailableError/database is locked，候选被 historical_candidate_requires_point_in_time_snapshot 阻断，三日图未生成。本轮真实流程未验收通过。
- 查明当前模式误判的源码原因。quickHistoryDateRange 在没有选择日期时返回 start/end 都为空的对象，startBatch 却无条件给缺少 end 的对象填今天，导致后端误判为历史区间。已改成只有 start 非空才补 end。直接提取真实 startBatch 的请求构造代码运行 Node 断言，未选择、显式区间、仅开始日、普通批量四种场景全部通过。此修复在上述镜像构建后，尚未更新容器。
- 宿主与容器只读直查均可读取相同行情库，journal_mode=delete，schema_version=33，士兰微 canonical 485 行，日期 2024-10-16 至 2026-10-15。不能把 485 行数量当作当前请求区间完整。
- 在容器通过统一 get_daily 只读重放 2026-09-01 至 2026-11-13，明确返回缓存交易日缺口，耗时 20.513 秒，本次未再出现锁；没有发供应商请求。原页面的锁问题仍须追踪并发现场，不能据此宣称已解决。
- 不可变观测中另有已知口径的 Tushare/Sina 各 250 行覆盖至 2026-11-13，以及平安终端 25 行。源码复核发现 _local_raw 优先使用已知口径 canonical；canonical 不完整时尚未尝试完整的已知口径观测，容易重复补数或错误报告缺缓存。下一步应修复整段同来源观测选择，保留源合同与原始批次引用，不跨口径拼价。
- 本轮 pytest 正式逻辑回归此前为 461 passed in 44.58s；真实数据/页面失败仍单列。目标保持未完成。

## 2026-11-16 完整本地观测优先复用修复

- daily_market_data_service._local 在规范缓存或首选观测缺少请求交易日时，扫描其他已知 raw/unadjusted 合同，只有同一合同的有效序列完整覆盖请求交易日才整段选用。保留实际批次 ID、载荷 SHA-256 和接收时刻，不拼接不同合同、不覆盖规范缓存。
- 新增真实临时 SQLite 回归，证明旧缓存 3 行价格 10、完整观测 4 行价格 20 时读取整段 20，原缓存仍为 3 行价格 10，且禁止任何供应商请求。与现有 daily_market_data_service 回归一起 10 passed in 3.86s。
- 扩展至 daily_data_reconciliation 的首次测试共 15 passed、1 failed。失败项 test_eod_fetcher_queries_all_configured_sources_and_writes_one_canonical_row 未调用其 mock 供应商，尚需定位配置/适配器路径；未记为通过。
- 真实宿主 get_daily('600460','2026-09-01','2026-11-13',allow_fetch=False) 本轮被 SOURCE_RIGHTS_LICENSEE_UNSET 阻止，未取得成功读取证据。需核对宿主重放与容器开发使用策略的配置差异，不能跳过策略或填造主体。源码修复尚未重建进容器。

## 2026-11-16 完整观测在宿主与新容器中实证回读成功

- 宿主重放补齐与应用一致的 KRONOS_CONFIG_DIR=runtime/config、KRONOS_USER_DIR=runtime 后，统一 get_daily('600460','2026-09-01','2026-11-13',purpose='current_review',allow_fetch=False) 成功返回 48 行，首末日期匹配请求，来源 tushare，缓存 immutable_observation，引用 1 个原始批次，online_observed=False。未变更使用主体或授权登记。
- 前次采集合并回归失败有两个测试前提缺失。mock 尚指向旧 ohlcv_fetch 入口，且缺少新版适配器要求的当日非 ST 身份证据。将 mock 对准统一服务，提供合成当日非 ST 终端行及显式合成收件箱结果，保留全部原来源调用、规范行和对照来源断言，避免测试触发真实来源。修复后相关回归 17 passed in 3.31s。
- 已构建镜像 sha256:b8b4e93f87a563b25a19169713b1da60bfb0844d595e319cc399798cbe7993c9，更新 lumo-trade 与 eod-collector，命令退出码 0，保留 runtime 数据挂载。包含完整观测选择与未选日期误判修复。
- 新应用容器内再次执行相同统一服务只读重放，返回 48 行、tushare、immutable_observation、1 个批次引用、online_observed=False，退出码 0。因此这段本地数据读取已取得宿主和新容器双端证据。该容器调用等待时间较长，性能仍需核对，未宣称数据库锁的并发现场已解决。
- 仍需新页面请求端到端复测、正式收盘快照/KG 身份来源登记及配对评价链路验收；这些不能用本轮 48 行读取结果替代。预测效果保持未确认。

## 2026-11-16 新镜像真实页面复测

- ego 空间 1 中对士兰微再次提交一次当前研判，观察同一任务直到完成。页面不再出现 historical_candidate_requires_point_in_time_snapshot，当前模式误判修复已取得运行页面证据。
- 页面证券名称、价格及行业概念可见；数据采集汇总为 1/1，但评分仍报 DailyRangeUnavailableError/database is locked，完整分和预测快照均未生成。候选状态 blocked_data/gate_blocked。采集成功不能替代评分/预测成功，此次端到端仍失败。
- 容器日志同时出现 K-line cache write failed for 600460/240: database is locked，以及未关闭 SQLite 连接的 ResourceWarning。现有包装异常没有打印评分失败原始调用栈，已在 opportunity_scorer 对应异常处理加入 logger.exception，保留股票代码和完整堆栈供后续锁点定位；此日志补充尚未构建进容器。
- 浏览器验证已 finish 并保留结果页。未重复提交任务、未填补默认分数或概率，未把 48 行单独回读成功等同于页面流程成功。仍需数据库并发锁定位、收盘快照/KG 数据链和配对验证完整验收。

## 2026-11-16 本地行情读路径移除 schema 写操作并对齐账号隔离

- 复核发现 _local 每次读取行情前调用 data_coverage_repo._ensure_tables，包含建表和 CREATE TRIGGER。已将 _local 改为 readonly_conn 作用域读取，缺少数据库或必要表时返回未命中，交给明确的采集/写入路径初始化；规范行情和不可变观测查询均使用该只读连接，退出作用域即关闭。
- 账号边界复核发现 readonly_db_path 先取共享 KRONOS_SQLITE_PATH，而 db_path 会优先活跃账号目录。为避免新只读入口跨账号读取，已对齐优先级：普通活跃账号使用自己的 accounts/<id>/data，legacy 兼容明确共享路径，无账号时继续现有显式路径/数据目录默认规则。路径解析不执行迁移或创建目录。
- 新增回归验证读路径不调用 schema 初始化、缺库读取不创建数据库、普通账号不误读共享库及 legacy 路径兼容。此前原读取/合并回归 17 项通过，增加前两项后 19 passed in 6.09s；账号边界用例另随同组继续核验。
- 这些改动消除一处读路径写竞争并修复账号选择偏差，尚未重建进容器；不能据此宣称已定位并修复所有页面数据库锁。仍需含原始堆栈的新镜像实测和端到端验收。

## 2026-11-16 锁点已实证定位到日历自动提交

- 已更新镜像 sha256:bf3113b676ec96b644fa9245070d4a2d4ab58bec367216e67e8757879addff80 并在 ego 同一目标页再跑一次士兰微，任务完成但评分仍失败。新增原始堆栈准确指向 opportunity_scorer._fetch_historical_data → get_daily → _local_from_connection → ensure_official_calendar → official_calendar.py 第48行 RELEASE SAVEPOINT official_calendar_import，抛 database is locked。
- 已修复本地读取中的日历自动写入：完整的已存日历直接读；范围不完整时使用已审定 official_exchange_calendar.json 在内存生成交易日，先比对已存日期是否冲突；未知年份/冲突仍不可用。读取时不调用 ensure_official_calendar，不新增日历数据，不修改假日或缺失判断标准。
- 新增缺日历场景测试，禁止日历写入函数，确认行情读取成功后数据库日历仍为空。与本地只读/身份/观测及来源合并回归一起 21 passed in 6.19s。此日历修复尚未构建到容器，因此页面锁问题没有被宣称验收通过。
- 浏览器任务已完成并结束本轮控制，保留结果页。下一步需更新本轮修复并重跑真实页面，随后继续收盘快照与KG账本、配对评价和发布回滚完整验收。

## 2026-11-16 日历修复镜像真实任务复测

- 已构建并更新镜像 sha256:ec8b852f8332275c30d7f338ffd77ea9cf2dad508afb0347c4b97403ae35c1d8，应用与采集容器启动成功，数据挂载保留。
- ego 页面对士兰微只提交一次任务；权威任务库确认 e92ad61ef9b3 finished，创建 06:10:02，更新 06:12:09，页面也显示任务完成。评分阶段 60 秒超时、处理统计 1 个异常，没有生成正式评分或三日快照。
- 新堆栈表明本轮不再止于日历 RELEASE SAVEPOINT；get_daily 补数后第二次 _local 在 _local_from_connection 查询 ohlcv_observation_bar/batch 时仍抛 database is locked。另有 sentiment_cache_manager 与 efinance/K线缓存写入锁告警，说明并发锁问题范围更广，不能把去除日历写入当成完全解决。
- 只读单次 48 行成功与页面并发失败分别保留。后续应定位持锁事务/连接生命周期及补数超时链路，而不是重复下载相同行情、拉长超时或填默认结果。页面控制已结束并保留结果页，整体目标仍未完成。

## 2026-11-16 连接初始化失败的缓存与事务清理修复

- 调用链检查确认 get_conn 在 synchronous/foreign_keys 与 schema migrate 全部成功之前就将连接放入线程缓存，迁移失败时缺少统一关闭，后续请求可能拿到半初始化连接。本轮将所有初始化步骤纳入失败关闭边界，只在全部成功后缓存连接；异常包括退出型异常也会先关闭连接。
- 新增真实 SQLite 故障注入回归。模拟 migrate 开启 BEGIN IMMEDIATE 后抛 OperationalError，断言失败连接已关闭且未缓存；另一连接 timeout=0.1 可立即取得写锁；恢复 migrate 后重试建立新连接并成功应用 schema，正常缓存复用仍有效。
- 与只读行情、完整观测及来源合并测试一起 22 passed in 6.80s；另运行连接初始化、OHLCV仓储、日历/基础指标和官方日历回归，结果见本轮工具输出。该修复尚未构建到容器，没有把此故障注入通过当作页面并发锁已消除。
- 本轮未启动新页面任务或重复拉取数据，仍须结合新镜像真实评分堆栈验证剩余持锁路径。完整目标、真实效果与页面端到端验收均未完成。
