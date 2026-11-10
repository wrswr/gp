# C6 F5 当前树归档评估路径复核 — 2026-11-05

## 结论与边界

工作副本的只读归档评估服务、请求身份/账户作用域、C6 路由与页面 JS 合同定向回归通过；但 **F5 整体验收仍部分完成**。本轮使用只读参考环境中的 Playwright 1.64 与系统 Chrome 156，完成了 9 个真实 Chromium 页面 smoke 场景；所有 API 均由合成 fixture 拦截。正式证据 resolver 未配置，真实非生产用户会话/真实历史归档也未提供，因此实际账户 E2E 仍未做。不能把 synthetic Chromium smoke 写成真实账户、resolver 或部署验收。

## 当前树路径与测试

涉及路径：

- `GET /api/daily-forecast/evaluation`：在服务端认证后，使用当前用户作用域读取归档；接口只读、不写数据库，返回账户统计、各模型/状态的完整计数和未确认状态。
- `webui/services/daily_forecast_evaluation_service.py` 与 `data_store/daily_forecast_repo.py`：验证存档内容哈希，保留请求/评分/成熟状态分母；篡改或读取失败显式报错，不自动修正归档。
- `webui/templates/c6_research.html` 与 `webui/static/lumo_c6_daily_forecast.js`：只显示 `not_confirmed` / `not_accepted` 与完整分母文案；页面失败时明确不修改归档。
- `webui/services/c6_daily_evidence_resolver.py`：未配置可信 Linux root-owned 签名 evidence bundle 时正式预测保持 fail-closed；当前 Windows 环境没有可用 bundle。

当前树定向测试：

1. F2 服务/API/adapter 相关集合（含 archive evaluation、repo、resolver、auth 合同）：125 passed、0 failed、0 skipped、2 subtests，pytest 12.38 秒，进程约 15 秒，退出 0。日志 SHA-256 `889e467c22c2735a64af5c1639894a5e3a62c7bb443fea79276c0d257c4e3e3c`，计时 SHA-256 `e152f0d2756a5471c4dc6f8c0ae8efcffe4fdd9bf8ae6b53f4947e574f6cbfeb`。
2. Robyn C6/API 路由集合：45 collected，10 passed、35 deselected、0 failed；pytest 4.81 秒，退出 0。日志 SHA-256 `99043195a7fcb190f07059322a92fef287bc9c7b9aa75d0cbe77691225aa8dec`，计时 SHA-256 `dbc4261d740325e6e64a1754fad92e3cd93588dd2d3ed2eb8d3f5e80fa0ea855`。35 个 deselected 为 `-k 'c6 or route_manifest'` 选择器明确排除的非 C6 路由，不从分母隐去 C6 用例。
3. Node 页合同：10 scenarios passed，退出 0。日志 SHA-256 `e55714ab5584206be697353ecbff25709c7f483fb35e128f2a13dfd1246c100d`，计时 SHA-256 `ff3e28eeac2d13e460c582af8a74f087caf7e1d8c3d8864fc619fbf36ae23892`。该测试使用测试 stub，不是浏览器。

上述运行使用 mock/临时目录；没有启动项目服务、真实 resolver、供应商或模型调用，也没有写生产 DB。

### 补充 Chromium 页面 smoke 与全量回归

- 实际 Chromium 156 / Playwright 1.64 对工作副本模板与当前 JS 执行 9 个场景：摘要 `not_confirmed` 与 XSS 文本、行情快照时区与预测隔离、B1 预览不带 quote、模拟登录后口令清空且 token 不落盘、正式运行 503 不声称归档、评估显示请求/评分分母、评估失败不声称归档变化、移动布局无横向溢出、退出登录禁用账户操作。
- 所有 API 都由 synthetic fixture 拦截：12 请求、0 非 fixture 请求、0 page errors；实际模型/供应商调用 false，归档写入 false，`effect_status=not_confirmed`。结果 `lab_tmp/c6v3/run-browser-final-20261105-03/c6-research-browser-result.json` SHA-256 `DBF4436303095AC61ED0E0EEA869B4376249D949420B270C29DDC9F2BFD5595D`；日志 SHA-256 `C22E0808A535110DDC33F72C0E8C252F5AEF63DC34B9A3935A97F64800EA6FFA`。
- 最终当前树全量回归 `run-current-tree-final-20261105-11`：36 个 Python 文件 296 passed、0 failed、0 skipped、10 subtests、1 warning，pytest 36.89 秒；Node 3 文件 23/23 场景。39 测试源、51 应用源码与浏览器脚本前后哈希一致。Python/Node guard 均加载，外连尝试 0。
- 失败复跑保留：`-08` 是启动参数漏加 tests import path；`-09` 的 9 个失败均由临时路径过长造成 `WinError 206`。缩短到 `_t/c6x11` 后 `-11` 全集通过；未改产品逻辑或放宽断言。

## 外部验收门

1. 本地受控 Linux 环境需提供 root-owned、只读且签名可验证的 daily-evidence bundle 与固定 signer pin，使正式 resolver 可以用可信时间线输入；缺少时正式预测应继续 503 且不得归档。
2. 需要一个隔离非生产测试账户/会话，证明身份从认证入口映射到正确账户根并完成列表/详情读取与隔离检查。
3. 本地 synthetic Chromium 流已通过；下一步仍需隔离非生产测试账户、可信 resolver bundle 和真实归档样本，在真实 API/浏览器中重复登录、读取、失败态与完整分母断言。不得把合成 smoke 计入真实账户 E2E。
4. 真实来源/PIT 与效果标签仍分别受 F3/F4 阻塞；F5 页面不能把它们显示为已确认。

## 源码及测试哈希

机器可读当前树哈希和收据：`C6_F5_EVIDENCE_MANIFEST_20261105.json`。本轮关键当前 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `webui/services/daily_forecast_application_service.py` | `9a26872b2fc35967f536889eb576751ae5b0149a0013e847bfa3aab6e29da935` |
| `webui/services/daily_forecast_preview_service.py` | `7963b29960c9a45d356607e989c01d8a83beca5c3a71108f313cca45400abfe6` |
| `webui/services/daily_forecast_evaluation_service.py` | `e70722b9ba1abdc6d9d7d0f24dd19632809088f0d70d6ac02b8a393b7fec1cd8` |
| `webui/services/c6_daily_evidence_resolver.py` | `86f4639849dce01ebf27ac1b0295531b4ac768ace84e3547d3d2f61b8e8e0f98` |
| `webui/services/c6_request_auth.py` | `01091d9669449bbd5befcd77471b31e3195d73c8d6ff452b2e3baa44d15dc4dd` |
| `data_store/daily_forecast_repo.py` | `ff65452c1c6551a77a10db189028667b7721702a40756c2784ecb164d2c3a9c1` |
| `webui/robyn_app.py` | `96a82755c238496a7d871474da4d4038652ec4fabe09ce224828756936f509e1` |
| `webui/templates/c6_research.html` | `9dc0afbfd1d3c448799ea9792db84a1783f65dc84bfa401ab051f06ec274d682` |
| `webui/static/lumo_c6_daily_forecast.js` | `85f7e3ae5632947a1e8f4fda76ea822300317a8b63bf3095877795747cbb4935` |

