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
