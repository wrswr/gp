# P1 阶段 A：基线冻结与安全门检查

日期：2026-10-27（Asia/Shanghai）  
状态：**baseline_ready；阶段 A 完成**  
范围：仅检查任务卡、冻结文件哈希、保存 before 快照、检查测试进程和 runner guard。没有修改业务源码；没有运行 pytest。

## 读取与范围核对

已阅读：
- `docs/implementation/INTEGRATION_P1_TASK_CARD_20261027.md`（冻结哈希见下表）
- `docs/research/LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md`（冻结哈希见下表）

按任务卡第 6 节，本阶段只冻结 P1 实现前基线；P2—P9 不在此阶段范围内。任务卡第 4 节把测试、临时目录和本报告指定给组领导。本报告和基线产物只写入这些独占路径。

注意：任务卡在最初阅读后、实际哈希冻结前发生过更新（从原始文件哈希 `4EB27078…` 变为冻结版 `49FCBF42…`）。我重新读取了更新后的完整任务卡，并以冻结时的文件内容为准；冻结后再次校验所有清单文件均未变化。

## 基线文件

| 相对路径 | SHA256 | 字节数 |
|---|---|---:|
| `webui\services\kline_service.py` | `4F981711BFAA243048CCA551C91DF4454E20839F69A2320C8F99434D8A684103` | 83112 |
| `data_store\ohlcv_fetch.py` | `F0DB77A70B28488D39F20B0083586655321A02BEF650782B20576DA318B8261C` | 48282 |
| `webui\core.py` | `EF3AEEBAECA4E0EBC6D736D776416A9CF40DBC4A9561E3A8FD1B292AA6A82805` | 298927 |
| `webui\robyn_app.py` | `BD8933E278557BFC05E32507507E0AF6D54696271D3C543061870493757D864E` | 98152 |
| `analysis\decision_framework.py` | `3194D9A53C37D8A629727DEDE866EB68BA20182778145128664C4F243A38AD02` | 16630 |
| `webui\services\intraday_prediction_service.py` | `A232F13D2D144B0E3F37850510B3BCA0B3C894F0A8296A9BECB2D632C5DB7150` | 51873 |
| `analysis\intraday_calibrated_model.py` | `AEF80776279472FC82A037B77FA9A80DBE6AA57E1630F82B883AA2101B4F8EB0` | 14298 |
| `docs\implementation\INTEGRATION_P1_TASK_CARD_20261027.md` | `49FCBF42E25B56027021AB797A44AC81AEDBB776DD4778BC062A46744D9E0960` | 11604 |
| `docs\research\LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md` | `5E5A9EFFE3AE1B50E5956F7EAE629662C5A75DC107491AED0277F5CC840D65B6` | 25679 |
| `tests\conftest.py` | `8EE4209B6B99BB6908BB2A83B18A0783DA043031C4C6463E506F594AC9AEA422` | 1372 |
| `lab_tmp\w0core\w0_acceptance_guard.py` | `D7C5FE7CD33CE93BB141EA66D9F95634493955D98262CDB2EE17506612158EA7` | 7924 |

`webui/services/kline_service.py` 的 before 副本：
- 文件：`lab_tmp/p1_integration_20261027/before/kline_service.py`
- SHA256：`4F981711BFAA243048CCA551C91DF4454E20839F69A2320C8F99434D8A684103`
- 与冻结源文件哈希一致：是

机器可读哈希清单：`lab_tmp/p1_integration_20261027/BASELINE_SHA256.csv`。快照哈希：`lab_tmp/p1_integration_20261027/BEFORE_SHA256.csv`。

## 并发与变更状态

冻结前、冻结后均按进程命令行扫描 `pytest / unittest / nose / p1_integration_20261027`，未发现活动测试 runner。测试文件 `tests/test_quant_input_contract.py` 冻结时不存在，本阶段没有创建它，也没有运行基线测试。

此隔离候选目录没有 Git 元数据，因此无法使用 `git status` 判定进入本阶段前是否有其他历史未提交修改；我没有回滚或覆盖任何既有业务改动。本阶段新增且已保存的只有 `lab_tmp/p1_integration_20261027/` 下哈希清单和 before 副本，以及本报告；没有本阶段尚未保存的改动。当前未观察到测试进程。

## Runner/隔离 guard 审查与是否运行

未运行安全基线，原因是现有 `lab_tmp/w0core/w0_acceptance_guard.py` 静态检查不满足任务卡“收集前拦截网络和受保护路径写入并输出实际统计”的要求：

1. 第 24 行声明 `class Guard`，其 `pytest_configure`、`pytest_sessionfinish` 等 hook 是实例方法；模块中没有发现 `pytest_plugins` 声明、插件实例注册或模块级 hook。仅用 `-p w0_acceptance_guard` 导入该模块并不能自动注册这个类的实例，所以不能据此证明 guard 实际启动。
2. 即使实例被注册，guard 只尝试约束部分 socket/urllib、`subprocess.Popen` 与 SQLite 连接；没有对文件写入做受保护路径阻断，也未覆盖所有子进程创建入口。
3. 本阶段没有测试运行日志或 guard 计数，因此网络、受保护文件写入、SQLite 逃逸、子进程尝试均为**未验证**，不报告为 0。

这是按任务卡“guard 缺失/失效先修 runner，不用无保护测试顶替”的要求选择静态冻结。旧的 W0 全量 233 项结果不作为 P1 基线。没有使用真实行情、供应商、模型、网络或生产数据库。

## 阶段结论

**baseline_ready**：业务源码冻结哈希与 `kline_service.py` before 副本已保存，活动测试 runner 数量为 0。处理版和新合同测试尚未启动。下一步需先由主管确认阶段 A，并安排 runner owner 修复/审查完整 guard；本报告不授权运行处理版，也不代表 P1 工程验收通过。

## 阶段 B：测试/runner 冻结（2026-10-27）

主管确认阶段 A，并授权组长在冻结测试后进行隔离旧基线与处理版串行验收。只编辑独占测试文件和 `lab_tmp/p1_integration_20261027/`；没有改业务源码。处理版运行前重新核对的源码 SHA256 与工人1实施报告一致。

### 冻结输入

机器可读清单：`lab_tmp/p1_integration_20261027/FROZEN_TEST_MANIFEST.txt`。测试文件 `tests/test_quant_input_contract.py` SHA256=`28316A0B112EF1243E3BFA1CF7E71739A2AD7EBB2413B89C10C42E7FA1F2F834`；23个测试函数，其中C09参数化为两个节点，pytest收集预期24项。任务卡 SHA256=`86A3120110E085127EF0E86A2F9F5CF95ED5C5864E2D9144AD1902E1DDF2DAF4`。静态AST解析通过；这不是pytest收集结果。

当前实现稿（基线对比后仍需以运行前再次采样为准）：

| 文件 | SHA256 |
|---|---|
| `analysis/quant_contracts.py` | `D4DD6BDE89B6C5F97C874FCCB1F2F93CB6975552336F09A64FAAF4D97B15B698` |
| `webui/services/kline_service.py` | `6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B` |

### 已补齐的验收断言

- C09/C14：加入可信时间线为假、覆盖状态unknown、request_at缺失/无时区的当前研判反例；再以完整门全真的正向控制例确认“unknown不放行”。
- C12/C18：分别断言相同重复、冲突重复、乱序计数；坏行按行只扣一次有效数，同时保留行原因计数；缺失records字段使用unknown分母。
- C13：覆盖量额值为None、键完全缺失、全零，验证可选数据不被伪造且不扣OHLC有效行。
- C15：真实调用`get_payload`动态触达Sina/efinance新鲜、两源缓存、展示本地回退、Sina错误、权限阻断、普通miss，以及current_review的时间线/能力/授权阻断、两源成功、两源无数据与过期缓存等路径。current_review本地回退在当前源码顺序下不可达：在线无记录时先返回失败；报告为静态调用路径结论，没有冒称动态覆盖。
- C17：移除“缺合同则跳过”的条件断言；以冻结的2026-10-27日期驱动日K报价叠加用例。

### 安全守卫证据与运行计划

守卫 `p1_acceptance_guard.py` SHA256=`B690B3136CBD9C059EF1310ADA3DC438AA49BAA7F5CF42624C0E5156DD06E1CF`；源覆盖插件 `p1_source_overlay.py` SHA256=`C49838B63EF95A7052DCF88CF4ECC78FC49C1F4BDFCD2129BFC0EBE989A822E4`。guard独立自检日志 `guard_selfcheck_3.log` SHA256=`3CC58A099348FF5A9C69AFCDDE21EB3D4D7BCB055722D26A3E74EE9D45D4E70F`；该自检各故意探针（网络、保护区外写入、SQLite逃逸、子进程）被阻断，故其计数为1是自检探测值，不能混同正式pytest的合格零尝试统计。guard限于Python audit/sqlite/subprocess事件调用面；不宣称能拦截恶意native/ctypes绕过。源覆盖插件将Windows版本识别改为读取Python原生系统版本API，避免pandas首次导入为探测系统版本调用`cmd /c ver`；此runner shim不改业务数据。

基线用相同冻结测试文件、同一串行pytest命令和同一guard，通过只读import overlay载入保存的真实before `kline_service.py`，并按基线事实将当时不存在的 `analysis.quant_contracts` 隐藏；不改候选业务源码。处理版不设置baseline环境开关，载入冻结实现稿。启用`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，只加载本次显式指定插件。两次分别保存日志，guard正式统计分开核对。runner排查中的非正式启动尝试另存`baseline_guard_startup_failure.log`与`runner_preflight_failures.md`，均未收集测试，不计入功能分母。初稿阶段尚无收集数；正式基线与处理版数据见下文“冻结用例执行结果”。

### 冻结用例执行结果（遇失败停止）

解释器：系统Python 3.11，pytest 9.1.1取自本机既有 `full-suite-venv/Lib/site-packages`；未安装依赖、未联网。正式命令两次相同：

```text
python.exe -B -m pytest tests/test_quant_input_contract.py -p no:cacheprovider -p p1_acceptance_guard -p p1_source_overlay --basetemp=<P1 lab>\pytest-tmp -q
```

基线通过 `P1_BASELINE_MODE=1` overlay读取保存的before服务文件并屏蔽原先不存在的合同模块；处理版移除该变量。测试SHA在两次均为 `28316A0B112EF1243E3BFA1CF7E71739A2AD7EBB2413B89C10C42E7FA1F2F834`，业务源码SHA与冻结清单一致。

| 运行 | 结果 | 耗时 | 证据 |
|---|---|---:|---|
| 旧基线 | 24项：1 passed、22 errors（合同模块基线缺失）、1 failed（旧服务payload无合同，预期差异）；pytest退出码1。不是收集失败。 | pytest 6.56秒；总调用8.50秒 | `baseline_frozen.log` |
| 处理版 | 24项：22 passed、2 failed；pytest退出码1。按主管要求停止，未跑相关K线回归。 | pytest 4.16秒；总调用6.10秒 | `processed_contract_pytest.log` |

两次正式守卫汇总均为：network_attempts=0、protected_write_attempts=0、sqlite_escape_attempts=0、child_process_attempts=0；仅磁盘SQLite路径是P1 lab内的 `data/lumo_data.sqlite`。guard自检的故意尝试数不计入正式测试。

处理版失败项：

1. `test_c09_existing_rights_and_timeline_blocks_are_preserved`，`tests/test_quant_input_contract.py:211`：输入明确包含`gap_status="blocked_source_rights"`，输出reason_codes没有该观察到的门状态；合同只给泛化`source_policy_blocked_reason_unspecified`。这条断言要求保留现存payload已经提供的门信息，并不要求推测401/403。最小业务修正建议由唯一源码写者确认：合同增加观察到的稳定`gap_status`字段或reason映射；没有明确输入时仍不猜拒绝原因。
2. `test_c17_daily_quote_overlay_is_hashed_as_returned_bars_not_quote_metadata`，`tests/test_quant_input_contract.py:525`：测试只注入`source_policy=True`，但项目W0硬门仍拒绝行情读取，因此records为空，未走报价叠加。最小测试夹具修正：仅在此隔离用例中monkeypatch `data_store.kline_range_contract.w0_source_policy`为true，然后检查overlay后的哈希；不改业务门槛。按冻结规则尚未改测试文件，等待主管确认该测试修正后重冻结测试hash并重跑成对基线/处理版。

P1目前未通过。当前只报告工程测试结果，预测/收益准确率仍为N=0。本节未授权进入P2。

V2 runner guard path normalization: `tests/test_kline_service.py` baseline attempt initially aborted because Python reported the lab basetemp as a Windows extended-length path (`\\?\E:\...`) and guard containment compared it incorrectly. It produced 54 false protected-write detections during pytest basetemp cleanup, no network/process/SQLite escape, and no accepted regression result. Guard now strips only `\\?\` from drive-letter paths before resolving and checking containment; outside paths remain denied. Its rerun selfcheck passed all four denial probes (network, protected write, SQLite escape, child process), log `guard_selfcheck_4.log`. Tests and business source hashes are unchanged; pair results are being rerun under the corrected frozen guard hash recorded in `FROZEN_TEST_MANIFEST_V2_GUARD_FIX.txt`.

## V2 最终配对执行结果

按主管裁决，仅在C17报价叠加测试中加入 `w0_source_policy=True` mock；保留所有原有断言，函数数仍23、pytest节点24。测试文件SHA256=`A980AEDCF8C4C17D06EED1805F0CBDD21DA77CA7DBC800098E292EE88B1BD030`。本轮业务源码SHA256：`analysis/quant_contracts.py`=`2E993552F7587EEE1EAB80150ED45E2C5492147C281DEDC3574F2783D020E76C`；`webui/services/kline_service.py`=`6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B`。runner guard SHA256=`C4859304A69839187C968727B9F79095C5BCD491957625AEE88D773F28043DD6`；source overlay SHA256=`C49838B63EF95A7052DCF88CF4ECC78FC49C1F4BDFCD2129BFC0EBE989A822E4`。

解释器为 `C:\Users\Admin123\AppData\Local\Programs\Python\Python311\python.exe`，pytest 9.1.1来自机器现有 full-suite site-packages。两组基线/处理运行均使用同一pytest命令：

```text
python.exe -B -m pytest <test-file> -p no:cacheprovider -p p1_acceptance_guard -p p1_source_overlay --basetemp=<P1 lab>\pytest-tmp -q
```

环境固定 `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`、`PYTHONNOUSERSITE=1`、`PYTHONDONTWRITEBYTECODE=1`、空 `TUSHARE_TOKEN`，单进程串行；基线仅额外设 `P1_BASELINE_MODE=1`，从保存的before源码运行，并屏蔽改动前不存在的合同模块。

| 套件 | 改动前基线 | 处理版 | 正式守卫统计 |
|---|---|---|---|
| `tests/test_quant_input_contract.py` | 24项：1 passed、22 errors（基线缺少合同模块）、1 failed（旧服务不附合同）；退出码1，总耗时8.53秒 | 24 passed；退出码0，总耗时3.88秒（pytest内部2.49秒） | 两次network/protected_write/sqlite_escape/child_process均0；处理版SQLite仅P1 lab内1条文件 |
| `tests/test_kline_service.py` | 27 passed；退出码0，总耗时8.65秒（pytest内部6.73秒） | 27 passed；退出码0，总耗时8.34秒（pytest内部6.43秒） | 两次四类违规尝试均0；SQLite仅写入P1 lab内各测试自己的`kline-observations.sqlite` |

正式日志：`baseline_v2_guardfixed.log`、`processed_v2_guardfixed.log`、`baseline_kline_regression_guardfixed.log`、`processed_kline_regression_guardfixed.log`。守卫自检 `guard_selfcheck_4.log` SHA256=`3CC58A099348FF5A9C69AFCDDE21EB3D4D7BCB055722D26A3E74EE9D45D4E70F`，四类故意探针均被拦截。先前扩展路径误报日志 `baseline_kline_regression_v2.log` 保留为runner诊断，不计入功能分母；修复后正式成对结果见上表。

本阶段P1测试和K线回归门均通过；未运行其他套件、未跑服务/真实供应商/回测。仍需主管核验工人审查闭环及日志后决定台账是否标记ACCEPTED；在此之前P2不启动，也不宣称预测准确率。
