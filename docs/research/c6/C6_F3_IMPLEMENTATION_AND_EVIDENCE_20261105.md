# C6 F3 当前工作树实现与测试证据 — 2026-11-05

## 结论与边界

当前工作树 F3 本地准入合同、合成预检、隔离 runner 和 Linux/Docker 参数策略目标集 **50 passed、0 failed、0 skipped、3 subtests passed**。本轮修正了一个 Windows 上错误拒绝纯策略单测的 helper 条件。该结果只证明列出的本地工程用例通过；**F3 真实数据准入仍 `not_accepted`，C6 整体验收仍未通过**。

目标数据合同包含来源/许可证据、完整历史 PIT 股票池分母、停复牌与退市、公司行动和复权定义、交易日历、事件/接收/特征可用时间、冻结输入清单和完整性哈希。当前没有满足这些条件的可审计真实数据包。用户对“官方授权已获”的声明作为业务前提记录，不能替代上述数据证据。没有接入真实来源，没有调用行情/模型，没有启动 Docker/Qlib 或常驻服务。

## 缺陷、最小修复与复测

`research/c6_f3_linux_docker_runner.py::_trusted_pin_stat_valid` 原先把 `hasattr(os, "getuid")` 放进了文件属性谓词。此 helper 接收 stat 结构并判断“root-owned 且模式为 0444”；Windows 没有 `os.getuid`，因此针对 `st_uid=0, st_mode=0o100444` 的纯策略断言返回 False。实际执行安全边界另由 `execute_approved_run` 的 `LINUX_HOST_REQUIRED` 检查保护；该 Linux 限制保留。

最小修复是从纯属性 helper 移除宿主平台能力判断，只检查 `st_uid` 和权限位；未改执行入口、签名/源锁、Docker 参数、数据合同或验收门槛。

## 当前树测试收据

执行命令：

```powershell
$env:PYTHONPATH="<working>\tests;<working>"
<working>\lab_tmp\ui-venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp <new-run>\temp --rootdir <working> `
  <working>\tests\test_c6_daily_input_admission.py `
  <working>\tests\test_c6_f3_synthetic_preflight.py `
  <working>\tests\test_c6_f3_synthetic_runner.py `
  <working>\tests\test_c6_f3_linux_docker_runner.py
```

最终 run：`c6v3/run-f3-20261105/current-tree-03/`

- 原始输出：`pytest-f3-targeted.log`，SHA-256 `0e2147e9a5ffbd35be92af0cc9590896722fa586c10eba84da46836493d44d6c`
- 计时收据：`timing.txt`，SHA-256 `b959fe22ac8b4f492d2a42d046ef89aa23c842db498078a14f901a35242b43ef`；进程 5.65 秒，pytest 2.22 秒，退出码 0。
- 结果：50 passed、0 failed、0 skipped、3 subtests passed；1 个已存在的 pytest/anyio deprecation warning。
- runner 修复前同一集合 run `current-tree-02`：49 passed、1 failed、3 subtests。失败日志 SHA-256 `843107ebce9029ace16ad39eb8dfe164cb925767e52254e24c972f96f073d616`，计时 SHA-256 `adcd4333c8ac8fb13cf8dc60d5967389c00c83d50ef5a9dbc968f047000a8f77`。失败断言 `test_trust_pin_is_root_owned_read_only_and_readable_by_non_root_runner` 复现了上述平台耦合；原日志保留。
- 初次启动 run `current-tree-01` 因裸测试模块导入未配置 `tests` 搜索路径，收集失败、0 项执行；日志 SHA-256 `48d675d5f8b1ee72d624219355238e66c1ffdf7e2b3a4a283f928d6e061ed8dd`，计时 SHA-256 `6c9dacd26de8afeb2dc40a6dc743ec78c150a4dd72ae857519de1f2a0e045916`。随后按导入契约设置 `PYTHONPATH` 重跑，未改测试文件。

该集合未启动 Docker；`test_windows_never_calls_docker` 断言在 Windows 平台入口先拒绝，调用次数为 0。Docker/Qlib 容器 smoke 与本地模型实际推理不属于本次测试结果。

## 本轮源码/测试 SHA-256

| 文件 | SHA-256 |
|---|---|
| `research/c6_daily_input_admission.py` | `80d57773629991df54de694709e365523cc833dc45b276f4ea157805a1a7279a` |
| `research/c6_f3_synthetic_preflight.py` | `281ccdc5bf5fbf6895a76deedccc40c1f53fbde061aaff95d8090813144edb3f` |
| `research/c6_f3_synthetic_runner.py` | `27f9994b42d2731c5092eacb03ab4247821349df78e9e26421a917e96fc68dcb` |
| `research/c6_f3_linux_docker_runner.py` | `6894fe42d05f79a8d9567d39be62a3f7a3deddb6896c52127a95edb1b43c9cae` |
| `research/c6_f3_container_entrypoint.py` | `de20ab34da807d76598a63eb7f1f4b6d7eef61f9688b3c51eceec7207ee9f3dd` |
| `research/c6_f3_synthetic_fixture.py` | `58feb9b7ad314c758cd1a670b1bd63925911574d0165621b042fd3bbc34a592b` |
| `research/c6_prospective_forecast_contract.py` | `706433b005f21a552fc3d9e214a0cd1d281c67219055f6840e871e7c7af0a17c` |
| `research/Dockerfile.c6-f3-synthetic` | `c114c77a3bbaf35de771014746543e4a5d6cda6ad93fe31bb4530816c8cf8d90` |
| `research/requirements-qlib.lock` | `61e1152b2849f6a746e837312f9682fe5a911737c6c10d8ca01a8b8c157ce850` |
| `tests/test_c6_daily_input_admission.py` | `fc7d661cb75941f7aa7d1745999560b730b8e1c9f3d86d7afbe183b2961c174b` |
| `tests/test_c6_f3_synthetic_preflight.py` | `47508ba6d700f4d711ab554ccd0394fd0577bfef203a601802d21eac1467473a` |
| `tests/test_c6_f3_synthetic_runner.py` | `21188d54aac7e72bf228b7e4517869c1c64b849e8d1a6ccfb0dc622c6a3ddb0d` |
| `tests/test_c6_f3_linux_docker_runner.py` | `d3d8702c2427f0d2f838eda7b94dc0586bb468bcdfbe6bb6c0d324e2c0654002` |

机器可读清单：`C6_F3_EVIDENCE_MANIFEST_20261105.json`。最终 F3 结论：本地合成合同/运行器测试通过；真实数据来源、PIT 完整性与时间线证据未提供，因此仍不准入。
