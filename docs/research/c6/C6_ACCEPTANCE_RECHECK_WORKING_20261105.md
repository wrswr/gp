# C6 当前工作树验收复核 — 2026-11-05

## 结论

**C6 整体验收仍为 `not_accepted`。** 当前隔离工作树的冻结 C6 Python/Node 工程回归现已完整跑通；但 F1–F5 的真实运行、数据时间线、账户会话及前瞻效果门尚无足够证据。工程回归通过不等于真实预测有效或 C6 可以签收。

## 当前树最终回归

运行目录：`lab_tmp/c6v3/run-current-tree-final-20261105-11/`。工作树为 `E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`；生产树 `E:\lumo-trade` 保持只读。

| 范围 | 结果 | 证据与限制 |
|---|---|---|
| Python C6 | **36 个文件，296 passed、0 failed、0 skipped、0 deselected；另有 10 个 subtests passed；1 warning；pytest 报告 36.89 秒，exit 0** | `pytest-c6-all.log` SHA-256 `1CDDDA544DF0D529EBD3F21F04B20225DE30B9118F503636BCE7225B23B7CF40`；前后清单 SHA-256 均为 `4E0FA233C7F4B8F881D210B1AAC4FA428197D7A6109BFB71E326FB4E1782A157`。清单覆盖 39 个测试源（36 个 Python C6 文件、3 个 Node 文件）、51 个 C6 应用源和单独的浏览器 smoke 脚本。36 个 C6 Python 文件均包含，含公共样本解析的 fixture-only 测试；此 fixture 测试不构成已验收的真实 PIT/行情输入。 |
| Node C6 UI | **3 个文件，23/23 场景通过，exit 0** | 候选池 9、日线预测 10、quote snapshot 4。`node-c6-all.log` SHA-256 `BD7332777B52F9A3B5053AFBA1D19C303A80F97007BA8EE410F3FC74F1FAF88E`。 |
| 被测文件稳定性 | **通过** | 39 个测试源、51 个应用源码及浏览器 smoke 脚本在本轮开始和结束逐项 SHA-256 一致；before/after 清单相同 SHA-256 `4E0FA233C7F4B8F881D210B1AAC4FA428197D7A6109BFB71E326FB4E1782A157`。 |
| 网络隔离 | **未观察到外连尝试** | Python `sitecustomize` 与 Node `--require` 守卫均加载；非回环 DNS/connect/sendto/socket 尝试日志均未创建（0 次）。没有访问真实数据源/模型，不启动服务、Docker/Qlib 容器或采集任务。 |
| Chromium 合成 smoke | **9/9 场景通过** | 使用只读参考 venv 中 Playwright 1.64 与系统 Chrome 156，页面加载工作副本模板/JS，全部 API 由合成 fixture 拦截：12 请求、非 fixture 请求 0、页面错误 0、未写归档。它不是实际账户 E2E。 |
| 实际账户/归档 E2E | **未运行** | 缺非生产真实测试账户、可信 resolver bundle 与真实归档环境；不把上述 synthetic smoke 当真实会话验收。 |

本轮精确 Python `argv` 保存在 `lab_tmp/c6v3/run-current-tree-final-20261105-11/run-receipt.json`；命令为工作副本 `lab_tmp/ui-venv/Scripts/python.exe -m pytest -q -p no:cacheprovider --basetemp <working>/_t/c6x11 --rootdir <working> <36 个 test_c6_*.py 文件>`。Node 顺序执行 `tests/test_c6_candidate_pool_ui.cjs`、`tests/test_c6_daily_forecast_ui.cjs`、`tests/test_c6_quote_snapshot_ui.cjs`，每个都以 `NODE_OPTIONS=--require=<network-guard.cjs>` 执行。运行时使用 Python 3.11.5 / pytest 9.2.0 / Node v22.16.0；清除代理环境变量与 `TUSHARE_TOKEN`，可选依赖来自隔离树本地 wheelhouse，不访问包站。复核发现总收据的 `command_argv_prefix` 曾残留旧 basetemp `_t/c6final3`；对照 run11 的原始 `run-receipt.json` 后已改为精确命令 argv 的前缀（`_t/c6x11`），未改动测试、源码或执行结果。

## 本轮修复与失败闭环

1. **对齐冻结 UI 清单。** 已在隔离 working 中补齐 `webui/static/lumo_c6_quote_snapshot.js`、`tests/test_c6_quote_snapshot_ui.cjs` 并将只读快照显示接入 C6 页面/日线上下文；最终回归 3/3 Node 文件、23/23 场景通过。盘后属性保持“未核验”，报价继续明确禁止进入正式预测输入。
2. **修正时间来源误标。** `webui/services/kline_service.py` 的 quote block 以 `datetime.datetime.now().isoformat(timespec='seconds')` 生成 `updated_at`，没有时区信息，也不是 provider receive timestamp。先前 UI 把其 fallback `quote_updated_at` 标成“服务端接收时间（UTC）”不准确。现在改为“服务端快照生成时间（时区未注明）”，只显示 `payload.quote_updated_at`；Node 用例还注入了一个错误的 `quote.received_at` 以确认不会把该值当成生成/接收时间。修复不改预测锚点、评分、模型、阈值或数据请求。
3. **首轮新增断言的失败已修正并复测。** `run-current-tree-final-20261105-05/node-c6-all.log`（SHA-256 `5DB0909C4BE06F0AF7641D3CF648B0ED9202AB8A58AC7B018846EE2DE7CD1BBC`）记录 quote UI 测试因断言使用 ASCII 冒号、页面实际使用全角中文冒号而失败；产品输出已符合预期。只修正断言标点，未弱化语义，随后用短 basetemp `_t/c6x11` 在 `run-current-tree-final-20261105-11` 重跑完整集并通过。中间 `-08` 因新 runner 漏加 tests 到 `PYTHONPATH` 收集失败；`-09` 因 basetemp 过长触发 9 个 `WinError 206`，均保留原始日志，不计入通过。失败记录保留，未将失败轮伪报通过。
4. 早前完整回归中发现两个当前树缺失的 runner 锁定 Dockerfile，已仅补入隔离 working，并按只读参考逐字节校验：`research/Dockerfile.c6-f3-baostock` SHA-256 `13548257FE6F5C936A57085E8581F8F5CAF975916C3756A86E8CE6E9D828274F`；`research/Dockerfile.c6-f3-real-market` SHA-256 `3FCE63A63AFFDF980B74513997E7F33FDEF197D44DA49C49E70443B083251D44`。没有启动 Docker。`pyarrow 26.0.0` 与 `duckdb 2.0.0` 按 SHA 锁从本地 wheelhouse 安装到 working 的 `lab_tmp/ui-venv`，未访问包站。

## Chromium 合成浏览器 smoke

工作副本 C6 页面在真实 Chromium 156 中运行 9 个 UI 流程场景；所有 API 响应均由测试 fixture 拦截，12 个请求中非 fixture 为 0、页面错误为 0，归档写入为 false，效果仍为 `not_confirmed`。日志 SHA-256 `C22E0808A535110DDC33F72C0E8C252F5AEF63DC34B9A3935A97F64800EA6FFA`，结果 JSON SHA-256 `DBF4436303095AC61ED0E0EEA869B4376249D949420B270C29DDC9F2BFD5595D`。这关闭“本地 synthetic Chromium 页面流从未跑”的缺口；真实账户、resolver 与归档 E2E 仍未运行。

## 附加数据证据：现有 BaoStock 样本与公开候选库

只读审计脚本 `lab_tmp/c6v3/audit-existing-baostock-sample-20261105-02/audit_baostock_bundle.py` SHA-256 `427ec3a35dff79de864da588271f082d2c0a56b3c6f154659678fe8414efd423`；收据 `lab_tmp/c6v3/audit-existing-baostock-sample-20261105-02/audit.json` SHA-256 `b42cf0409cc4c305b2e66c7b7d90fc793dad2a27dbfcb8bc092346672fd42af5`。11/11 检查通过，四个输入文件 SHA-256 全匹配；核实模型输入证券集合与来源覆盖证券集合相同，模型输入键严格等于 coverage 中标为 `model_input` 的键且排除全部 embargo 键，并逐股确认恰有 1 行 embargo 排除、模型拆分为 train/validation/forecast = 10/2/4 行。分母为：100 只非代表性抽样证券 × 17 个来源覆盖交易日 = 1,700 行；embargo 后为 1,600 行模型输入（100 × 16），其中 train 1,000、validation 200、forecast 400、excluded 100。forecast 成熟标签 0。v4 收据分别验证来源覆盖、模型输入、证券/日期键和逐股 embargo 分母。

该样本仅证明离线解析/覆盖分母可复现：source release 未给出、knowledge time 未提供、PIT 未证明、BSE 未覆盖、公司行动/复权数据不完整（仅 8 行 adjustment factor），效果 `not_confirmed`，验收 `not_accepted`。

另查到公开候选 `noblechang/a-share-data`。仓库自述数据覆盖 2010-01-04 至 2026-09-24、含退市股，并把用途限定为学习与研究；Release 页面列出 955 MB 的 `ashare_pit.duckdb`，SHA-256 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778`，与冻结 F3 runner 的期望哈希相同（[仓库说明](https://github.com/noblechang/a-share-data)，[Release 资产清单](https://github.com/noblechang/a-share-data/releases/expanded_assets/FREE_DATA_v0)）。这些是仓库自述和公开资产元数据，不代表我们已验证数据内容或授权条款；没有核验到正式数据许可证。

目标文件 `lab_tmp/c6_public_data_intake_20261104/ashare_pit.duckdb` 当前不存在。一次 `curl.exe -I -L --max-time 30` HEAD 探测在拿到 HTTP 状态前连接被重置，未下载文件，也未转用其他镜像。若要继续固定 runner 的本地格式/覆盖检查，请在本机浏览器下载该 Release 资产，放到上述精确路径，并确认 SHA-256 与 `95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778` 一致；该动作只会解锁离线数据检查，不自动通过 F3。



### Linux / Docker runner 只读预检

本机 WSL 有 `Ubuntu-24.04`；以非 root UID 1000 运行，Docker CLI 和 daemon 可用。只读 `docker image inspect` 命中冻结镜像 `lumo-c6-f3-real-market@sha256:7aaac23b0bb896a1bde554f20409636d6a89ea0baf2a2b4cbe567476185596ad`，返回 image ID 与 pin 一致。C6 的 `research/requirements-qlib.lock` 有 190 条非注释依赖、0 条格式错误，含唯一 `pyqlib==0.9.7` 哈希 pin，文件 SHA-256 `61e1152b2849f6a746e837312f9682fe5a911737c6c10d8ca01a8b8c157ce850`。无须再安装/重建这些环境组件。

C6 系统 pin `/etc/lumo-c6/approved-signer.sha256` 为 `root:root 0444`，runner helper 返回 `efbbf58c8f0c454854f86b6b854bca943e5c54a960f3458f90726e995f31dd2d`。默认 `lumo-c6-approval/approval-public.pem` 与 C5 公钥 SHA 均为 `811c1c082726aacf733ae03f8774b889b3307a6e189797fd17e403116fee7a07`，不匹配，不得用于 C6。进一步在本机找到匹配的 C6 专用密钥对：`/home/admin123/.local/share/lumo-c6-approval-20261102/approval-public.pem` SHA 为 `efbb…`；同目录 `approver-private.pem` 存在，权限 `1000:1000 0600`。因此无需改系统 trust pin。此前 C5 命令的自验只证明其 keypair 自洽，C5 source-lock 错误也不是 C6 lock 的状态。

现在没有签署任何 C6 approval payload。等固定数据文件和输入 bundle 准备完成后，只对新生成的、哈希绑定且限时的一次性 C6 payload 使用这把匹配的 C6 密钥签名；私钥留在本机，不要复制到 C5 路径或发到聊天。当前仍需数据输入、可信 bundle 与隔离账户证据。

## F1–F5 逐门验收结论

| 门 | 当前有证据通过的部分 | 仍未通过/未确认的门 |
|---|---|---|
| F1 候选池与完整分母 | 隔离服务/API、账户快照、完整命中/排除/未评估分母及合成 UI 合同通过。 | 无非生产真实用户会话与权威 PIT 全市场候选全集及排除理由证据；不能把合成候选池当真实账户/全市场覆盖。 |
| F2 日线预测合同/API/UI | 请求版本/锚点/期限、fail-closed、只读评估合同及 Node UI mock 回归通过。最新隔离 CPU smoke 已用固定哈希 Kronos-mini/Tokenizer 与 PyTorch 2.10.0+cpu 加载真实本地权重，并对 64 条合成 bar 产出 3 个有限收盘值。 | `lab_tmp/ui-venv` 本身仍无 PyTorch；通过的实际模型 smoke 使用独立 `c6m/smoke_20261105b/venv`。Linux root-owned 签名 evidence resolver/bundle 和可信真实输入/账户会话未配置，正式 API 归档链路仍不能验收。 |
| F3 来源与 PIT | admission/schema、runner 及 fixture 解析合同的隔离测试通过。 | 用户声明官方授权按业务前提记录；这不补齐当前数据集的 PIT 股票池及变更、停复牌/退市、公司行动/复权语义、交易日历、来源版本与发布时间/可用时间/接收时间。现有 exploratory 样本仍 `not_accepted` / `not_confirmed`。 |
| F4 前瞻效果 | 预注册、成熟标签、缺失分母及统计重算器代码合同测试通过。 | 成熟确认标签 **N=0**；252 个真实交易所交易日确认期尚未形成。需要可信 F1–F3 数据链及同期不可变预测/输入，不能用历史回放补日期，也不能报告模型准确率提升。 |
| F5 归档与历史评估 | API/仓库/resolver/auth 的 mock 合同和页面 DOM 测试通过；缺 resolver 时失败关闭行为保留。 | 未在隔离非生产真实测试账号会话中完成页面登录、正式归档与历史读取的浏览器 E2E；Playwright 不在隔离 Python 环境，resolver 亦未配置。 |

外部准入的细项以 JSON 收据 `external_gates` 为准。模型和 Tokenizer 的本地加载/推理 smoke 已通过；接下来 F2 仍需要可信 resolver 签名 bundle 与可审计真实输入/非生产账户会话，当前未配置服务进程的模型运行环境也需在目标隔离部署中复验。F1/F3 需要逐日 PIT/公司行动/日历/可用和接收时间样本；F5 需要可信 resolver 下的实际浏览器归档操作；F4 需要从可信链路开始的同期预测和成熟标签连续采集。F4 的 252 交易日是实际积累时间门，不能靠单次命令缩短。

本地 Kronos smoke 收据位于 `lab_tmp/c6v3/run-kronos-final-20261105-01/model-smoke.log`，SHA-256 `40BCEB5D6747298CB289BCEFBA99CDBC6FE2F179166C6A776469D00224D2D637`，exit 0；固定 model/tokenizer tree 哈希由当前 loader 在加载时核验。输入明确为 synthetic smoke，未写归档，`effect_status=not_confirmed`。它关闭的是“本地 pinned model/runtime 完全缺失”的旧判断，不代表真实预测服务和效果通过。

## 最终判断

当前工作树的 C6 本地 Python/Node 工程回归通过；pinned Kronos 本地 CPU smoke 通过；quote snapshot 页面也已对齐冻结测试清单并修复时间语义。但真实账户、可信数据/PIT 时间线、可信 resolver 下的正式归档浏览器 E2E 与成熟效果证据仍缺。**因此 C6 总体必须保持 `not_accepted`；不得宣称真实数据准确率或预测效果已经通过。** 完整日志、测试/源码 SHA 与逐项 gate 在 [JSON 收据](C6_ACCEPTANCE_CURRENT_WORKING_20261105.json)；该文件 SHA-256 为 `CDE27B28EE557F35F7FE31B896AEAB61E66B42B07BA5649A5E96350A73D22152`，旁边 `.sha256` 文件保存校验值。
