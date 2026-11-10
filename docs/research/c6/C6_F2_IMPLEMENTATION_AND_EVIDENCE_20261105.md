# C6 F2 当前工作树实现与验收证据 — 2026-11-05

## 范围与结论

本轮只在隔离工作树补齐 F2 的本地实现与定向回归；生产树只读。F2 页面、预览、正式归档、账户只读评估和服务端模型身份接线已在当前工作树形成可复验路径。结论限定为：**本地服务/API/Node 合同测试通过；C6 整体及真实 F2 预测仍未验收。**

冻结目标仍是 `close-session-return-v1`，按 `C[t+h]/C[t]-1` 输出 h=1/2/3 个交易所时段收益。B0/B1/Kronos 的预览均不归档；只有由服务端 resolver 准入的正式预测可以归档。所有运行响应继续标为未确认；没有校准证据时不产生区间覆盖率或准确率主张。

## 本轮代码增量

1. `webui/services/model_runtime.py` 新增 C6 专用 `load_c6_pinned_model_payload`。它只接受 `kronos-mini`/CPU，只从配置路径或用户模型根的固定目录读取模型和 tokenizer；两份制品都需有 `config.json`，树 SHA-256 与固定值一致，模型 revision 与 tokenizer revision 必须是 40 位固定 commit 标识。校验全部完成后才调用 `from_pretrained(..., local_files_only=True)`。此函数没有 ModelScope/Hugging Face 下载回退。缺少文件、revision 未固定、哈希不符、依赖不可用均返回 503 且不调用不受信任的加载路径。
2. `webui/core.py` 为 Kronos-mini 固定模型 ID、revision、模型/Tokenizer 树哈希及两个本地目录环境变量；运行上下文保存和读取模型身份描述。
3. `webui/robyn_app.py` 将登录保护的 C6 模型加载路由接到本地固定加载器；正式 `KRONOS` 路由只把服务端已加载 predictor、Pandas 和哈希身份送入 1/2/3 日 runner。成功归档返回 HTTP 201；缺 resolver 的正式请求维持 503、不打开 DB、不归档。
4. 新增 `tests/test_c6_local_model_runtime.py` 覆盖本地固定路径加载、缺文件不回退、hash mismatch 不反序列化、revision 未固定不反序列化及三日 runner 输出。Robyn 测试增加模型加载认证调用和正式 KRONOS runner 接线用例。

上述哈希只绑定本地制品字节，不证明供应商来源、许可、PIT 行情或预测效果。C6 页面不生成组合/交易/买卖指令。

## 当前树测试证据

所有运行均在 `working` 下，由 `lab_tmp/ui-venv` 的 Python 3.11/pytest 9.2.0 和本机 Node 执行；输出和唯一 basetemp 位于 `c6v3/run-f2-20261105/integration-06/`。生产 DB、真实行情、外部模型/API 未调用，也未启动常驻项目服务。

| 集合 | 命令 | 分母/结果 | 原始日志 SHA-256 |
|---|---|---|---|
| F2 服务、resolver、P3 adapter、仓库、应用服务 | `python.exe -m pytest -q -p no:cacheprovider --basetemp c6v3/run-f2-20261105/integration-06/temp --rootdir . tests/test_c6_local_model_runtime.py tests/test_daily_forecast_application_service.py tests/test_daily_forecast_preview_service.py tests/test_daily_forecast_repo.py tests/test_daily_forecast_evaluation_service.py tests/test_daily_forecast_api_contract.py tests/test_c6_p3_adapter.py tests/test_c6_daily_evidence_resolver.py tests/test_c6_p3_forecast_adapter.py` | 125 passed，0 failed，0 skipped，2 subtests passed，1 pytest warning；pytest 11.40s，进程总计 14.95s，退出 0 | `57293c79d09faa0b5ce82f54ee116117cfa55c9a70f4343e561c3fc1630321f9` |
| C6 页面/API/路由契约 | `python.exe -m pytest -q -p no:cacheprovider --basetemp c6v3/run-f2-20261105/integration-06/api-temp --rootdir . tests/test_robyn_app.py -k 'c6 or route_manifest'` | 45 collected；10 passed、35 deselected，0 failed，1 warning；4.91s，退出 0 | `ae57378bb15b018e2f31c81ff23627a733b229ab4acb0a322c17491d377ccf27` |
| F2 页面 JS | `node tests/test_c6_daily_forecast_ui.cjs` | 10/10 场景通过，退出 0 | `e55714ab5584206be697353ecbff25709c7f483fb35e128f2a13dfd1246c100d` |
| F1 相关 Python 回归 | `python.exe -m pytest -q -p no:cacheprovider --basetemp c6v3/run-f2-20261105/integration-06/f1-temp --rootdir . tests/test_c6_candidate_snapshot_service.py tests/test_c6_request_auth.py` | 13 passed，0 failed/skipped，1 warning；1.10s，退出 0 | `84e1334358d1db43f0a267a92001163ab57a34e64311600e9abb9a9fde7dc69a` |
| F1 页面 JS 回归 | `node tests/test_c6_candidate_pool_ui.cjs` | 9/9 场景通过，退出 0 | `b345685b6d3b0963bb524223e6dc126f8456da9311a62acf53c24c160263a93f` |

Run 收据、耗时文件、所有相关源码/测试当前 SHA-256 见 `C6_F2_EVIDENCE_MANIFEST_20261105.json`。C6 F1 浏览器截图/Chromium 旧证据不作为本轮 F2 页面实机证据。

## 保留的失败与执行边界

- 使用默认 `python -m pytest` 的环境没有安装 pytest：命令于测试收集前退出 `No module named pytest`，0 项执行。随后用隔离 `lab_tmp/ui-venv` 成功执行，不安装任何依赖。该环境切换记录在 `c6v3/run-f2-20261105/integration-05/python-default-env-preflight.txt`。
- F2 首轮服务测试 `integration-05` 有 124 passed、1 failed：缺制品测试夹具没有设置冻结的 40 位 revision 字段，loader 正确拒绝未固定 revision，断言原本期望“制品缺失”错误。只补齐 fixture revision 后保留原失败日志，并在新的 `integration-06` 用例集合重新运行 125/125；不是更改产品门槛。
- F2 Robyn 测试使用 `TestClient` 与 mock resolver/model hooks；Node 页面测试用测试 stub。不代表当前实际模型已加载或真实源已接入。没有运行未审查的真实数据脚本。
- 本机 `huggingface_hub==1.23.0` 的 `PyTorchModelHubMixin.from_pretrained` 签名含 `local_files_only`；但 `lab_tmp/ui-venv` 未安装 torch，因此不能实例化真实 Kronos 类作本地目录权重 smoke。未尝试联网下载或安装 torch。

## 尚需外部条件 / 不可宣称项

1. Windows 环境中 `KRONOS_USER_DIR`、`LUMO_KRONOS_MINI_MODEL_DIR`、`LUMO_KRONOS_MINI_TOKENIZER_DIR` 未设置；默认 `models/c6-pinned/Kronos-mini` 和 `Kronos-Tokenizer-2k` 两个目录不存在，隔离 venv 也没有 torch。因而当前 C6 模型加载按设计返回 `c6_kronos_local_artifact_not_configured`；真实 Kronos 加载 smoke 未完成。需要在受控隔离运行环境安装兼容的 torch，并由管理员本地提供与代码固定树 hash 相符的模型和 tokenizer 文件，之后才可做禁网加载验证。不得下载任何未核对来源/许可的模型包。
2. 正式输入 resolver 固定读取 Linux `/etc/lumo-c6/daily-evidence/` 下的 root-owned 签名配置。当前 Windows 环境不支持该 verifier；正式路线不能进入真实行情读取，现阶段应继续 503 且 `persisted=false`。
3. F2 schema/单位结构兼容不是数据来源、官方权利、授权范围、可信交易日历、复权公司行动、PIT universe 或特征可用时间证据。F3 仍 `not_accepted`。
4. F4 同期预测成熟标签 N=0，预注册的 252 个真实交易所交易日确认期尚未开始；不得出准确率或效果通过结论。
5. 本轮没有 Chromium/Playwright 实机测试：Python Playwright 与 Node Playwright 均未安装。最终跨阶段浏览器测试仍待当前树 F1–F5 本地代码冻结后执行。

## F2 验收判定

- **当前工作树 F2 工程/API/Node 合同：通过所列定向测试。**
- **实际模型加载、真实 resolver/账户会话、可信市场数据接入：阻塞/未确认。**
- **F2 整体验收：未通过。C6 总体验收：未通过。**

## 状态补充 — 2026-11-05 当前隔离 smoke

本报告上方关于“未安装 torch、固定 artifacts 缺失、尚无真实 Kronos 本地加载”的检查反映较早的 `lab_tmp/ui-venv` 运行环境，不是当前所有隔离环境的状态。随后在独立 `c6m/smoke_20261105b/venv` 中，使用本地 pinned Kronos-mini 与 Tokenizer 文件、PyTorch 2.10.0+cpu，重新调用当前 `load_c6_pinned_model_payload` 和 `run_kronos_daily_bars`：64 根合成 OHLC 输入产生 3 个有限日线预测值，exit 0，禁网守卫已加载且未观察到外连。原始日志 `lab_tmp/c6v3/run-kronos-final-20261105-01/model-smoke.log` SHA-256 `40BCEB5D6747298CB289BCEFBA99CDBC6FE2F179166C6A776469D00224D2D637`。固定 artifact tree hash 在加载时已通过当前 loader 核验。

此更新关闭“当前隔离环境完全没有模型权重/运行时”的旧判断；不关闭目标服务进程环境部署复验、Linux root-owned trusted evidence resolver、真实账户/数据准入、正式归档或预测效果门。此 smoke 使用 synthetic 输入、不写归档，效果仍为 `not_confirmed`。更新后的 F2 JSON manifest SHA-256 为 `D0DC8DB802CECA6367E38AE74B8C57097A16BE19562872C516CCF44D7E83EF10`；最终 C6 收据同步更新 F2 状态。

