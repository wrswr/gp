# R5 最新复核补充：终态语义修正与启动失败闭环

更新：2026-10-22 15:59（北京时间）。本段覆盖本文更早的 R5 状态，特别是 15:54 记录的“5 组通过”与旧终态语义；详细信息以 R5 集成报告的最新修订节为准。

## 修正与验收

- 正常落账终态从 run_complete 改为 decision_complete。decision_complete 只说明决策结果记录完整，不代表整个后台 job 成功；JSONL 记录 decision_outcome_status=complete、background_job_status=not_claimed_by_decision_ledger。helper 仍将旧 run_complete 识别为历史终态，避免重复关闭。
- JOB_SERVICE.start 在预冻结后抛异常时，新增 append_r5_job_start_failed，向原 run 追加 run_failed，run_status=job_start_failed 与 failure_reason，保留 roster 及完整决策分母；该路径对原始启动异常非致命，之后仍重抛原异常。
- 合成验证新增：decision_complete 语义断言；job-start failure 终态断言、roster 12/12 与 individual analysis expected/observed 12/0、未伪造评分状态。
- Python 3.11 静态编译通过 3 个目标文件。唯一一次定向验收命令 exit 0，6 组 synthetic cases passed，墙钟 0.575962 秒。stdout/stderr/manifest 独立保存在 E:\lumo-trade-lab-20261022\lab_tmp\results\r5_terminal_semantics_20261022_155827_249。
- 最新验收前后 hash：core c92e69571842e137fef28a980cba5f9d730f00feb909bda850811790c07dbc7f；helper 4c3abad4a82ccfd0176afdd25c834adb6e064420a7e8564043d41c788d89b0a0；verifier ba016cc7ad2c1e002d5b62a8602f84aa7c5634d1d28d96ecc0fa5a73a9d22aa0。
- 真实 JOB_SERVICE 不曾启动；服务层捕获代码是静态核对，失败事件由隔离 helper synthetic call 验证。市场来源 hash、available_at、全市场覆盖与预测效果仍未知。
- 测试窗口已释放给组领导，Branch1 继续等待；R6 未启动。

# R5 主管中期审查：最新执行记录与窗口释放

更新：2026-10-22 15:54（北京时间）。本段覆盖下方较早记录中的“尚未运行/窗口归一线1”等历史状态；后文只用于保留此前的阶段证据。

## 一线2本轮结论

- 接入路径：webui/core.py 在 start_stock_push_scan 中先调用 start_r5_run_ledger 写入 run_started 与 roster，再调用 JOB_SERVICE.start；完整结果形成后、保存与展示前追加 outcome。异常路径对仍 started 的 run 写 run_failed。相关行号见 multiday_ledger_integration_r5_2026-10-22.md。
- hash/time 修正：输入端只用 local_derived_roster_sha256 表示本地规范化候选清单；事后输出使用 decision_records_sha256。实现与 verifier 中没有 input_hash 或 roster_records_sha256 的混用。provider 原始 hash、source_first_available_at 未伪造，保持 null/unknown。
- 预运行冻结：合成脚本断言评分前文件含 run_started + 12 条 roster、无 decision；重复 run id 不覆盖。此处证明的是隔离 helper 的合成语义。实际 core 入口调用顺序静态可见，但没有启动真实 JOB_SERVICE。
- run_failed：合成 worker_failed 情景断言产生 run_failed、保留 12 条 roster 分母，并把未形成结果的输入标为 unknown/not_run。core.py 外层异常 handler 的调用为静态核对，未通过服务层异常注入验证。
- 非致命写失败：注入 append 异常后封装返回相同 result_df 对象。它验证 helper wrapper，不覆盖服务层保存结果之后发生的异常。
- 合成数据构造分母：roster 12，分析输入 12，有结果行 11、缺失 1；单样本状态数来自 fixture 逻辑推导。stdout 汇总 5 组 synthetic cases passed；详细逐状态计数没有持久化到 JSONL（测试 TemporaryDirectory 自动清理），故报告已明确标注为 fixture 派生值。
- 首次试跑在测试断言前因绝对路径执行导致 Python 找不到 lab_tmp 模块，退出码 1；失败 stdout/stderr/manifest 保留。修正隔离脚本的 sys.path 后，按主管要求做 PYTHONPATH 只读 import 预检（退出 0），再单进程运行一次合成验收，5 组通过、退出码 0、墙钟 0.499575 秒。两次 run 各自保存在不同目录；未覆盖旧日志。
- 隔离与资源：没有网络、生产数据库、真实行情、服务启动；TUSHARE_TOKEN 为空；验收后 Python 进程数为 0。成功运行目录为 E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_retry_20261022_155323_547。
- 不足：总体 R5 尚待组领导独立复核。provider 输入 hash/首次可得时间/全市场历史覆盖没有证据。helper outcome 写入后、后续结果保存若失败，完整 job 可能失败而 ledger 已 run_complete；端到端服务路径和此边界未合成注入验证。没有预测率或收益证据。

## 资源、命令和 hash

成功运行的单独 stdout、stderr、预检日志和 manifest 均在成功目录；manifest 记录完整绝对命令、时间、退出码及 hash。验收前后 webui/core.py 的 SHA-256 均为 ce288bfe4b4258d7558be599e6e65a25d6916b7c3f96d4af40194e3f57671250；helper 为 bc1426fb1b60998fc99228d53ae32458863a900138b134e80cfa277cd06403b0；成功验收时 verifier 为 a38fa7718b12bdd873c5e23f0b30ecbdb91a2d8abd3003a95ca7270c433b4d53。第一次失败运行使用的 verifier hash 另见失败 manifest，保留其差异。

测试窗口已于本轮通过后释放给组领导；R6 未启动，等待独立复核与主管决策。

---
# R5 主管中期审查：实现已有变化，验收尚未完成

审查时间：2026-10-22 15:43（北京时间）。范围为隔离副本的静态代码与已有测试日志；本次主管没有运行测试或访问生产库。此记录是 R5 纠偏增补，不增加完成轮数。

## 15:45 回收更新（以此处状态为准）

一线1正式报告已于 15:43:56 落盘。再次读取 stdout，内容已更新为 `4 passed in 2.16s`，使用现有 Python 3.12 runtime；报告记载单测试进程、外层墙钟 4.889 秒、CPU 3.203 秒、峰值工作集 85,950,464 字节，并明确测试窗口释放。A 项 ABI 阻塞因此已经解除，不再重复下发环境排错。

同一缺证合成样本在改前/改后均为诊断 1 行、Brier=0.24；改后独立确认性分母为 0。有证据合成正例确认性分母为 1。市场效果改善证据仍为 0，不能将合成夹具当真实市场样本。主管确认了日志中的 4 项通过和代码文件 hash；资源数字来自工人报告，尚未独立重跑。

B/C/D/E 仍为未决审查点；当前 4 项测试不包括可信正例重复 review 后的稳定性。故状态为“1 份工人测试报告已回收、1 份多日方案已回收；完整验收尚未通过”，组领导综合报告仍缺。正式报告中“目标映射/锚点/哈希核验”等描述也需逐条对应实际断言，不将字段形式验证写成已验证来源真实性。

注意：同名 pytest 日志被后一次运行覆盖。下面 A 节记录的是主管 15:40 前后实际读到的旧失败日志；最终成功日志应另存带运行编号的证据，失败/基线/处理组以后分别留存，不互相覆盖。

下一步仍为完成 R5：组领导按已释放的窗口协调一线2；一线1先准备针对 B/C 的修订和用例，只有再次得到明确测试窗口才能补测。不因新增报告提前计为 R6。

## 16:10 最终回收与阶段裁定（覆盖上段未完成状态）

一线1在独立目录 `lab_tmp/r5_intraday_admission_20261022_run02` 用当前代码重跑，manifest 记 `collected=9, passed=9, failed=0, exit_code=0, pytest=1.80s`，stdout 为 9 passed；hash 与被测代码文件一并存档。已补上重复 review 时 actual_bar 元数据保留和 receipt origin 分类/传递。报告明确真实供应方可得时间、可信源注册、真实 HTTP/适配器端到端尚未验。

一线2修正 helper 与 `webui/core.py` 调用链、事前 roster 分母、结果 hash 命名和 `decision_complete`/`run_failed` 状态；终态语义合成验证 6 组通过，exit 0、Python 3.11 单进程、墙钟 0.576s，manifest/stdout/stderr 均另存。真实 JOB_SERVICE 与市场行情未启动。

组领导已写综合报告 `r5_integrated_review_2026-10-22.md`。据独立报告、manifest 与日志，裁定 **R5/10 轮次交付完成（隔离合成工程验收层）**。之前 A/B/C/D 未决为彼时进度，随两支修订与定向验收已在隔离样例中闭环。仍有“真实数据接入/来源认证”外部限制：供应方首次可得语义证据缺失，可信源注册为空；全市场点时覆盖未知；没有新的市场预测表现或收益改善。故本轮的完成不代表预测合格、策略有效或允许发布。

## R6 主管方向决定

从 R6 开始转向“一个可反驳的五分钟特征假设，争取验证真实预测质量”。首选研究假设为开盘头 30 分钟的价格路径对之后短时方向概率有增量信息；先审计现有 OHLCV 能否按决策时间严格构造。若第一根目标样本/特征时钟语义无法证明，就以数据不可用为结论，不切换到另一个代理变量凑结果。研究方案要求见 `r6_intraday_single_candidate_prereg_2026-10-22.md`。

## 1. 当前交付与完成定义

- 一线1：journal/provenance 与独立回归测试已有代码；正式报告尚缺。已有 pytest 日志停在收集阶段，不能记通过或失败用例数。
- 一线2：已提交实际入口/有限池设计，且新增 `lab_tmp/multiday_decision_ledger_r5.py`。审查时 `webui/core.py` 未检出调用这个 helper 的代码，因此目前仅能确认 helper 草稿，不能确认真实路径已接入。
- 组领导：最新线程有读取资料/检查线程动作；综合验收文档尚缺。
- 三线程显示 active 只代表在执行状态。R5 完整验收仍为 0/3；既有 R1–R4 工作记录中的缺件仍保留。

R5 的完成标准：两条实际服务路径分别具备最小隔离补丁、冻结输入上的前后比较、可复算分母与失败/未知样例、明确运行命令和结果；再由组领导提交独立复核。仅文档、helper 或进程启动不算验收完成。

## 2. 新增证据与必须修正的验收条件

### A. 测试运行器与二进制扩展不匹配（阻塞）

已有日志 `lab_tmp/r5_intraday_admission_20261022/pytest_r5.stdout.log` 显示 Python 3.11，加载 `lab_tmp/python_packages_compat/numpy` 时缺 `_multiarray_umath`。实际包内扩展名为 `_multiarray_umath.cp312-win_amd64.pyd`。这是 Python ABI 不匹配的直接证据，不能解释为业务测试失败；收集阶段 1 error，用例没有进入执行。

解除动作：一线1核对已有解释器与配套依赖版本，选择兼容组合，移除错误 PYTHONPATH 拼接。不得用屏蔽 NumPy、伪造通过或反复同命令重试解决；如仅能执行纯函数测试，必须明确真实 journal 集成测试仍阻塞。沿用单测试窗口、全部 KRONOS 路径指向 lab 和临时 SQLite。

### B. 重复复核会丢失准入证据（静态确定缺陷，待复现）

`webui/services/intraday_forecast_journal.py:263` 优先复用已保存的 actual_bar；`:299` 保存该对象时只留下 OHLCV/日期/金额。新准入函数需要 `_data_source`、`_received_at`、`_bar_timestamp_convention` 等字段，保存路径却不保留它们。

因此，在首次合成正例可准入的情况下，第二次复核将缺少原始目标来源/收取时间/时间口径，可能由可准入变为排除。此结论来自路径追踪，尚未运行两次调用复现，不能写成已验证回归失败。

解除动作：一线1保留并冻结必要来源元数据，增加同一快照两次 review（包括第二次数据源空返回）的对照用例。断言观察分母、确认性分母、原因码和真实目标时刻稳定；不得以本次时间补写历史收取时间。源修订另行留痕，不能默默覆盖原证据。

### C. 仅修改 save_snapshot 还未处理真实上游收取时间

`intraday_prediction_service.py:47` 的 `_received` 及 `:284` 仍存在 fallback 路径；`:349` 附近向 save_snapshot 传入 received_text。仅在 save_snapshot 处理 None 不足以证明服务原本未知的 received_at 始终保留未知。

新门控使用 received_at 与 as_of 严格大小关系来识别部分填充，但相等也可能由秒级精度或合法同时刻造成。时间相等不是来源伪造的充分证据。

解除动作：明确 receipt 来源状态（原始已记录、当前采集事件、本地 fallback、未知），先走真实调用路径验证；未知历史不补猜。需要修改 prediction_service 时由组领导明确文件所有权，限定为来源元数据传递，不改模型、概率或阈值。无法在 R5 完成时应列为未闭环项，而不是宣称问题已全部解决。

### D. 台账输入 hash 与输出 hash 混名，完成阶段不能冒充事前冻结

`lab_tmp/multiday_decision_ledger_r5.py:228` 的逐证券 roster_records_sha256 来自 params；`:234` 用包含 recorded_at 的 decision_rows 计算 input_hash，`:262/:294` 又把它写成同名 roster_records_sha256。不同对象和时点的 hash 混名，不能据此重算冻结输入的一致性。

同 helper 在全部决策生成后把 run_started、decisions、run_complete 一起追加。该记录结构不是事前冻结，也不能覆盖评分前失败的运行。审查时 helper 尚未接入，因此这是待修设计/实现问题，不是生产故障。

解除动作：一线2将规范化输入/成员 hash 与输出记录 hash 明确分开；事前 roster/run 事件与事后结果事件区分并接入真实路径。若只能在末尾追加，应准确命名为事后审计并列出未覆盖的失败分母，不可表述为不可变事前快照。增加无结果、异常、重复运行、Top10 截断的合成验收。代码 hash 在每个 run 计算一次并复用，避免每证券重读大文件。

### E. 展示消费仍以诊断值为主（集成限制）

`webui/templates/stock_analysis_home.html:2799` 仍直接消费 summary 的诊断指标；`:2831` 附近渲染 data.note，故不能说完全没有提示。当前 UI 未独立呈现 confirmatory 分母/排除原因，新的后端字段并不等于已完成展示口径同步。

此项先由组领导列为集成范围与下一阶段候选，不扩散当前文件所有权。完成后应让使用者看得清诊断与确认性指标，而不是通过更换标题包装成绩。

## 3. 综合判断

方向有价值：两条链路正从设计走向真实服务的可追溯记录，能够减少错误验收；但当前没有已通过的 R5 测试结果，也没有新的预测效果证据。空的可信来源注册表意味着现实来源暂未获确认性准入；合成正例仅验证机制，不能替代供应方时间语义/首次可得时间证据。

主管本阶段运行测试数为 0；仅进行文件/日志/线程只读核查并写本文及计划增补。已有测试日志报告 2.39 秒收集错误，完整命令、基线复现输出、资源和运行时长仍需一线1补齐。不能把这一错误运行当作有效前后比较。

## 4. 本轮纠偏与下一方向

1. 一线1继续持有首个测试窗口，优先解决 ABI 阻塞与重复复核证据丢失，完成已约定 R5 实际服务对照。
2. 一线2准备真实路径接入与 hash/事件语义修正；在组领导确认一线1退出且没有遗留测试后方可测试。
3. 组领导独立复核这些新增点，合并报告中的矛盾，收齐后向主管提供可验收结论；不新增模型、不扩大采集、不调阈值。
4. R5 未验收前不启动 R6，不把本次修订另算一轮。R5 收齐后，主管按残余缺口决定下一方向，优先端到端一致性及前瞻记录条件，再考虑未查看样本的效果比较。

生产改动：本次主管未触及。各方最终交付仍须以实际 diff 与路径记录证明隔离边界。


