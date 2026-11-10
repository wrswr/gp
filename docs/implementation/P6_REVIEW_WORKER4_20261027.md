# P6 Worker 4 独立复核：隔离、资源与登记

日期：2026-10-27（Asia/Shanghai）  
审查范围：离线隔离、资源限制与阻塞、依赖锁证据、故障策略、输出登记。  
方式：只读静态复核；未运行测试或 runner。

## 审查文件与 SHA-256

| 文件 | SHA-256 |
|---|---|
| `docs/implementation/P6_TASK_CARD_20261027.md`（冻结基卡） | `D992EDFCB89A4D8F33449F206DF14C2C84D8F29B56E8EDFEE5748309387223EC` |
| `docs/implementation/P6_TASK_CARD_REV2_20261027.md` | `A7143CB3ABD39913DCF63E0CDD48CB1B7E0DFD3703DA59722D922F63C8B137BC` |
| `docs/implementation/P6_TASK_CARD_REV3_20261027.md` | `CE0770D5FD11E62AE76C363CF4221C737B81565B54D9A9ED97A27753755FBFA3` |
| `docs/implementation/P6_TASK_CARD_REV4_20261027.md` | `0E58FB2F9BD2E8C1D616A3B9B21A96EF821CDC6906FC2EB8ABA6C81F819747C1` |
| `docs/implementation/P6_TASK_CARD_REV5_20261027.md` | `69B0B2C2036F44EF9575B3F2FE0E12B04B3E20E728CE2F640FC51E77035A20F2` |
| `docs/implementation/P6_TASK_CARD_REV6_20261027.md` | `09B324A3BE2B238CBAEE535B085A52258CCD2544606C4E90004CBF90A823FF28` |
| `research/qlib_adapter.py` | `945A2615600DE93E147C1B916452B36F31D81B57A28D345AEC275B8546C9B521` |
| `research/qlib_runner.py` | `AB854AA868AD62E1BA8B254692ACFB341FD282877A25E68743389285A0F5B31A` |
| `research/requirements-qlib.lock` | `1586670919065721C1E8F5509930B2CC819B5C946B7543CBDDFA7CAEBD00D52E` |

## 结论与发现

- **P0：无。**
- **P1：无未解决发现。** Rev 3 整日截面拒绝、Rev 4 按冻结成员 × `requested_dates` 补齐槽位、Rev 5 run ID 不可覆盖，以及 Rev 6 训练截止和 adapter 权威槽位状态均已落实在本轮复核的文件中。
- **P2：Qlib 训练/推理尚未实现。** Runner 在没有 Qlib 时返回 `DEPENDENCY_UNAVAILABLE`；即使检测到 Qlib，也保持 `MODEL_EXECUTION_NOT_IMPLEMENTED` 阻塞并无预测输出。该 blocker 写入 run record 的 `implementation_blockers` 与错误列表。资源硬限制同样明确为未强制、`blocked`。这符合 Rev 2/6 将本轮限定为隔离适配/预检脚手架的边界，但不能称 Qlib 模型已可运行或效果已确认。

## 复核要点

- **离线隔离：** 静态实现仅查本机 Qlib 模块/发行包元数据，不见网络访问、包安装、子进程或服务调用路径。输出路径经解析后限制在 `lab_tmp/p6_qlib_20261027` 下；runner 对写入目录、临时文件和失败日志再次检查路径。审查未执行 runner，结论限于静态代码检查。
- **资源与失败关闭：** 声明 2 线程、2 GiB RSS、120 秒，但 `enforced=False` 并报告未强制的项目；模型执行保持阻塞，不会把未受限运行伪装成成功。输入错误通过稳定错误码拒绝。无法写 run manifest 时抛出 `RUN_RECORD_WRITE_FAILED`，只尝试向固定 P6 lab 追加故障记录；lab 无法留痕时返回 `unable_to_persist`。重复 run ID 抛出 `RUN_ID_ALREADY_EXISTS`，不写同 ID 故障日志。
- **依赖锁：** 锁文件明确标记 `BLOCKED`，不声明猜测的版本或哈希；记录未发现 Qlib 安装元数据/本地 wheel 的证据，并遵守禁止联网和安装的冻结边界。由于本次不运行环境探测或测试，wheel cache 证据按锁文件及冻结卡记录审查，没有独立扫描本机缓存。
- **完整分母与排名：** 请求清单无效时报告 `denominator_status=unknown_manifest_invalid`，不伪造请求数。有效清单下按冻结股票池成员与全部请求日期建立槽位，缺行也产生 disposition；各状态互斥且代码校验总和等于请求数。adapter 对每个请求槽生成完整 `sample_dispositions`。Runner 校验这些 disposition 覆盖 manifest 的全部槽位且无重复/非法状态，再按日期和成员顺序登记，不从 Qlib 阻塞状态重推分类。排序日期若成员缺失、重复、状态不是 `available`、关键行情缺失或单位/复权不一致，则整日槽位分类为拒绝/缺失/清除状态，不保留部分排名；其他日期独立处理。
- **训练截止：** adapter 要求 `training_end` 位于 train 区间内；train 样本起点或标签结束日超过该值时保留在请求分母并分类为 `purged`，原因为 `training_cutoff_exceeded`，不进入候选训练槽。触及 confirmation 起点仍拒绝任务。
- **登记与不可覆盖：** Run record 登记输入哈希、任务/目标/期限、因子版本和哈希、依赖版本、资源状态、denominator summary、每槽 disposition、状态、实现 blocker 及空输出列表。run 目录使用独占创建保留唯一 ID；记录写入同目录独占临时文件并 `fsync`，通过不覆盖既有目标的硬链接原子发布。已存在的目录/manifest 返回 `RUN_ID_ALREADY_EXISTS`，不会覆盖既有记录。

本复核不验证运行时操作系统资源限制，也不验证 Qlib 模型训练/推理或预测效果。按冻结合同，工程状态最多为隔离适配/预检脚手架验收，`effect_status=not_confirmed`。
