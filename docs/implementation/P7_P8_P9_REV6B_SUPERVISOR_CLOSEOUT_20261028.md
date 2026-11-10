# P7/P8/P9 Rev6B 主管验收与交接记录

日期：2026-10-28（北京时间）。范围：当前冻结源码的离线合成工程验收，重点验证 P8 Rev6/Rev6A/Rev6B 页面路由合同。

## 结论

本轮已真实执行一次，P8 新版 30/30 通过；全体固定184请求槽为170通过、14阻塞、0失败、0未运行。总体状态保持 PARTIAL_BLOCKED，不能将 P7/P8/P9 全包宣称全部完成。当前已冻结路由的合成工程验收通过，不等于真实浏览器E2E、真实Qlib、预测效果或模型晋级。

| 包 | 请求 | 通过 | 阻塞 | 失败 | 未运行 |
|---|---:|---:|---:|---:|---:|
| P7-A | 90 | 90 | 0 | 0 | 0 |
| P7-B | 30 | 24 | 6 | 0 | 0 |
| P8 | 30 | 30 | 0 | 0 | 0 |
| P9 | 34 | 26 | 8 | 0 | 0 |
| 合计 | 184 | 170 | 14 | 0 | 0 |

pytest为176通过、14跳过；含额外合同检查，其数量不等同184请求槽。pytest退出码0，runner整体退出码1来自PARTIAL_BLOCKED返回策略，不能误记为测试失败或执行工具拒绝。实际测试阶段耗时3.362秒。效果保持not_confirmed。

## 实际运行与独立核查

- Run：P7P8P9-20261028-162942-16452。证据目录：lab_tmp/p7_p8_p9_20261028/runs/P7P8P9-20261028-162942-16452/。
- 由组长唯一runner，使用既有full-suite-venv解释器、既有run_p7_p8_p9_acceptance.py，固定manifest/plan及supervisor_approval_retry8.json参数，单进程串行执行一次。精确命令和环境按已冻结runner plan；没有自行重跑或换入口。
- 主管独立核对67条manifest引用实际字节，零不匹配；184个slot ID唯一、逐槽终态守恒；当前manifest/plan与本轮记录精确绑定。输入路径组件无reparse逃逸。
- Guard self-check PASS；网络/子进程/受保护写事件各1，均为自检直接模拟的预期拒绝，产品测试没有额外副作用。未联网、未请求真实供应商或模型、未启动服务采集、未部署迁移、未写生产。
- 主管独立重算stdout、stderr、slot_outcomes摘要，均与run_manifest相符，stderr为空。

冻结manifest SHA-256：CF7F17E4E6F1597831A8734FC07305B46DC47829FECAD6BAF90DF64951D3269E。
计划 SHA-256：6DDC3189A1C2B267BDFB375713BB49E6D36E5CAF13D582B8DB98E36C8B6EEB50。
测试 SHA-256：52D037DA61CDBBC0A83B414D359B30C8DA7237EF13C2A17A7D9C6268C79E936A。
retry8批准 SHA-256：80C6F09A58EBD700EDE15F37E4D4DABC98618C4ED3071DFC522F31CE3BF8FF19。
run_manifest SHA-256：889AC4ADAB1E16929461171A661968F1181797D495933A378770AAC7D39C121F。
slot_outcomes SHA-256：151678787CCAD6BFB9750B429B69CBBBFABD7267267490D10247C62DEAC3C990。

## 本轮关闭内容

P8实际handler经AST提取后注入合成依赖，验证同快照身份门控、缺ID/错ID失败关闭、预测字段隔离、只取匹配顶层journal评价、缺评价保持unknown、未知成熟度按期限计数，以及实际行情mock调用参数不启强制刷新。模板与chart检查属于源码合同，不覆盖模块完整导入、路由装饰器、服务或浏览器运行。

两份独立静态复核已关闭本次route改动。route/template以approved_changed_source冻结；旧轮失败与审批保留，任何旧审批以及retry8均不得再次使用。

## 必须随交接保留的缺口

1. P7B-25..30六槽及P9-BASE-23..26四槽，共10项依赖真实Qlib执行器；当前blocked_unimplemented。P1-P6已验收工程保护不重开，不能用合成解释替代真实Qlib。
2. P9-BASE-27..30四槽缺真实Skill CLI回执与已冻结、受支持的安全调用合同。受控CLI文档仅提案；现有guard禁止子进程，不能更换shell/工具/入口绕过或放宽guard。
3. P4b U05-3及当前P8真实浏览器E2E未覆盖。预测效果、区间覆盖和晋级证据尚未确认。
4. intraday_review_service.py:106-109独立API仍有嵌套prediction evaluation fallback的本地合同加固项。W3只读核查发现生产只有当前route调用，Rev6A allowlist已阻断这条实际路径；直接/未来调用者仍不自动获得相同保障。这是本地代码边界，不能归为外部依赖，亦不能宣称service全局验收通过。后续如实施，应单独冻结最小单文件修订单，并在既有P8槽补同ID嵌套诱饵拒绝断言后由组长验收。

本轮已执行可运行槽没有测试失败，不因上述依赖缺口无条件重复运行，不降门槛或削减分母。

## 下一方案衔接

已只读定位副主管《LUMO_BATCH_PORTFOLIO_STRATEGY_FEASIBILITY_20261028.md》，当前文件SHA-256为51A94F859D909E13F0E37D8ED6D458E6E4DEC8DBA6608C6B35CC9EF940647ACE，文档标记v1设计交付。它拆分C1-C6；首包C1是候选、账户、价格合同，随后C2分组与约束配比，可独立于真实Qlib研究推进。实施前须冻结实际文件所有权和具体输入输出/验收卡；不得把当前14阻塞、效果not_confirmed或浏览器未覆盖从交接中抹去。本记录仅交接，不启动新业务实现。