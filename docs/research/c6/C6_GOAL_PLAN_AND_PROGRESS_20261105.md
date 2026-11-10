# C6 验收目标计划与进度 — 2026-11-05

## 目标

在隔离工作副本逐项完成 C6 F1–F5 的代码、调用链、合同与冻结测试验收；如需真实源、部署会话或前瞻时间序列，则单独列外部门槛，不把本地合成验收冒充整体验收。最终结论只能是由本地证据支持的逐项状态；F4 未满足冻结确认期时 C6 总体不得标“已验收”。

## 固定边界

- 唯一可写项目目录：`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`。
- `E:\lumo-trade` 为只读参考；不在生产/源项目启动服务、写数据或改文件。
- 只用合成/mock/临时存储测试；不调用真实行情供应商或模型服务，不启真实采集、常驻、部署、迁移或交易执行。
- 预测研究范围，不产生买卖、组合、下单或收益保证。
- 用户提供的“官方授权已获”作为业务前提记录；它不替代数据来源时间线、PIT 股票池、公司行动、日历、接收时间或运行证据。

## 按依赖顺序实施

| 顺序 | 包 | 交付/验收 | 当前状态 | 未关闭门 |
|---|---|---|---|---|
| 1 | F1 候选池与完整分母 | 登录态候选筛选、完整命中/排除/未评估分母不可变快照、账户隔离 API/UI、哈希/失败关闭；Python/Node/Chromium 合成回归 | 既有 F1 工程证据见 `C6_F1_WORKING_INTEGRATION_20261105.md`；本轮针对 F2 对共享 core/API 的改动做回归：Python 13 passed，Node 9 场景通过 | F1 Chromium 证据早于本轮共享 API 改动；真实测试账户会话、可信来源、权威 PIT 全市场分母仍未证明；最终跨阶段浏览器回归待全包后执行 |
| 2 | F2 日线预测合同与 API/UI | 核对并接入请求/目标版本/锚点/日历/复权合同；正式请求只由服务端可信 resolver 供数；未配置时 503 且不建库/不归档；历史只读评估有账户隔离；UI 明确“仅结构兼容、未校准” | 工作副本的 F2 页面/API/预览/只读评估/可信输入门/本地哈希固定 Kronos 加载与正式 runner 已接线；独立隔离 CPU smoke 已成功加载固定权重/Tokenizer 并产出 3 个 synthetic 预测 bar。既有服务/API/adapter 回归证据见 `C6_F2_IMPLEMENTATION_AND_EVIDENCE_20261105.md` | 正式服务请求仍依赖 Linux root-owned 签名 evidence resolver/bundle 和可信真实输入/非生产账户会话；`ui-venv` 运行正式服务的模型依赖与浏览器端到端尚未复验。CPU smoke 不证明真实预测效果；F4 仍 not_confirmed |
| 3 | F3 数据来源与 PIT 运行证据 | 数据准入合同、来源/字段/复权定义哈希、完整 PIT 成分与变更、停复牌/退市、公司行动、日历、可用/接收时间、冻结 runner 证据 | 当前工作树 F3 定向集 50 passed、0 failed、0 skipped、3 subtests；Windows 纯权限策略 helper 缺陷已最小修复并同集合复测。详见 `C6_F3_IMPLEMENTATION_AND_EVIDENCE_20261105.md` 与 JSON manifest | 用户已声明官方授权，按已授权前提处理；仍缺可审计真实来源样本、完整 PIT 成分/排除、公司行动和复权、日历及可用/接收时间证据，数据验收仍 `not_accepted`；未运行 Docker/Qlib |
| 4 | F4 前瞻效果确认 | 不可变同期 Lumo 预测、版本、输入和成熟标签按预注册规则配对；保留缺失/未成熟分母，报告比较基线、统计量与哈希 | 当前树预注册合同/质量重算器/Qlib probe 辅助函数定向集 35 passed、0 failed、0 skipped；实际效果维持 `not_confirmed`，成熟标签 N=0。详见 `C6_F4_IMPLEMENTATION_AND_EVIDENCE_20261105.md` 与 JSON manifest | 需可信 F1–F3 输入、同期不可变预测、成熟标签及实际积累 252 个交易所交易日；不能用回放或重复计算缩短 |
| 5 | F5 研究归档与历史评估页 | 按账户只读列出/查看 F1/F2/F4 证据，明确 `not_confirmed`，正确显示缺失/未成熟分母；API 与页面失败关闭 | 当前树服务/仓库/resolver/鉴权定向集合 125 passed；C6/API route 10 passed（35 个非 C6 用例选择性排除）；Node 10 场景通过；另有 9 场景 Chromium synthetic smoke 通过（真实会话仍未测）。详见 `C6_F5_IMPLEMENTATION_AND_EVIDENCE_20261105.md` 与 JSON manifest | 合成 Chromium 已通过；真实非生产账户会话、可信 Linux resolver 与真实归档尚未验收；显示状态继续保持 `not_confirmed` |
| 6 | 总体验收 | 在 `working` 对冻结 C6 Python/Node 套件与跨阶段浏览器集成回归；记录命令、分母、耗时、源码/测试哈希和网络守卫结果 | 当前树最终回归：36 个 Python 文件 296 passed、0 failed、0 skipped、0 deselected，另 10 subtests、1 warning，36.89 秒；Node 3 个文件 23/23 场景通过。39 个测试源、51 个 C6 应用源与浏览器脚本前后哈希稳定。quote snapshot 清单已补齐并复测。另有固定 Kronos 本地 CPU smoke 通过。见复核报告与 JSON 收据 | Python/Node 工程回归与本地模型 smoke 通过；真实账户/归档浏览器 E2E 未运行（合成 Chromium smoke 9/9 通过），真实账户、可信 resolver、PIT 时间线和前瞻标签仍未满足。F4 成熟标签 N=0，252 个实际交易日未积累；C6 整体仍 `not_accepted` |

## 本轮执行顺序与完成定义

1. 先封存 F1 的可复验哈希清单和准确测试收据；记录一个被排除的非 C6 用例在单独运行时的实际失败，不隐藏也不将其错误归因于 F1。
2. 冻结 F2 本次目标合同边界，再一次性把缺失模块与路由接入当前 F1 工作树；保留 P3 旧路径和 F1 代码，不覆盖冲突文件。
3. 先运行 F2 单元/API 目标集，再运行 F2 Node/Chromium；检查失败最小修复后同用例复测。新增和修改文件均生成前后 SHA-256 收据。
4. 按 F3→F4→F5 顺序逐包实施和测试；F4 真实成熟标签不足时只能保留 `not_confirmed`。
5. 最后运行冻结总集并做只读复核。只有 F1–F5 的本地代码验收都各有当前树证据，才可称“本地工程项完成”；真实 PIT、账户和 252 日门未通过时仍不得称“C6 整体通过”。

## 仍需提供的外部验收条件（按顺序）

| 顺序/门 | 需要准备的材料或环境 | 解除条件 |
|---|---|---|
| 1 · F1/F5 身份与浏览器 | 隔离非生产测试账户/会话在本机配置（不要把密码或 token 发到聊天）；可清理的测试归档目录；仅对隔离构建开放访问。 | 浏览器证明会话映射、账户隔离、归档列表/详情/失败态。 |
| 2 · F2 可信 resolver | Ubuntu-24.04、非 root UID 1000、Docker daemon、固定镜像和 root-owned 0444 trust pin 均通过只读预检；已找到公钥 SHA 与 pin `efbb…` 匹配的 C6 专用密钥对，私钥仅本机 0600。默认路径 `lumo-c6-approval` / C5 key 的 SHA `811c…` 不匹配，不得使用。 | 用版本化 C6 key 路径处理新鲜的一次性 C6 payload；准备可信 root-owned 只读输入 bundle 与隔离测试账户。私钥/账户凭证留本机，不能发聊天。 | 签名和数据时间线验证通过；坏签名/缺包 fail-closed；不触碰生产服务/数据库。 |
| 3 · F3 数据时间线 | 来自用户声明已获授权来源的有限样本：来源/版本/字段定义、PIT 成分及退市变化、交易日历、停复牌、公司行动/复权，以及市场日期、数据可用和接收时间。这里不再要求补交授权书。 | 可复现哈希与完整分母，逐项通过冻结 PIT/时间语义准入；否则保持 `blocked_external_evidence`。 |
| 4 · F5 实际归档 | 用上述隔离账户、resolver 和测试输入进行实际浏览器/API 归档、账户范围读取与历史评估。 | 保存脱敏的命令/页面/API 证据和归档哈希，证明写入与回读属于测试账户。当前 9 场景浏览器结果全由 fixture 拦截，不算这项通过。 |
| 5 · F4 前瞻效果 | F1-F3 通过后，开始保存不可变的同期预测、输入和成熟标签，逐日累计并保留请求/缺失/未成熟分母。 | 预注册的 **252 个真实交易所交易日**与成熟标签满足冻结统计条件。当前 `N=0`、`period_started=false`，不能靠回放或补写历史日期缩短。 |

## 当前进展记录

- 2026-11-05：F1 已接入 `webui/core.py`、`webui/robyn_app.py`、筛选服务、桌面模板和新增账户快照/认证模块。F1 精确复测 Python 73 passed、1 deselected、1 warning；Node 9 场景通过；Chromium 8 场景通过，14 个请求均为合成拦截、0 页面错误。单独重跑被排除的 `test_data_source_preferences_endpoint_saves_user_priority` 得 1 failed：旧断言期望优先级恰为 `[sina,eastmoney,tushare]`，实际还包含默认兜底 `baostock`；记录为独立未解决回归，不改 F1 范围。F1 只算工作副本合成工程通过，非真实用户/来源验收。
- 2026-11-05：F2 只读复核确认主要缺口是模块和产品调用链不在当前工作树，以及 P3/F2 合同身份/单位不能直接互认；开始 F2 实现前不宣布 F2 通过。
- 2026-11-05：F2 初次回归记录当时 `ui-venv` 中无 Torch/模型；该运行时状态后来由独立 `c6m/smoke_20261105b/venv` 与当前本地固定 artifact 路径补足，不再作为“模型完全无法加载”的当前结论。可信 resolver/真实输入门仍未解除。
- 2026-11-05：完成 F3 当前树合同/runner 定向复测。首次收集时发现命令需显式 `PYTHONPATH=<working>\tests;<working>`；设置后复现 1 个跨平台权限谓词单测失败（49 pass/1 fail/3 subtests），定位为 `_trusted_pin_stat_valid` 将 Unix `os.getuid` 能力错误绑定到纯 stat 属性判断。保留失败日志，只从属性 helper 删除宿主能力条件，保留 approved runner 的 Linux-only 执行门。同集合复测 50 passed、0 failed、0 skipped、3 subtests passed。该用例未启动 Docker/Qlib。真实来源、完整 PIT universe、公司行动/复权和时点时间线仍缺，F3 仍 `not_accepted`，C6 不可整体验收。详见 `C6_F3_IMPLEMENTATION_AND_EVIDENCE_20261105.md` 与 `C6_F3_EVIDENCE_MANIFEST_20261105.json`。
- 2026-11-05：F4 当前树定向回归通过：预注册/PIT/成熟标签合同、完整缺失分母与质量指标重算器、Qlib probe 的解码/样本工具共 35 passed、0 failed、0 skipped。仅合成合同测试；未训练或运行 Qlib，成熟标签 N=0，252 个真实交易日确认期未开始，F4 仍 `not_confirmed`。详见 `C6_F4_IMPLEMENTATION_AND_EVIDENCE_20261105.md` 与 `C6_F4_EVIDENCE_MANIFEST_20261105.json`。
- 2026-11-05：F5 当前树复核：相关服务/仓库/输入合同集合 125 passed、2 subtests；Robyn C6/API 路由 10 passed、35 个非 C6 用例选择性排除；Node UI 10/10。后续补跑 9 场景 synthetic Chromium smoke（Playwright 1.64/Chrome 156；真实账户 E2E 仍未执行）；可信 resolver bundle 也未配置，因此正式真实输入仍按 503 失败关闭。F5 页面工程合同有测试，部署/浏览器/真实证据门未通过。详见 `C6_F5_IMPLEMENTATION_AND_EVIDENCE_20261105.md` 与 `C6_F5_EVIDENCE_MANIFEST_20261105.json`。
- 2026-11-05：最终当前树回归 `lab_tmp/c6v3/run-current-tree-final-20261105-11`：36 个 C6 Python 文件 296 passed、0 failed、0 skipped、0 deselected、10 subtests、1 warning，pytest 36.89 秒；Node 3 文件 23/23 场景通过。39 个测试源、51 个应用源码及 browser smoke 脚本前后哈希一致；Python/Node guard 均加载，外连尝试 0。Chromium 156/Playwright 1.64 合成页面 smoke 9 场景通过，12 个 API 请求全部为 fixture、未写归档。`-08`/`-09` runner 失败保留并排除（PYTHONPATH 收集错误、长路径 WinError 206）；短路径 `-11` 全集通过。JSON 收据 SHA-256 `D43132B7C89568A3B2CF9769494DF50E47FA1B06ACA6634159699FB4ED4DA885`；整体 C6 仍 `not_accepted`。
- 2026-11-05：重新核验模型当前状态，使用隔离 `c6m/smoke_20261105b/venv`、CPU PyTorch 2.10.0+cpu、固定 model/tokenizer artifacts，沿当前 `load_c6_pinned_model_payload` 与 `run_kronos_daily_bars` 实际函数完成 64 根 synthetic OHLC 的本地加载/推理 smoke；3 个输出有限，exit 0、约 7.4 秒，网络守卫加载且无事件。日志 `lab_tmp/c6v3/run-kronos-final-20261105-01/model-smoke.log` SHA-256 `40BCEB5D6747298CB289BCEFBA99CDBC6FE2F179166C6A776469D00224D2D637`。不写归档，效果 `not_confirmed`；可信 resolver、真实输入/账户与 F4 前瞻门仍未过。
- 2026-11-05：本地 pinned Kronos smoke 已通过；最终 run11 的全量回归和 synthetic Chromium smoke 已记入收据，JSON SHA-256 `D43132B7C89568A3B2CF9769494DF50E47FA1B06ACA6634159699FB4ED4DA885`。F1/F2/F3/F4/F5 外部门仍未全通过，C6 整体验收保持 `not_accepted`。
- 2026-11-05：独立收据审计发现总 JSON 的 `command_argv_prefix` 与 run11 原始 runner 收据不一致，残留旧 basetemp `_t/c6final3`；已校正为与实际 `command_argv` 一致的 `_t/c6x11` 前缀，并更新 JSON SHA-256 sidecar 与复核报告引用。复核后的 `source_files=51`、`test_file_hashes=40` 全部与当前工作树匹配（0 hash mismatch）；测试日志与既有测试分母未改。真实账户、可信 Linux resolver、PIT 数据包、F5 账户归档 E2E 和 F4 252 个交易日门仍未满足，整体仍 `not_accepted`。
- 2026-11-05：补充现有 BaoStock/数据文件证据审计。只读脚本 SHA-256 `427ec3a35dff79de864da588271f082d2c0a56b3c6f154659678fe8414efd423`，收据 SHA-256 `b42cf0409cc4c305b2e66c7b7d90fc793dad2a27dbfcb8bc092346672fd42af5`，11/11 检查通过；确认 100×17 来源覆盖 1,700 行，embargo 后 100×16 模型输入 1,600 行，模型输入精确匹配 coverage 的 model_input 键且排除 embargo 键，逐股排除 1 行、拆分 10/2/4，forecast 标签 N=0。现有样本仍因 PIT/time/source release/BSE/公司行动缺口为 not_accepted。公开候选 DuckDB 与 runner 固定 SHA 相同但本地文件缺失，单次 HEAD 连接重置、未下载。更新 JSON 收据 SHA-256 为 `cde27b28ee557f35f7fe31b896aeab61e66b42b07ba5649a5e96350a73d22152`；C6 总体保持 `not_accepted`。
- 2026-11-05：只读检查当前 WSL/C6 runner 条件。Ubuntu-24.04、UID 1000、Docker CLI/daemon、固定 image digest 与 190 行 Qlib lock 均可用，lock 0 条 malformed；已找到 SHA 与 root pin `efbb…` 匹配的 C6 专用公钥和本机 0600 私钥。默认/C5 key `811c…` 不匹配且不得复用；无需更改 pin。未生成/签署 approval、未启动容器；实际输入 DB、可信数据 bundle 和非生产账户仍缺。更新 JSON SHA-256 为 `cde27b28ee557f35f7fe31b896aeab61e66b42b07ba5649a5e96350a73d22152`；整体仍 `not_accepted`。
