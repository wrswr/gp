
## 2026-11-09 T5复核、T6/T7收尾与整合回归准备

T5 v3的冻结命令文档写有 PYTHONDONTWRITEBYTECODE=1，但执行轮没有可核验的同一shell变量设置记录；保留历史证据不覆盖，改用T5 v4按明确PowerShell环境变量命令复核。v4结果7 passed/0 failed/0 skipped，29/29源码/测试哈希不变；manifest 8144B9BE4B905A52BB52F11EFD9AC01E896CE5495E8D212A03657179F9F635B4；run.log 645176073F7655B314318D0290BE5897C143F9159CCFF1EA8CE333A6BFFA7337；TASK_FREEZE 755CD94CAD9815607D300EAD93EFB30AEE12428F4456CFD2595A27E15EB4A278；报告SHA-256 FC59FE24DBA148C33939A48CA2DD5238484567BB804EB0F62E7AECB16C3B8C60。权威报告：lab_tmp/kg_t5_acceptance_20261109_04/REPORT.md。

T6新增 tests/test_knowledge_graph_t6_trial_protocol.py，对点时A股池的可重复SHA排名、PIT过滤、1000只短缺不补样本、预注册时序/诊断范围、候选代码hash绑定、trial冻结与缺成熟标签的fail-closed门禁做合成验收。T6 v1 11/12（一个测试要求错误的特定阻塞码；0成熟标签产生null覆盖并被统计绑定拒绝，门仍not_confirmed）；更正断言后v2 12 passed/0 failed/0 skipped，29/29哈希一致。manifest 0575987F25C5601DBEF669735FA6CFD8B93B9797461A428A1B70716F89AB35E9；日志 C483B86A3F698E65F1B8776E4B3D68F69F35C012C725CF6D6967644ADF000CBF；TASK_FREEZE 26ED78933E255EA5E979E14F737A6D764ADB8DB820F89470ACFC700D52AD5D6B；test tests/test_knowledge_graph_t6_trial_protocol.py SHA-256 4DA21761614EC4B2D76E5AF8167F3602AFED017F9FACE42D477A65A376F4F19D；报告SHA-256 BB1189BD05CB2F9D7F71E28202F47A29F6E0575E850D60968D267A68CFA7BD5F。权威报告：lab_tmp/kg_t6_acceptance_20261109_02/REPORT.md。

T7新增 tests/test_knowledge_graph_t7_research_ui.py，对授权拒绝/异常、隔离Flask挂载和lab存储、unknown预测的API→快照→列表→HTML详情流程、转义及受限来源脱敏做合成验收。v1 3/5，两项属于错误测试假设（空只读状态需建SQLite文件；详情页必须出现只在索引页的文案）；修正后v2 5 passed/0 failed/0 skipped，29/29哈希一致。manifest 3F6629C413BCEFEFCF59CB1EC02E3409C1C760B4E822D2CB740D1C6FE4710DD3；日志 11A4EC80FE95C72E38654E16F574A9D1E95EFA9EE2030EC498F2164BCC8DB1DF；TASK_FREEZE 023FE8CFE529A3C3EB271DEE1C1F8F08F2F95BEFA7E6FF8C9C0716D2AEDC79B4；test tests/test_knowledge_graph_t7_research_ui.py SHA-256 7A85BB97E1F31832C4E27123C63124373178AFDB1E6F071B1B4D40BC2FF1DA95；报告SHA-256 6ACF53A3A3ADCAF96E9ACA83FE0291A2DB56283BFA398444B0FC8A1B3B684914。权威报告：lab_tmp/kg_t7_acceptance_20261109_02/REPORT.md。

T6/T7验收均只使用合成输入和working/lab_tmp唯一命名空间。统计审查签名、真实成熟标签/覆盖、产品正式UI接入仍未满足；本地工程通过不代替这些条件。下一步为T1–T7全部22个tests/test_knowledge_graph_*.py模块及28个知识网源码文件冻结后的单进程串行整合回归；在结果与哈希核验前不关闭整包工程门。
## 2026-11-09 T1–T7整合回归收尾
28个 research/knowledge_graph/*.py 与22个 tests/test_knowledge_graph_*.py 冻结为50个文件；在隔离副本以单进程串行运行，结果410 passed/0 failed/0 skipped，pytest 23.07秒、墙钟26.59秒。运行前后50/50 SHA-256一致。manifest SHA-256 A300850E62CBD2EBA03940127123789AF49855158BD66B9B0C62302739C79FC3，run.log SHA-256 8D3E3130E1B9E17429BE5F99EAEECD43CC6E0A85B0E73FCCB4696FAE8BF209C1，TASK_FREEZE SHA-256 10171400AC57AD77AC2A407865EE54AF7CD56E977C5F59CA99C684F22B86F17F，最终报告SHA-256 409B10B25AC1C9594EEBB1ACF0697FDB50E7352F431E4277EB0424595419BD69。1条AnyIO/pytest弃用告警。
边界：仅隔离合成/Mock工程验收；没有行情采集、网络、真实供应商或模型调用。成熟真实标签N=0，预测效果not_confirmed；T0环境/数据/权利证据待外部核验；研究UI未接入正式评分/推荐/交易页面。
## 2026-11-09 T6统计候选实现与全量隔离回归（本地工程通过；统计审查待定）

T6本地缺口已补：新增分块Hoeffding比率上界候选实现，绑定冻结试验规格、统计方法规范/实现SHA、逐锚点指标、报告、来源名单与分母；当逐锚点指标和全局汇总不一致、统计门缺少总/上涨/下跌任一上界或上界不严格低于预注册阈值时fail-closed。候选方法仍依赖区块间独立假设，代码不推断独立性，也不把候选结果标成批准。

定向T6回归：25 passed/0 failed/0 skipped，2.42秒。全量知识网回归：冻结29个源码文件和23个知识网测试文件（共52个），单进程串行423 passed/0 failed/0 skipped，26.27秒；运行前后52/52 SHA-256一致。仅有1条AnyIO pytest插件弃用告警。证据目录 `lab_tmp/kg_t6_finalize_20261109_01/`，报告SHA-256 `5cd60b282da74e2300857491cef6f06124e684aa2c286897ed4317dc7472c8a9`；run.log SHA-256 `dd4a39fb0b5324c47ef28d4a06d707ee674e04585f62098513158b4255fcb2f3`；冻结前后SHA清单相同，SHA-256 `01a3021e3d6aa8ed3b82430dc2031c67e306c4be54a3a933ac0e6c788cfc61ed`。文件级代码/测试哈希见该目录 `REPORT.md`。

此结论只代表隔离副本合成/mock工程回归通过。统计独立审查与签署、官方数据授权证据、完整真实历史行情及成熟标签、真实预测效果、正式产品UI接入仍未关闭；效果保持`not_confirmed`。本轮未采集数据或触碰生产环境。

## 2026-11-09 T0–T7完成审计（隔离副本）

按需求方案v1.1的FR-01至FR-08、R0–R4，以及技术方案T0–T7验收条件复核当前实施台账与冻结测试证据。结论按本地工程、外部数据、统计效果三类区分：

| 阶段 | 本地实现/测试证据 | 当前未关闭门 |
|---|---|---|
| T0 | 隔离副本、依赖/源码资产和单股样例已盘点并形成r02记录 | 实际运行实例的账户/数据库路径与完整数据覆盖未实证；样例只有601628的84根日线、1条公告，11项关键PIT字段unknown |
| T1 | 数据契约、时间/权限/存储边界实现；模块冻结用例18/18通过，见T1报告 | 真实来源覆盖和PIT历史真实性需数据档案证明 |
| T2 | 单股事件/关系/证据链隔离验收207 passed | 真实原文的标注质量和全量覆盖需真实档案及人工标注 |
| T3 | 双路检索隔离验收33 passed | 真实索引覆盖需足量、可证明时点的行情和文档 |
| T4 | 因子、快照、运行账本及失败路径隔离验收118 passed | 真实来源和历史权重/模型点时状态无法由合成测试证明 |
| T5 | 标签及配对评价合成验收7 passed；支持完整分母与未成熟/缺失状态 | 成熟真实标签N=0，真实B0/B1/B2反向率未知 |
| T6 | 候选统计实现定向25 passed；完整隔离知识网回归423 passed、0失败、0跳过，52/52源码/测试hash不变 | 统计候选仍pending独立方法审查/签署；没有多股真实前瞻样本，效果not_confirmed |
| T7 | 隔离研究API/UI验收5 passed；正式评分/推荐/交易链路未改 | 产品是否接入正式页面、灰度及上线属于独立产品/效果门，不由合成UI测试决定 |

综合：本地隔离实现和知识网测试套件通过；不等于所有T0–T7业务验收门关闭。当前没有证据支持真实预测准确率或反向率结论。主要外部待备档案为：上市以来可得日线及复权/公司行动和来源收录时点、交易日历/停牌/证券身份变更、历史公告/政策及发布时间/首次见到/修订链、点时行业归属与行业/基准行情、成熟的`next_3_valid_stock_bars_v1`标签；另需实际运行实例目录/账户证据和统计方法独立审查签署。来源权限状态必须按实际来源记录，未能证明的单项保留unknown。

权威全量测试报告：`lab_tmp/kg_t6_finalize_20261109_01/REPORT.md`（SHA-256 `5cd60b282da74e2300857491cef6f06124e684aa2c286897ed4317dc7472c8a9`）。本审计不表示已采集数据、已获统计批准、效果已验证或已接入正式产品。

## 2026-11-09 C6现存档案覆盖补充（只读核验；修正较早样例基线）

较早T0单股样例（601628：84根日线、1条公告）不是当前隔离档案的总量。复核皇帝窗口已完成的C6隔离数据包及其manifest/provenance后，确认：

- R18合并日线档案为14,702,079行，声明范围2010-01-04至2026-11-06；parquet文件474,210,091字节。来源索引证明包级生成时间、输入路径/hash和输出hash，但`row_level_source_time`不存在，调整口径也未完成PIT认证。
- BaoStock全市场证券池日快照批次run-r02/run-r03合计72个不同交易日（2025-06-23至2025-09-30），55+17日，497,117条证券-日期记录；72个数据文件与72个JSON回执逐一核SHA-256，0个缺文件、0个hash不匹配。run-r03的17个缺失日期请求17/17成功、118,262行。批次只补这些快照日期，不代表全历史交易日完整；供应商记录说明历史挂牌/退市/更名/ST/行业修订链和来源权利仍未证实。
- 其他隔离样本：100只证券ST/停牌样本66,533行；100只证券复权因子样本268行；单股`sz.301660` CNINFO探针12条公告/8份PDF（2026-10-01至11-09），单股行情缺口探针17根（2026-10-13至11-04）；2025/2026分红查询各返回0行，不能据此断言不存在其他公司行动。
- C6 provenance索引列出12/12个包“存在”；这表示包/审计文件在磁盘上，不表示所需数据全集完整。

因此当前已不应报告“本地只有84根日线”。可确认已有大体量历史日线和若干全市场日期快照；但逐股上市以来缺失区间尚未逐代码计算，R18逐行原始抓取时钟、历史首次可知/更正链、完整公告/公司行动、历史Lumo预测快照仍缺。来源权利状态在这些包中为未独立确认。成熟真实`next_3_valid_stock_bars_v1`预测标签仍N=0，预测效果无法计算。没有新采集、没有代码或生产数据写入。

核验依据：`lab_tmp/c6_data_completion_20261109/consolidated_audit-v13/C6_DATA_COVERAGE_SUMMARY_r17.md`、`C6_DATA_COVERAGE_ADDENDUM_r18.md`、`provenance_index_v1/PROVENANCE_INDEX_REPORT.md`、`market_provenance_v1/MARKET_PROVENANCE_REPORT.md`、BaoStock `run-r02/progress.json` 与 `run-r03/run_summary.json`。provenance JSONL SHA-256 `0d12f833fbdbcdb953b08b603574713a70990a67711fb5c1381fe815f14679fb`；R18 provenance report SHA-256 `596fe68904c41536525e23599db1b2b194e5bc097d5036c0148888427f2b520f`。

## 2026-11-09 最终状态更正：T0–T7隔离整合验收

本节取代此前“整合回归待跑”及“423/410项为当前最终结果”的状态描述；旧记录保留为历史证据，不覆盖。最终冻结目录：`lab_tmp/kg_t0_t7_final_acceptance_20261109_03/`。29个研究源码文件、27个知识网测试文件，共56个冻结文件；单进程串行回归 **430 passed / 0 failed / 0 skipped**，pytest 27.20秒、墙钟30.26秒，1条第三方AnyIO弃用告警。运行前后56/56文件SHA-256一致，manifest SHA-256 `001cdcffb24989ea806ae81e17ff94b0a3e4e221eb394204fb2dfb7a180bacae`，日志SHA-256 `dfdb5a0983c949b6e272d91d6f328eba8b5649df19432ebe5b73a57f4238ffb1`，最终报告SHA-256 `50b7c4f55e16f9eb8532e92fe51f6197043fdf3b4d99c0b195c6f7c7b90083f1`。

新增的T7合成端到端用例发现并修复快照脱敏读回校验错误；定向路径2 passed。修复和完整运行只发生在隔离副本及`lab_tmp`，未访问真实供应商/模型、未采集行情、未启动正式服务、未改生产。

**状态边界：**本地隔离工程回归通过；这不代表真实历史数据PIT完整、真实授权已被机器核验、预测有效或统计门通过。真实成熟`next_3_valid_stock_bars_v1`标签仍N=0、效果`not_confirmed`；T6统计候选待独立方法审查/签署；逐行行情来源时间/复权与公司行动点时链、历史公告首次可得/修订链、上市以来逐股覆盖仍有缺口；正式产品页面尚未接入。

**合并状态：**当前`working`副本没有Git元数据；检查到的customer_api目录没有单独开发版worktree/分支；`E:/lumo-trade`仍按边界只读。因此没有执行合并。继续合并需要用户提供明确的开发版仓库目录和目标分支（或指定可写的开发副本）；不能把生产目录当开发目标。