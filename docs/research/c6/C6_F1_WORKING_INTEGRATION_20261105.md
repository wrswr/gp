# C6 F1 工作副本接线与验收记录 — 2026-11-05

## 结论

F1 的本地工程链路已在约定的 `working` 树内接通并通过离线/合成回归：Robyn C6 会话认证、筛选请求的完整基座决策分母、账户隔离不可变归档、历史列表/详情、桌面页面控件和候选池 UI。此结论仅覆盖当前筛选服务实际给出的基座 `base_count`，不证明基座等于权威全市场，也不证明来源真实性、许可、历史 PIT 完整性或真实部署会话；快照仍标记 `caller_declared_unverified` / `point_in_time_status=not_verified`。

## 实现改动

| 文件 | F1 前工作副本 SHA-256 | F1 后 SHA-256 | 改动 |
|---|---|---|---|
| `webui/core.py` | `cf7f099235eb9a8a5cf492cf6e95af4a95e91a408b1472a3e8bdfc9d91c172ca` | `d40247a3f8de178e38cc85ce68552e9015f4c0a9a68a0fd2adebeb56c3f3d1ed` | 注册快照服务单例并接入按账户构造器/代理。 |
| `webui/robyn_app.py` | `8f4d288f03472ad74d1e4a71c891e0767e6805fe7b5847cf586a9930dadc69f3` | `e4ebd16aa751f24bb436c028a45d1f09af255e3c656d005b1ec5c74dc608226b` | C6 登录/会话/退出、候选快照保存/列表/详情 API；筛选请求可选择登录后自动保存完整分母，响应移除内部成员列表。 |
| `webui/services/stock_screener_service.py` | `84378adf02726f46b1a013b5d0b42643a9cfb627686d1982e688c5f5318e3ba3` | `eea40c7cd2f73cb8f0f32127fa75739b3f07457d0da7a66741622d1065a9ba21` | 可选全基座快照输出，区分命中、排除、未评估；展示 limit 不截断归档成员。常规筛选响应不暴露私有成员字段。 |
| `webui/templates/desktop.html` | `3069631d5411da843397134e6f354c2020ab057a27ccb8bdd0a1b6b69acdf387` | `4f721dcdea183142ce2a32c681ffccd9b1a140c39ee5e3941797a333926ae4d5` | 在选股页加入 C6 登录、退出、归档列表/状态控件并加载候选池脚本。 |
| `webui/services/c6_candidate_snapshot_service.py` | 缺失 | `7d3be93b6953ebe01d527605627ef9f4b7b489dc5257baccc1a7db9e3c61115a` | 添加内容哈希、原子追加、查询列表和账户目录下快照存储。 |
| `webui/services/c6_request_auth.py` | 缺失 | `01091d9669449bbd5befcd77471b31e3195d73c8d6ff452b2e3baa44d15dc4dd` | 添加严格 Bearer 头解析和验证会话身份的请求作用域。 |
| `webui/static/lumo_c6_candidate_pool.js` | 缺失 | `9b6a45f8bd26718a6229e994e7c2ecc537697f7d58732fec56c9fedcc4c2fcf1` | 登录状态只保存在页面内存；完整筛选归档、查看历史、退出清理及过期请求隔离。 |
| `tests/test_c6_candidate_snapshot_service.py` | 缺失 | `69315ee5e3e64b3e7e9732825f21b4a6b6f8b3f8e0c4b60f3825cb3859f3980c` | 快照哈希、不可变、完整分母、租户隔离、损坏记录 fail-closed。 |
| `tests/test_c6_request_auth.py` | 缺失 | `d2488d1a395f3193974c916fe47935b13ed54ec67d9fd77212f6775bc6a752ed` | Bearer 头歧义、失效会话和身份作用域。 |
| `tests/test_robyn_app.py` | `2d8ff56f4676ccc9fb75e80656ea626a10052d427a64b987b268896222bbcb5b` | `b3fe02bc6b5bfbc6cb2d5955e96974ed2dbeb5cb3111d47d05ac11fbbc250263` | 加入 C6 API 认证/账户隔离、筛选自动归档完整分母、页面和静态资源路由断言。 |
| `tests/test_stock_screener_service.py` | `1419aa3a5b883bbb13ce5decb993fb87d7e960582d2c46bb0f525eda2ff2b27f` | 同前 | 已有完整快照分母/技术数据缺失回归用例验证。 |
| `tests/test_c6_candidate_pool_ui.cjs` | 缺失 | `06c040fc260d9e870584e78d0ce5e4f45671748151564115f039d7dde4263925` | 候选池前端 9 个合成场景。 |
| `tests/browser_c6_candidate_snapshot_smoke.py` | 缺失 | `880208cf260dc670975157ca8a381e8d83df2309b6423821bf0e98ed980c2670` | Chromium 合成页面烟测；结果输出可由 `C6_BROWSER_OUT` 指向隔离目录。 |

上表中来源于只读参考树的 C6 服务和请求认证模块逐文件核对哈希后才加入；没有整份覆盖 `robyn_app.py`、`core.py` 或筛选服务。生产目录未写入。

## 测试证据

### Python / Robyn

命令在隔离 Python 3.11 虚拟环境下运行，`KRONOS_DISABLE_TORCH=1`，用户目录由测试 fixture 指向临时目录；四个文件：快照服务、请求认证、筛选服务、Robyn API。

```text
python -m pytest -q -p no:cacheprovider --basetemp <working>/c6v3/run-f1c/pytest-basetemp --rootdir <working> -k "not test_data_source_preferences_endpoint_saves_user_priority" <4个测试文件>
73 passed, 1 deselected, 1 warning
```

完整日志：`c6v3/run-f1c/pytest-c6-f1.log`，SHA-256 `80f5015cfec3b281d64b36df476527722a70da446dcd93586bd2c3234539acaf`。

筛选掉的唯一用例与本次 F1 无关：`test_data_source_preferences_endpoint_saves_user_priority` 的旧断言预期三个数据源，当前配置在指定优先级后还返回默认兜底 `baostock`。未改动该功能或其断言，保留为独立清理项。未筛选的探索运行中另一个新增断言的 JSON 字段路径曾写错；修正后 F1 测试通过。更早一次启动因 `--basetemp` 目录未预建出现 fixture 初始化错误；预建隔离目录后重跑，不计为产品失败。

### Node UI

命令：`node <working>/tests/test_c6_candidate_pool_ui.cjs`。结果 `C6_CANDIDATE_POOL_UI_OK scenarios=9`。日志 SHA-256 `b345685b6d3b0963bb524223e6dc126f8456da9311a62acf53c24c160263a93f`。

覆盖登录和清空密码、完整池自动归档、查询失败、账户归档显示、防 XSS 文本渲染、退出清理、未登录请求阻断、登出后返回的旧请求丢弃、服务端登出失败时清除本地令牌。

### Chromium

使用只读依赖环境 `E:\lumo-trade\.venv-webui\Scripts\python.exe` 内 Playwright 1.64.0 与系统 Chrome 156.0.8078.80；页面来源是当前工作副本模板/CSS/桌面筛选处理器/C6 脚本，所有 API 响应均为本地合成拦截。无应用服务、真实账户数据、行情或外网请求。

- 8/8 场景通过，14 个请求全部是固定 `c6.test` 合成路由，非夹具请求 0，页面错误 0。
- 场景：未登录点击阻断、登录后清空密码、点击筛选触发认证归档、120 行完整决策分母、历史归档安全文本显示、退出清理、归档失败不伪报成功、手机视口无水平溢出。
- 浏览器结果 JSON：`c6v3/run-f1c/browser-artifacts/candidate-result.json`，SHA-256 `6c155cfee770e62d232ed1379d0e70cd5221d56315f3f5b4babb3e73b40564ee`。
- 浏览器日志：`c6v3/run-f1c/browser-c6-f1-final.log`，SHA-256 `550b366bb7ce44a2ad8c520ba3273bd954a62e7627233914030245f99e028f62`。
- 桌面截图：`c6v3/run-f1c/browser-artifacts/candidate-desktop.png`，SHA-256 `fc8e709d3aa7295b56238085332a7e256bd9ab8293e8804ce6004b17a2848770`。
- 手机截图：`c6v3/run-f1c/browser-artifacts/candidate-mobile.png`，SHA-256 `7589d0c1249d706a7a47c9bd1548d243c9426ec7612e011310737edcaf9c9c9d`。

桌面/手机截图已人工检查；没有水平溢出。Node UI 日志及前端测试文件哈希如上。

## 树状态和 F1 边界

当前 686 个冻结参考路径对 `working` 树的哈希比较：393 same、139 different、154 missing。文件路径包含 `c6` 的 127 项诊断子集：16 same、8 different、103 missing。该路径过滤只是诊断统计，不能代表所有 C6 相关文件；哈希不同也不自动等于缺陷。详情见 [C6_WORKING_TREE_RECONCILIATION_20261105.json](C6_WORKING_TREE_RECONCILIATION_20261105.json)，SHA-256 `41d4fda5a8563dc62b2f9ea83d96c89ec3363d1922311d8384940b78f6612804`。

F1 本地工程路由与 synthetic UI 验收通过；但真实部署会话、权威全市场/PIT 股票池、数据来源真实性与时间语义仍不满足总验收证据门。用户指示将官方许可按“默认已获授权”作为业务前提记录；它不补齐股票全集、退市/停牌/公司行动、发布时间/知识时间或部署环境证据。F1 不得据此标记为真实来源/PIT 已验收。

## 下一步

F1 代码与隔离合成验收已有证据，保留 `caller_declared_unverified` / `not_verified`。按 C6 依赖顺序转入 F2：只在隔离树逐项移植日预测请求/解析/版本合同与 fail-closed API/UI；用 mock/临时存储复测，缺少可信 resolver 时仍应返回 503 且不归档。随后再处理 F3 数据/PIT合同、F4 前瞻确认和 F5 历史评估页。F4 的成熟标签为 N=0 时必须保持 `not_confirmed`；不以公开历史回放或当前样本冒充同期预测效果。

## 2026-11-05 evidence receipt supplement

Exact rerun receipt is [C6_F1_EVIDENCE_MANIFEST_20261105.json](C6_F1_EVIDENCE_MANIFEST_20261105.json). It binds the current F1 code/test hashes, environment, run commands, logs, browser result and screenshots. The final isolated Python rerun was 73 passed, 1 deselected, 1 warning; Node was 9/9; Chromium was 8/8 with 14/14 synthetic intercepted requests and no page errors. The previously excluded, unrelated data-source-priority assertion was run alone and **fails** because the response includes the configured `baostock` fallback in addition to the three requested sources. Its failure is retained as an open non-F1 regression; it was not hidden, changed, or used to discount the C6 F1 result. The F1 result remains limited to synthetic engineering behavior and does not close real-session, source-provenance, or PIT gates.
