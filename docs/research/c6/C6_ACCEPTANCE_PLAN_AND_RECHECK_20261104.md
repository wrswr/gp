# C6 验收复核与收口计划 — 2026-11-04

## 当前结论

**C6 尚未达到整体验收条件。** 本次按冻结清单完成了隔离源码快照的回归复测：Python 36 个测试文件 **288 passed、0 skipped、10 subtests passed、0 failed/errors**；Node 3 个文件 **22/22 scenarios passed**。这证明被测快照的工程合同和合成集成测试通过，不证明当前 `working` 树是同一版本，也不证明真实数据准入、已部署用户会话或预测效果通过。

产品范围仍是 forecast-only；本复核没有改评分/预测逻辑，没有请求真实行情，没有启动项目服务，也没有访问生产数据库。生产树只读。

## 本次回归证据

| 项目 | 结果 / SHA-256 |
|---|---|
| 冻结回归基线 | `lab_tmp/c6_all_unit_regression_20261104/run-02/manifest.json`；`E34E6AFED83EDB17C620FB121099F2BBF385BACB5F5077C92C5D9B72DEF6503A` |
| 本次隔离源码清单 | `c6v3/run-04/source-manifest.json`；`FD996C42D587B21973135AA48D01D345C51CC840AF60FA774FE2D16D7D4DCD70` |
| 回归收据 | `c6v3/run-04/run-receipt.json`；`167BA9E6E008E7CD9FE5FF51A32C83FD2B592C5FA6843129292C9D8F022692A5` |
| Python 日志 | `c6v3/run-04/pytest-c6.log`；`E7AB6A23FCE88229174EAB1BEF579748A5152BEEFDA48CB6E3AA1D67F5167EBD` |
| Node 日志 | `c6v3/run-04/node-c6.log`；`5F1EE887DCF4EC49351C51E4EFBB740DB3F5C82A44557106FA89F0E04425B2EC` |
| 可选依赖离线安装日志 | `c6v3/run-04/dependency-install.log`；`FFF8CE7FCFA1EE323A9A1D442221FD83648270E3FD2B83A219CBD39F94CF2268` |
| 依赖锁 | `c6v3/run-04/optional-test-deps.lock`；`41CB2CD3E09134CC1F7ADF071CB70D6599AD7B641E25EBF710D65B24ED6B12D7` |

测试环境为 Python 3.11.5 / pytest 9.2.0 / Node v22.16.0。复测前后只读源和隔离 checkout 均核验 686/686 文件，哈希错误 0。Python 36 个测试文件、Node 三个测试文件的完整命令保存在回归收据中。运行期间记录到的外部网络尝试为 0；另用不发起 socket 的合成探针验证守卫会拒绝非回环地址：Python 探针日志 SHA-256 `E821FCD9BC16E529279EB7EEDBA03A971110BBA3A94C0F3EAB9722F3E061150F`，Node 探针日志 SHA-256 `04C8654D803514745B5AB3448BC1F42728A37E9AF461A639D52F342CB09371D4`。

run-02 / run-03 的路径错误尝试和日志被保留；它们是运行器路径/副本设置问题，不计作产品回归结果，也未覆盖 run-04 收据。

## 当前工作树与回归快照不一致

我将只读 `E:\lumo-trade` 源码复制到 `working\c6v3\checkout` 后复测，未在生产目录写入。按本次 686 个被测源码、测试和夹具路径对照授权开发树 `working`：**387 同哈希、138 不同、161 缺失**。其中 120 个 C6 专属路径只有 **6 同哈希、7 不同、107 缺失**。逐文件预期/实际哈希在 [C6_WORKING_TREE_RECONCILIATION_20261104.json](C6_WORKING_TREE_RECONCILIATION_20261104.json)，SHA-256 `4DC520584E8560D2F67CB754CDB48BA3155AE178A3AE1392D0482E5C989631F3`。

关键缺失包括 `webui/services/c6_candidate_snapshot_service.py`、`webui/services/c6_daily_evidence_resolver.py`、`webui/templates/c6_research.html`、`research/c6_daily_input_admission.py`、`research/c6_f4_confirmatory_statistics.py`、`research/c6_f5_archive_evaluator.py` 和多数冻结 C6 测试。`robyn_app.py`、`data_store/schema.py` 等集成依赖也有版本差异。**因此不能把本次 288/22 通过写成当前 `working` 树已通过，也不能把生产差异文件整批覆盖到 `working`。** 下一步应以 C6 任务卡逐文件建立最小移植清单；先加缺失的 C6 文件，再逐个审查冲突文件及调用契约，最后在 `working` 本身重跑冻结集。

## F1–F5 验收矩阵

| 门 | 已有证据 | 未通过 / 仍需证据 | 状态 |
|---|---|---|---|
| F1 候选快照与完整分母 | 不可变快照、命中/排除/未评估分母、账户隔离合同与合成 UI/API 测试通过。 | 当前 `working` 缺 C6 快照/认证关键模块；需在实际目标树验证可信调用方、实际账户会话和权威全市场 PIT 候选全集。 | **部分完成** |
| F2 日预测合同/API/UI | 版本/锚点/期限合同和 fail-closed 行为有测试；缺可信 resolver 时正式预测返回 503、不归档。 | 当前 `working` 缺相关模块；真实准入日线输入和实际会话的调用链尚未验收。不得将结构适配或预览当成正式预测。 | **部分完成** |
| F3 来源/PIT/运行证据 | Qlib R03 烟测和公开样本解析/完整性合同有通过记录；本次 C6 回归通过。 | 尚无可接受的 PIT 数据包及完整点时股票池、停复牌/退市、公司行动/复权、交易日历、发布时间与接收/知识时间证据。按用户此前指示，可把“官方授权”作为业务前提；这不补齐上述数据完整性和时间语义证据。 | **not_accepted** |
| F4 前瞻效果 | 预注册、成熟标签、完整分母和 `not_confirmed` 合同有测试。 | 符合冻结口径的同期不可变 Lumo 预测快照与成熟标签配对数为 N=0；需要从可信链路开始积累 **252 个交易所交易日**。历史回放/Qlib 输出不能替代。 | **not_confirmed** |
| F5 历史研究页/归档 | 合成身份、只读归档、API/页面与失败关闭有集成测试；无 resolver 时返回 503 是预期行为。 | 当前 `working` 缺归档评估器和页面；尚无实际部署环境中的用户会话、可信数据 resolver 与整页账户操作验收证据。 | **部分完成** |

以上状态与只读项目中的最新结果报告一致：`E:\lumo-trade\docs\research\c6\C6_RESULTS_AND_ACCEPTANCE_GAPS_20261104.md`（SHA-256 `DE86B34B4F78D7C1DC7CBB356813A570A4E9BA98618D72070E53B4FAC9073208`）、实施计划 `C6_FIVE_REMAINING_REQUIREMENTS_IMPLEMENTATION_PLAN_20261103.md`（`72C4EFFC19B4F5C0019B5452BDF2D440FAB4BC1680ECF025E6554C13E2428F8D`）和跨阶段回归 `C6_CURRENT_CROSS_PHASE_REGRESSION_20261104.md`（`EC0EC93FF19CEE350019423E00B988AB04F6F88C916F42AB0E1A3E7791601C14`）。这些是只读依据，不代表 `working` 分支已经同步。

## 收口顺序与解除条件

1. **先统一被验收源码基线**：依据 C6 任务卡列出 F1–F5 必需文件；仅向 `working` 添加确认缺失的 C6 文件，对已有冲突逐个做 diff/接口审查，不能覆盖其他已存在实现。产出完整前后哈希与移植记录。
2. **在 `working` 上重跑冻结回归**：同一 Python 36 文件与 Node 3 文件；要求 288 passed、0 skipped、10 subtests、22/22 scenarios，且源码前后哈希不变。再做相关 F1–F5 隔离集成回归。
3. **F1/F2/F5 实际会话验收**：在非生产隔离环境，用实际测试账号会话和可信 resolver 完成候选查询、归档、预测请求及历史归档读取；保留脱敏请求/响应、完整分母、身份隔离和内容哈希。当前离线合成测试不能替代这一门。
4. **F3 数据准入**：锁定来源/字段/价格调整语义与截止时间；提供逐日期完整覆盖、点时股票池成员与变更、停复牌/退市、公司行动、交易所日历和可追溯时间戳。授权按用户声明作为前提记录；不把授权声明当作 PIT 完整性证据。
5. **F4 前瞻确认**：在 F1–F3 的真实准入合同通过后，启动不可变的同期预测/输入归档并逐交易日记录成熟标签。达到 252 个有效交易日且符合冻结完整分母与预注册标准后，才出效果结论；不得用回放填补等待期。
6. **最终签收**：F1–F5 均按任务卡有源码版本、原始日志/分母/哈希和运行证据；`not_confirmed` 不得提升为通过。全量工程测试通过也不能单独证明预测有效。

### 需要用户/环境提供的条件

- 一个明确指向本次验收目标的隔离 `working` 版本；当前路径与被测快照有 299/686 个文件不同或缺失。若项目确认 `working` 是验收目标，我将按第 1 步逐项最小移植，不覆盖现有文件。
- F1/F2/F5 需要可供本机访问的非生产测试会话/账户及可信 resolver 配置。不要在聊天中粘贴密码、私钥或 token；可由用户在隔离环境登录后提供可复查的脱敏运行记录。
- F3 需要前述 PIT 数据字段和完整时间线样本；官方授权按用户声明处理，但股票池、公司行动、交易日历与时间戳缺失时仍不能通过。
- F4 需要真实链路开始每日不可变归档并持续积累 252 个交易所交易日；这是实际时间门，无法通过一次性命令缩短。

本报告仅存于隔离开发树；没有改动生产项目或其报告。
