## 最新修订：终态语义与任务启动失败（2026-10-22 15:59 北京时间）

本节为最新状态，覆盖下方此前“5 组通过”的验收状态与原终态命名。此次修正后，正常决策台账终态名为 decision_complete，含义是决策记录完整落账；它明确不宣称后台任务整体成功。台账兼容识别历史 run_complete 文件，避免旧记录被重复追加。若完整决策落账后，结果文件保存、历史保存或 _update_job(finished) 再失败，decision_complete 仍只代表决策阶段已完整记录。

新增 JOB_SERVICE.start 异常路径：start_stock_push_scan 已写 run_started + roster 后，如 JOB_SERVICE.start 抛异常，core 调用 append_r5_job_start_failed，追加 run_failed、run_status=job_start_failed 和完整 roster 分母，再重新抛出原异常。若审计追加自身失败，只记录日志并保留原始启动异常。

最新定向验收：
- 命令：C:\Users\Admin123\AppData\Local\Programs\Python\Python311\python.exe -B E:\lumo-trade-lab-20261022\lab_tmp\verify_multiday_decision_ledger_r5.py
- 结果：exit 0；stdout 为 {"status": "passed", "synthetic_cases": 6, "scope": "lab_tmp only"}；stderr 空；墙钟 0.575962 秒；运行后 Python/pytest 进程数 0。
- manifest 与 stdout/stderr：E:\lumo-trade-lab-20261022\lab_tmp\results\r5_terminal_semantics_20261022_155827_249\
- 新增断言覆盖 decision_complete 不声明后台任务成功，以及模拟 JOB_SERVICE.start 失败时 roster expected/observed=12/12、个股分析 expected/observed=12/0、结果状态不伪造。
- 该 run 同时保留旧报告中的完整 roster/缺失一行、reject/unknown、Top10 标记、hash 命名、重复 run 防覆盖、worker_failed 分母与非致命 append 错误用例。实际测试仍是 helper 合成验收；core 中 JOB_SERVICE.start 捕获点经静态核对，未启动真实服务。
- 最新验收前后 hash 相同：webui/core.py c92e69571842e137fef28a980cba5f9d730f00feb909bda850811790c07dbc7f；helper 4c3abad4a82ccfd0176afdd25c834adb6e064420a7e8564043d41c788d89b0a0；verifier ba016cc7ad2c1e002d5b62a8602f84aa7c5634d1d28d96ecc0fa5a73a9d22aa0。
- 没有访问网络、生产数据库或真实行情，也未启动服务；TUSHARE_TOKEN 为空。先前启动路径失败记录和 5 组成功 run 均保留，未覆盖。
- 本次测试窗口已释放给组领导；R6 未启动。

# R5/10 多日决策台账：接入与合成验收记录

日期：2026-10-22（北京时间）  
状态：隔离副本中的接入路径静态复核通过；合成验收 5 组通过。未进行真实行情或生产服务验收。

## 范围与隔离

工作目录为 E:\lumo-trade-lab-20261022，LAB_ISOLATION.txt 标记的独立副本；scratch 和测试临时目录均位于 lab_tmp。未读取源生产目录，未访问生产数据库或网络，未启动服务，TUSHARE_TOKEN 为空。未修改 analysis/batch_processor.py、data_store/schema.py、盘中 journal/prediction/provenance 服务或共享测试夹具。R5 本线程的代码工作仅涉及 webui/core.py、lab_tmp/multiday_decision_ledger_r5.py、lab_tmp/verify_multiday_decision_ledger_r5.py；本报告与运行证据另存于隔离目录。

此副本没有 Git 元数据，完整版本 diff 不可用。LAB_BASELINE_SHA256.csv 中 webui/core.py 的复制基线 hash 为 397e707b7a60ae736525d01dc5338178f9abadd1fce4e1812ac3557151f839f3。R5 验收前后的 core.py hash 均为 ce288bfe4b4258d7558be599e6e65a25d6916b7c3f96d4af40194e3f57671250；helper hash 为 bc1426fb1b60998fc99228d53ae32458863a900138b134e80cfa277cd06403b0；合成验证脚本 hash 为 a38fa7718b12bdd873c5e23f0b30ecbdb91a2d8abd3003a95ca7270c433b4d53。完整运行命令和文件 hash 见下文 manifest。

## 实际入口与记录时序

1. webui/core.py 的 start_stock_push_scan 在 966 行起组装限定研究池和筛选元数据。987–1000 行调用 start_r5_run_ledger 写入 run_started、代码与 roster 记录；该调用位于 1007 行 JOB_SERVICE.start("stock_push_scan", ...) 之前。因此 worker 开始采集或评分前，helper 已尝试冻结当前本地候选 roster。
2. _run_batch_analysis_job 在完整个股结果、过滤和 admission 结论形成后，于 5215–5249 行尝试追加决策结果；这发生在 5259 行附近保存结果与 UI 展示构建之前。Top10 不作为台账分母，helper 只记录 display_rank / displayed_in_top10。
3. 外层异常路径在 5311–5325 行对仍处于 started 的 run 追加 run_failed；若写台账异常，任务保留原有错误返回，并记 audit append failure。正常结果追加失败时 append_r5_outcomes_nonfatal 返回相同 result_df 对象，避免审计故障替换原研判结果。
4. 隔离 helper 位于 lab_tmp/multiday_decision_ledger_r5.py。运行头与 roster 以独占创建方式写入，禁止同 run_id 覆盖；结果和单独的终态记录随后追加。local_derived_roster_sha256 只指本地规范化候选清单；decision_records_sha256 只指事后决策记录。provider_raw_source_hash、source_first_available_at 均保持 null，full_market_coverage 保持 unknown。

## 单样本合成场景与分母

成功验收脚本构造一个 12 证券的限定样本：12 条冻结 roster、12 条分析输入、11 条有结果行，1 条缺结果；代码 3 缺结果，代码 2 初筛拒绝但个股过滤通过，代码 4 个股过滤拒绝，代码 12 排名第 11。

运行中的断言确认：

- 评分开始前 roster 已写入：预运行头 1 条、roster 12 条、decision 0 条；完成后总决策行数为 12，预期/观察 roster 分母为 12/12。
- 初筛、个股过滤和 admission 状态分列；代码 2 的初筛拒绝没有被个股通过覆盖，代码 3 缺结果保留 unknown，代码 4 的个股拒绝保留。
- 第 11 名代码 12 保留在完整台账，且 displayed_in_top10=false。
- 来源 hash 和首次可得时间没有被编造，全市场覆盖仍为 unknown；事前本地 roster hash 和事后 decision hash 使用不同字段，且没有 roster_records_sha256 混名。
- worker_failed 合成路径保留 12 行冻结分母并产生 run_failed；没有结果的候选标为 unknown/not_run。
- 注入台账 append 异常时，封装函数返回原同一 result 对象且不改写它。
- 重复 run_id 被拒绝，原文件长度不变。

测试脚本按样例构造的预期状态数为：筛选状态 passed/rejected/unknown = 10/1/1；个股过滤状态 passed/rejected/unknown = 10/1/1；分析输入 expected/observed = 12/11；admission 达标/未达标/unknown = 10/1/1。脚本断言总 roster 分母和关键个体状态，但这些逐状态计数没有写入保留的 JSONL 结果，也没有全部逐项断言；它们是对合成 fixture 的代码推导值，不应误称为从外部行情重算的统计。测试的 TemporaryDirectory 位于 lab_tmp，运行结束时自动删除；保留的是日志与 manifest，而非临时 JSONL 台账。

## 运行记录

第一次一次性命令在导入阶段失败，未调用 ledger 函数或执行断言：Python 运行绝对路径脚本时 sys.path 缺实验室根目录，报 ModuleNotFoundError: No module named 'lab_tmp'。该尝试保留在：
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_20261022_155143_791\stdout.txt
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_20261022_155143_791\stderr.txt
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_20261022_155143_791\manifest.json
退出码 1，墙钟 0.678922 秒；stdout 为空，Python 进程结束。此为测试启动路径错误，不是业务用例失败。

修正隔离验证脚本，使其把 lab 根目录加入 sys.path。按组领导的新指示先做只读 import 预检：
    PYTHONPATH="E:\lumo-trade-lab-20261022" "C:\Users\Admin123\AppData\Local\Programs\Python\Python311\python.exe" -B -c "import lab_tmp.multiday_decision_ledger_r5 as m; print('IMPORT_OK', m.__name__)"
预检输出 IMPORT_OK lab_tmp.multiday_decision_ledger_r5，退出码 0，墙钟 0.464241 秒。

随后唯一一次合成验收命令：
    "C:\Users\Admin123\AppData\Local\Programs\Python\Python311\python.exe" -B "E:\lumo-trade-lab-20261022\lab_tmp\verify_multiday_decision_ledger_r5.py"
退出码 0，墙钟 0.499575 秒，stdout 为 {"status": "passed", "synthetic_cases": 5, "scope": "lab_tmp only"}，stderr 为空；运行后 Python/pytest 进程数为 0。完整 stdout/stderr、预检日志和 manifest：
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_retry_20261022_155323_547\stdout.txt
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_retry_20261022_155323_547\stderr.txt
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_retry_20261022_155323_547\preflight_stdout.txt
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_retry_20261022_155323_547\preflight_stderr.txt
- E:\lumo-trade-lab-20261022\lab_tmp\results\r5_synth_acceptance_retry_20261022_155323_547\manifest.json

## 限制与未决项

这证明 helper 在合成数据上的关键追加语义和一次隔离入口接入路径具备可运行性，不证明行情供应商数据语义、首次可得时间、完整沪深市场覆盖、历史点时股票池、真实筛选原因或预测效果。screen_state 只能表示当前候选 snapshot/显式输入的状态；排除原因未由上游逐证券持久化时仍是未知。provider 原始快照 hash、available_at 和全市场完整覆盖仍缺证据。

worker 的成功结果完成台账追加后，如果后续保存/历史服务再抛异常，终态记录已是 run_complete，外层失败路径不会改写已完成终态；因此 ledger run 状态与整个 job 的最终成功状态仍有一个后续异常边界，本次合成验收未覆盖。另，本次验收调用的是 helper，不是完整 Web 服务 / JOB_SERVICE 端到端路径。

结论：R5 本隔离工作项的“实际入口静态连接 + helper 合成验收”已完成；总体方案仍需组领导独立复核。市场预测效果验收为 0，且不可把本次合成状态称作市场准确率或全市场覆盖结论。R6 未启动。

