# C6 F5 只读研究摘要接入 — 2026-11-02

**状态：开发实现已接入；定向 API/template 测试通过，浏览器视觉/交互验收仍待执行。**

## 实施范围

按 F5 语义草案的独立只读摘要路径实施，不把不同 forecast contract 接到 P3，不触发行情读取、Qlib、模型训练、数据库写入、标签更新或账户/订单逻辑。

- `GET /research/c6` 提供独立页面，分析首页导航提供入口。
- `GET /api/c6/research-summary` 返回固定的聚合研究摘要。服务在读文件后核对预期 SHA-256、schema、effect status 与三个期限的请求/评分分母；任何不符时返回 503，不呈现未经核验的数值。
- `data_store/c6_f4_research_summary.json` 只含聚合指标、数据来源引用、限制和原始证据哈希。未复制约 2.96 GB Qlib 原始数据或逐股结果到开发/运行目录。
- 页面以 `textContent` 写动态文本与表格，失败时显示校验失败状态，不以 HTML 注入数据，不把空值转成零。

页面显著说明这些数据是历史回放，不是同期 Lumo 日预测；预测效果保持 `not_confirmed`。不展示推荐、概率、买卖/交易信号、模拟账户或组合功能。盘后价不在此页展示或进入模型输入。

## 文件哈希

| 文件 | SHA-256 |
|---|---|
| `data_store/c6_f4_research_summary.json` | `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00` |
| `analysis/c6_research_summary.py` | `698ed9b215e82d11904cc8c8e31243efb8eed3e90dd564808706660d9f33b209` |
| `webui/robyn_app.py` | `b6d81babbb4295549ac8a6d16b8a07cd0124b85d13ce93e148540ec30d932fc6` |
| `webui/templates/c6_research.html` | `472bfaeafac9088a24506b3e8921f8b07555154dea5a66008851e43ac00358f1` |
| `webui/templates/stock_analysis_home.html` | `52c2da995fa3275a6d3ad797164a57c951e8a7e686f58f41610e844378a54ad3` |
| `docs/research/c6/C6_F4_INDEPENDENT_REVIEW_20261102.md` | `cc9d4967bbba3208f04c552344c45ec531bcbc97a0e5dbd7fc3905f4d31a630c` |
| `tests/test_c6_f5_research_summary.py` | `7fc967f6c703249a385dccbf150772c9a5f32d3985d345c418761285f82d003d` |

## 验收状态和剩余项

静态复核确认路由只调用固定摘要读取器，页面不引用 F2 validator、P3 forecast API、行情 API、用户账户或交易路径。隔离 Linux Docker 定向测试 `tests/test_c6_f5_research_summary.py` 通过 **4/4**（pytest 9.2.0；镜像 `lumo-trade:local`，image ID `sha256:04aef25ec3130ff1d4a772fdf94bdf97bcda099191358db79d521ed787e0e3fc`；源码只读挂载、容器 rootfs 只读；pytest 临时安装于一次性容器 tmpfs，测试期间网络禁用）。完整记录：`lab_tmp/portfolio_c6_20261031/f5_route_smoke_20261102/pytest-linux-docker.log`，SHA-256 `b310fecb13e78baa4db4185a2e94bdfe6e3fdf41559f5d1968b8cf3d7554e008`。Windows venv 的早期尝试保留在 `host-attempt.txt`：2 passed、2 setup errors，原因是环境未安装 Robyn；该轮不计为通过或失败断言。浏览器视觉/交互与窄屏验收仍待执行。

F4 **研究运行验收通过**、**预测效果正式验收未通过**；效果状态保持 `not_confirmed`。后续若取得可核验的 PIT 数据、许可、同期 Lumo daily forecast snapshots 和调整/公司行动/日历证据，再另开长周期预注册确认实验。当前数据和指标不构成线上准确率或交易效果证据。

开发目录无 Git 元数据；此为开发树文件级接入与审查记录，不是 Git commit。没有部署、生产服务启动或生产数据访问。

## 最终浏览器验收更新 — 2026-11-02

**状态：F5 浏览器视觉与交互验收通过（限定为只读研究摘要）；F4 真实预测效果仍未通过，保持 `not_confirmed`。** 本节更新并取代上文“浏览器验收仍待执行”的状态；上文原始记录保留。

### 实际浏览器结果

使用本机安装的 Chrome 156（CDP 控制、无头截图）连接隔离浏览器测试端口 `127.0.0.1:18770`；另用篡改摘要实例 `127.0.0.1:18771` 检查 fail-closed。

- 首页存在且可点击 `/research/c6` 入口；导航后研究页 HTTP 200，显示 3 个 horizon 行、64 位摘要哈希和 `not_confirmed`。
- API HTTP 200；1/2/3 个交易日分别请求并评分 2,200 行，分母一致；返回 `not_confirmed`。
- 将聚合 JSON 复制到隔离 overlay 并追加一个空格后，篡改页面 API 返回 503；UI 显示完整性错误且没有显示指标数值。
- 390 CSS px 窄屏：页面 `innerWidth=390`、`documentElement.scrollWidth=375`，无页面级横向溢出；结果表处于独立横向滚动容器，向右滚动后最右 MAE 指标可见。
- 动态限制说明已从英文映射为简体中文；长 SHA-256 可在卡片内断行。
- 页面捕获到的请求均为 GET，无 POST/PUT/PATCH/DELETE。安全 harness 仅注册首页、研究页和摘要 API 三个 GET；首页附带的其他 API/静态资源请求均为 harness 内 404。首页引用的 Plotly CDN 请求由 CDP 拦截器以 `blockedReason=inspector` 阻断，没有外部响应。
- 浏览器页面本身只读取摘要；没有触发账户、订单、持仓、模型、行情或写入路线。

Chrome 桌面 UI 自动化因不能可靠确认现有用户窗口 URL 而被安全机制阻止，因此未操作用户可见的 Chrome 窗口；上述截图来自机器上已安装的 Chrome 156 浏览器引擎及实际页面渲染。

### 视觉修复及测试

发现限制项英文显示和 390px 下长摘要哈希造成页面溢出。现已修复本地化、哈希断行与窄屏表格滚动。

隔离 Linux Docker 定向测试：`tests/test_c6_f5_research_summary.py` **5/5 通过**（pytest 9.2.0，`lumo-trade:local`；`--network none`、只读源码/依赖挂载、只读 rootfs、非 root 用户、临时目录位于 tmpfs）。首次新增用例因测试期望误用了繁体字失败，原始失败保留；修正期望后全量 5/5 通过，见本报告对应 `pytest-linux-docker-visual-attempt-01-failed.log` 与 `pytest-linux-docker-visual-attempt-02-pass.log`。

### 当前源码 SHA-256

| 文件 | SHA-256 |
|---|---|
| `webui/templates/c6_research.html` | `e5a9de82b2012b3e1e5c19e102a6aa605bb1f9e0077ed042038615d03b7c12a8` |
| `tests/test_c6_f5_research_summary.py` | `ea63cf154529def4ea2d48bbe729cff979aa73b97087783696919992804b5308` |
| `data_store/c6_f4_research_summary.json` | `6352e588412cb3ce923e24aa0d5cf3ae55543fc54bc991eab0da25ebf4ceef00` |
| `analysis/c6_research_summary.py` | `698ed9b215e82d11904cc8c8e31243efb8eed3e90dd564808706660d9f33b209` |
| `webui/robyn_app.py` | `b6d81babbb4295549ac8a6d16b8a07cd0124b85d13ce93e148540ec30d932fc6` |
| F4 upgrade gate `docs/research/c6/C6_F4_TRUE_EFFECT_UPGRADE_GATE_20261102.md` | `9bba14ea959b1db233f0ff541262ba1669fcf88901ff61748768503321decff4` |

### 可复核产物

隔离根 `lab_tmp/portfolio_c6_20261031/f5_route_smoke_20261102/browser_qa_20261102/` 下保存：

- 首页入口截图 `f5-home-navigation.png` SHA-256 `30fdf9d8348d28b3f99c52818474396cc5c324de2e2ee7ee0871305dae84cd93`
- 桌面截图 `f5-research-desktop.png` SHA-256 `086ecd27bfeb1e60cf65d706c758e1b2a1b6f44f4f6a147c35961ce6203d9267`
- 窄屏截图 `f5-research-mobile.png` SHA-256 `874aced4a279337e7d0f0436141919322c4a69a4f936048d6bc44c8b23966ec2`
- 窄屏表格右侧截图 `f5-research-mobile-table-right.png` SHA-256 `a743502aa1735be39778571d5be29219bc06165d80ba40a99e34c506ac120576`
- 篡改闭锁截图 `f5-research-hash-failure.png` SHA-256 `a96c2273dff2b9d650c36fc01fb32817ec4053a5b642c3cbae210a35dbc6b709`
- 浏览器断言 JSON `browser-qa.json` SHA-256 `d1241dbff57c752f0f82731eec7b43d5269fa93e332114188f742a6fc5aa076c`
- Chrome CDP 控制台日志 `browser-qa-run.log` SHA-256 `33d2df6d4b2a662505503f0ee05d0b00a201b61bdb98fec25f5eaf3adbbcc720`
- Chrome CDP 脚本 `cdp_browser_qa.py` SHA-256 `76d10370bcc4f6a1394cb2ca4a5f0ea47d34614197e0a9f823b88b5a488940e5`
- 测试通过日志 `pytest-linux-docker-visual-attempt-02-pass.log` SHA-256 `c295b10ae2d4325a95919e8e654b573a43367de2f7ac6024cb81d28deeb77b6a`
- 测试修复前失败日志 `pytest-linux-docker-visual-attempt-01-failed.log` SHA-256 `291a6276037a82e72d4c170dcdf2d98e13cc81b3293d8113f60e8f0aace75e33`

### 安全事件（完整披露）

首次尝试启动原 Robyn app 时，其已注册的 startup handler 意外触发行情/新闻后台刷新，并出现对新浪行情端点和 Jin10 新闻接口的 HTTPS GET；该临时容器已立即停止并删除，未触发交易/订单操作。首次容器的完整日志未能留存，无法重建完整请求数。之后所有浏览器验收改用隔离 safe harness（仅 3 个 GET 路由），最终 Chrome 运行中所有外部资源请求都由浏览器拦截。完整事件记录见隔离根 `unexpected-startup-refresh-incident.md`，SHA-256 `c909075a3f16cdb69a928b831704b74e55a1b8e9c316dda58185abf3bf0c57a2`。

### F4 结论边界与下一步

F5 页面集成/视觉验收已通过；这只证明只读页面、API、证据摘要校验和浏览器交互达到要求。F4 Qlib 研究运行仍属于有限历史回放；真实前瞻预测效果没有通过验收，状态继续为 `not_confirmed`。执行升级必须先补齐并核验 F4 gate 指定的同期 Lumo 预测快照、PIT 候选全集、价格/公司行动/交易日历/可用时间与使用授权，再冻结至少 252 个交易日确认期、全分母、配对日期 cluster bootstrap（>=10,000 次）与 Holm 校正。没有这些外部证据前，不得把历史回放宣称为真实准确率。

## Daily requested-forecast schedule completeness — 2026-11-03

The read-only archive evaluator and CLI now accept an optional bounded requested-slot manifest (`lumo-c6-f5-requested-slots-v1`) whose rows bind `model_id`, `model_version`, `code`, and `anchor_date`. For scheduled runs, each missing forecast remains in the overall and 1/2/3-horizon denominators as `forecast_snapshot_missing`; duplicate slots and archive forecasts outside the schedule fail closed. Legacy runs remain supported but explicitly report `requested_slot_contract_status=not_provided` and unknown missing count. The schedule digest is emitted in the report.

The schedule is caller-declared, not cryptographically pre-registered or source-authenticated. This is denominator-accounting support only; all report statuses remain exploratory/not_confirmed/not_accepted.

Focused verification: `.venv-intraday\Scripts\python.exe -m unittest -v tests.test_c6_f5_archive_evaluator` — **10/10 passed**. New cases cover missing daily slots across all three horizons, duplicate schedule entries, unexpected archived slots, CLI schedule loading, and legacy unknown completeness.

SHA-256:

| File | SHA-256 |
|---|---|
| `research/c6_f5_archive_evaluator.py` | `e335b9ed25870b3a9bb0bacaa6c0f416a60e748f73afae7f871fc8394918ae6e` |
| `scripts/research_c6_f5_archive_eval.py` | `850d86bcb33de6e978ca819a245058a055fe83295822b677efe245b52eb1ecf1` |
| `tests/test_c6_f5_archive_evaluator.py` | `b5edbcb4a239bf7acd2e172be1580c834ee6fa6a9b985b41f2df53fdff3b1651` |