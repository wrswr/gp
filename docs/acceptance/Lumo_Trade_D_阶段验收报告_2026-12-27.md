# Lumo Trade D 批阶段验收报告

**日期：** 2026-12-27（Asia/Shanghai）  
**代码基线：** `dev` / `d32b4791e4998fc7c99bb3e6b9cc22090d069332`  
**状态：** 离线工程回归通过；真实来源权限/数据与 Ego UI 验收未完成。此报告不代表整项目全量验收。

## 范围与保护边界

本批实现取数预算与空响应保护、真实本地回执核对、质押/减持结构化数据存储和隔离风险影子实验。未修改线上研判分数、权重、方向阈值、排雷准入、证据条数门槛或推荐行为；没有新增生产链路对影子结果的读取。

所有测试行、行情和响应夹具仅用于隔离合同测试，不是实际股票数据。没有生成生产样本，没有追补历史记录，没有启动研究计时，没有启动 Web 服务、Docker 或 Ego。

## 已实现

### 有界远程采集

- 默认同步 SDK 调用由可终止的独立进程执行，单次任务有绝对截止时间；进程并发上限为 4。超时时终止并回收子进程，未留下后台线程等待 SDK 返回。
- 默认总预算为 45 秒；Eastmoney 的**机构调研 `jgdy_stock`** 分页调用传递剩余时限，响应读取也受时限约束。响应体有大小上限，页数受限；页数变化、重复页、重复记录和中间空页按不完整处理，不会把无进展当完整空结果。该分页端点不是质押/减持端点。
- 一来源返回空结果后不重复请求同一空来源，转向已配置的下一个来源；合法的单代码空响应与未覆盖/无法证明完整的空响应仍有区别。
- 质押/减持的生产默认 SDK 路径走可终止子进程。测试注入客户端仅用于离线测试。

### 真实 QFQ 回执核对

影子 CLI 可把 bundle 声明的批次与当前账户 SQLite 不可变回执核对：代码身份、数据集/频率、拉取与持久化状态、payload hash、QFQ 合同和行数均需相符。测试回执写在临时 SQLite 中，只证明读取与拒绝错配的代码合同，不证明本机生产账户已有可用真实批次。

### 质押/减持结构化适配

- 新增不可变 observation/event 存储，区分已观测、部分、未验证、未覆盖和无权限等状态；无分页完整性凭据的空 SDK 响应保持 `unverified`，不写成“确认无事件”。重复相同内容幂等，冲突留拒绝结果。
- Tushare `pledge_detail` 和 `stk_holdertrade` 字段映射有官方接口文档依据：[质押明细字段](https://tushare.pro/document/2?doc_id=111)、[股东增减持字段](https://tushare.pro/document/2?doc_id=175)。`change_vol` 单位没有在本项目证据中确认，原数值保留为 `unverified`，未换算。对本机配置只检查了 credential 字段是否为空；字段为空，未打印任何令牌值。
- 当前项目登记中，这两个结构化 dataset 的书面授权状态仍是 `pending_written_evidence`。适配器在构造客户端或请求网络前检查权限，因此实际 Tushare 取数/入库路径**受阻**，不能宣称已有真实结构化数据。Tushare 公示的使用限制见[服务条款](https://tushare.pro/document/1?doc_id=405)；代码没有把个人开发配置自动解释成商业、训练或再分发权。

### 风险规则 shadow

`python -m analysis.d_batch_risk_shadow` 是独立离线入口，不在生产研判调用路径中。它要求带行 hash、来源批次和 QFQ 声明的 bundle；标签缺失不补值。影子变体现在按如下规则计数：

- 低价分析先要求其他现有门槛通过：低于 1.5 元拒绝；1.5 至 3 元之间，只有经验证的亏损或流动性不足才拒绝，否则仅记录警告；任一输入未知则不计为通过。
- 取消五条证据限制的变体仍要求其他门槛通过；证据数缺失或未验证时不计为通过。
- 相对水位线变体要求其他门槛通过，以及经验证的 60 日窗口、信号日截点、截点前观测时间和证据 hash。缺项记 unknown。
- 公告变体从实际文本中扫描风险词，只读发布且收到时间不晚于信号日、距信号日不超过 180 日的记录，并检查明确否定语境；不使用外部 `announcement_risk_180d` 布尔值替代文本判断。公告窗口覆盖声明/证据不完整时结果为 unknown。
- BH 多重校正家族固定为六因子。因子缺失保留 unknown；不会通过减少可见因子数量缩小校正分母。相关性筛选只在训练段执行。

这些是待研究的 shadow 规则，不是对当前生产策略的验证结论，也未计算真实收益或风险改善。

## 实际测试结果

| 检查 | 结果 | 证据边界 |
|---|---:|---|
| D 批相关离线回归：`tests/test_akshare_adapter.py tests/test_corporate_action_adapter.py tests/test_d_batch_risk_shadow.py tests/test_ohlcv_deadline_contract.py tests/test_ohlcv_source_coverage_contract.py tests/test_review_qfq_fallback.py tests/test_daily_market_data_service.py tests/test_security_identity_adapter.py tests/test_eod_market_data_adapter.py tests/test_eod_snapshot.py` | **124 passed, 1 skipped，24.77 秒** | 测试夹具、隔离 SQLite 和本机 loopback 慢响应服务器；非公网数据验证 |
| skip 原因 | **按设计跳过** | `test_ohlcv_source_coverage_contract.py` 中 baseline-only 缺陷刻画用例在修复 guard 生效后跳过；不算失败，也不算额外覆盖 |
| 子进程超时与并发定向测试 | **2 passed** | 超时进程终止/无孤儿；并发上限测试使用受控 `sleep` 目标 |
| 风险 shadow 定向测试 | **10 passed** | 含 BH 缺项、低价边界、其他 gate 拒绝、未知证据、60 日截点、公告否定/旧记录等夹具反例 |
| Python 内存语法编译 | **10 个文件通过** | 用 `compile()` 读源码校验，不写 `.pyc` |
| D shadow CLI `--help` | **通过** | 只验证入口可解析参数，不运行实验、不产出报告数据 |
| `git diff --check` | **无空白错误** | Git 另提示部分工作文件会在后续触碰时按配置转 CRLF |
| `compileall` | **未通过/未验证** | 写仓库 `__pycache__` 时遇到 `PermissionError`；因此没有把 compileall 记为通过，改用内存编译 |

初次运行一组旧的 OHLCV 测试时发现测试桩 patch 了已经不在实际调用链上的函数，导致 fallback 走到真实 BaoStock/Tushare 客户端。日志显示 BaoStock 登录失败、Tushare 客户端因权限配置拒绝；没有返回可用行。本次立即停止该路径，修正测试桩到当前实际调用点，之后 D 回归使用离线桩和本地 loopback；没有用那次失败请求写入任何行情或样本。此隔离缺陷已作为测试流程问题披露，不能据此声称真实源可用。

## 未完成和阻塞

1. **真实来源/权限：** D 批没有真实远程数据验收。质押/减持结构化路径因登记缺少对应书面权限证据而在客户端构造前阻断；减持数量单位仍未知。没有把未覆盖当作无事件。
2. **真实自选、身份和 QFQ：** 本批只在隔离数据库核验回执读取。尚未由当前用户账户的真实自选逐只核验证券身份、真实 QFQ 收据和覆盖率；没有生成预测样本。
3. **真实慢源/多源端到端：** 验证了受控阻塞/慢速 loopback 合同，没有对公网做故障注入，也没有验证各真实 provider 在当前网络下的时延、字段、日期、单位和覆盖。
4. **Ego UI：** 未操作页面、未启动服务。单股/批量/定时/手动路径、刷新恢复、失败原因展示和并发按钮行为均待用户从 Ego 实测。
5. **影子研究：** 没有真实完整样本 bundle，报告没有策略效果统计；实验结果不能用于调整线上规则。
6. **完整正式前瞻：** 未注册、未冻结正式候选池/基准/结算规则，45 个有效信号日没有开始；不能把 D shadow 或诊断记录算作正式研究。

## 本批文件范围

- 代码：`data_store/akshare_adapter.py`、`data_store/corporate_action_repo.py`、`data_store/tushare_corporate_action_adapter.py`、`analysis/d_batch_risk_shadow.py`。
- 测试：`tests/test_akshare_adapter.py`、`tests/test_corporate_action_adapter.py`、`tests/test_d_batch_risk_shadow.py`、`tests/test_ohlcv_deadline_contract.py`、`tests/test_ohlcv_source_coverage_contract.py`、`tests/test_eod_snapshot.py`。
- 本报告为新增独立 D 阶段记录，不覆盖 12/24 报告或 B/C 阶段报告。

**最终验收判断：** D 的离线工程合同通过；真实权限/数据与 Ego UI 阶段仍阻塞。请先由用户在 Ego 检查当前账户和真实自选池后，再逐项验收页面；只有合法可用的来源证据和实际持久化终态可读时，才可把相应条目改成真实数据通过。
