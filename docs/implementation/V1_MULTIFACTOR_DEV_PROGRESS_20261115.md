# v1.0 多因素研判与三日预测：dev 落地台账

更新时间：2026-11-15（Asia/Shanghai）  
目标基线：[`Lumo_多因素研判与三日预测渐进合流技术方案_v1.0_20261114.md`](../research/Lumo_%E5%A4%9A%E5%9B%A0%E7%B4%A0%E7%A0%94%E5%88%A4%E4%B8%8E%E4%B8%89%E6%97%A5%E9%A2%84%E6%B5%8B%E6%B8%90%E8%BF%9B%E5%90%88%E6%B5%81%E6%8A%80%E6%9C%AF%E6%96%B9%E6%A1%88_v1.0_20261114.md)  
分支：`dev`

> 本台账区分“源码存在”“调用链已接通”“工程已验收”和“预测效果已确认”。页面展示不代表因子已启用，代码提交不代表效果验证通过。

## 本轮提交与界面参考

- 基线文档提交：`a9723c4 docs: freeze multifactor review and forecast v1.0 baseline`。
- 页面第一切片提交：`23e0d09 feat(ui): show review evidence and forecast candidates`。
- 页面第一切片后模板 SHA-256：`3E4AE151DB6F7EA64D329732989EC3FBEC28D767799E5F05B2D7B1C332D9B3A0`。
- 当前 UI：`http://127.0.0.1:7070/desktop/quick_review`；现有本地页面截图：[current-quick-review.png](C:/Users/Admin123/ego/lumo-v1-baseline-20261115/current-quick-review.png)。
- Kimi 对照稿：[lumo-quick-review-v1.png](C:/Users/Admin123/ego/lumo-v1-baseline-20261115/lumo-quick-review-v1.png)。Kimi 稿用于布局参考，不复用图中的示例股票值、评分、因子影响、新闻、样本量或状态作为真实应用数据。
- 容器只读核对：`lumo-trade` 使用 `lumo-trade:local`，启动时间为 `2026-11-14T08:20:04Z`，只 bind mount `E:\lumo-trade\runtime -> /data/user`，源码不 bind mount。因此源码提交不会自动进入当前运行容器；需独立构建/重建才会更新页面。本轮尚未重建。

## 已核对的实际调用链

1. `webui/services/review_orchestration_service.py::run_review` 对当前、已准入且非临时的日线输入调用 `research.knowledge_graph.forecast.build_daily_research_candidates()`，返回值落在每只股票的 `candidate_diagnostics`。历史输入、未准入或未确认收盘数据返回明确 unavailable 状态。
2. `webui/services/daily_forecast_preview_service.py::build_preview` 是浏览器提供 K 线的临时 B0/B1 预览；不保存输入、不调用供应商。它只生成 B1 对应的 C1 参数敏感性行，没有载入冻结因子模型快照。
3. `webui/templates/stock_analysis_home.html` 的“研判链”详情此前未显示 `stock.candidate_diagnostics`；三日预览此前也未展示接口返回的 C1 候选。
4. `research/knowledge_graph/forecast.py::build_daily_research_candidates` 能产生 P0 因子观察、B0/B1、C1 和可选候选模型分；候选模型必须通过版本、训练截止、输入可用性、预处理哈希与代码哈希检查。候选 raw score 未校准，不输出方向或概率。
5. `research/knowledge_graph/service.py::get_daily_factor_release`、`change_daily_factor_release` 及 `promotion_cli.py` 实现了晋级证据校验、审批和发布/回滚账本。但静态搜索截至本次提交仅 CLI 调用 release 读取；正式研判和正式三日预测入口没有消费 release head。
6. `factor_model.py` 的模型状态明确记录 `direction_threshold: None`、`probability_status: uncalibrated`。晋级后如何将该训练产物映射到现有正式分数/方向接口仍不能凭 raw score 臆造，须补齐已冻结的输出映射/校准合同，再实现唯一适配器。

## 已完成实现

| 项目 | 状态 | 证据/边界 |
|---|---|---|
| 正式研判详情中的数据/分值快照 | 已提交 | 仅显示本次保存值，缺失显示“未取得”，不重算分数。 |
| 正式研判详情中的候选诊断区 | 本轮代码已写，待提交和页面确认 | 展示候选状态、P0观测/可用性/原因、模型状态/raw score/逐因子贡献、C1候选；候选不进入正式分或推荐。无值不填 0。 |
| 三日预览 C1 候选区 | 已提交代码 | 展示接口返回的 T+3 预设收缩情景，并声明它不是新因子/概率，也不挑选赢家。 |
| 当前运行容器的页面更新 | 未完成 | 容器未 bind mount 源码；尚未重建。 |

## 阻断与下一顺序

1. **先验证页面切片**：在 `dev` 重新构建现有 `lumo-trade` 服务，不清除运行数据卷；确认三日卡片、研判链候选区以及 unavailable 状态在当前代码页面可见。该服务若已退出，应先记录状态，不静默改动其他容器。
2. **正式发布头的唯一消费适配器**：为 approved release 实现严格 fail-closed 的解析/版本/hash校验，然后接到正式研判/三日预测共同的唯一因子输入边界；release=baseline 时必须与旧输出逐值相同。多处 `calculate_comprehensive_score()` 调用不能各自复制发布逻辑。
3. **补齐候选槽位和快照**：把实际请求 cohort × 股票 × anchor 固定为候选单元；produced/abstained/no_output/blocked_data/protocol_broken/run_failed 均有一条终态，attempt/retry 另记。当前 UI 代码能显示传入数据，但尚无证据证明批量运行时该槽位完整持久化。
4. **已批准输出的语义缺口**：当前模型只有未校准 raw score，方向阈值缺失；在校准/输出合同和人工审批证据齐备前保持候选，不允许进入正式方向/概率。不能通过默认打开开关绕过。
5. **配对评估与回滚**：运行前冻结 M0/M1、cohort、目标、成熟期、缺失/弃权策略、门槛和代码哈希；效果门槛、人工审批和新 release revision 成功后，才允许运行时使用。验证/数据库/结构损坏要阻断 release，不能回退到旧值并冒称当前版本已生效。
6. **全量工程验收**：以上实现冻结后再跑所需测试、前端交互、容器回归；未获得独立成熟真实标签时，效果仍为 `not_confirmed`。

## 本轮验证边界

- 已检查 `dev` 当前源码、页面接口调用、三日 preview 返回结构、模型权重合同、release CLI/runtime 引用以及 Docker 镜像挂载。
- 已在现有 Ego 页面看到历史批量结果；本轮未点击“研判个股”或“生成预览”。该页面来自尚未重建的旧镜像，不能作为本次新 UI 通过证据。
- 尚未执行 pytest、编译、回测、真实供应商请求或预测效果检查。
- 当前容器源码镜像早于本次提交；不能宣称浏览器已运行本次代码。
