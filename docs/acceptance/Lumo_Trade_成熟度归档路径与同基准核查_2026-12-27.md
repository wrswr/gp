# Lumo Trade 成熟度归档路径与同基准核查

日期：2026-12-27（上海时间）  
基线：`d32b479`  
范围：只修复 EOD 成熟度任务的预测归档根目录，并只读核对已有 QFQ 配对数据。没有运行服务、Docker、Ego 或真实成熟度任务；没有写入运行库、预测快照或标签文件。

## 已完成

- `scripts/eod_collector_scheduler.py` 新增 `_daily_forecast_maturity_repository()`：在清空请求用户作用域后，使用项目唯一的 `results_dir()` 构造 `DailyForecastRepository`。EOD 调度将该单用户本地结果库显式传入 `mature_daily_forecast_labels`，并声明这是唯一的本地 scope。
- 原默认路径只从 `accounts.sqlite3` 读取注册账户，再查每个账户的 `data/`；真实的 `daily-forecast-v1` 在 `runtime/results/daily-forecast-v1`，因此没有被成熟度任务扫描。此次没有扫描或合并历史账户目录。
- 沿用现有不可变 EOD manifest 和成熟标签校验合同。原始未复权价格不匹配冻结 QFQ 输入时继续拒绝；没有更换锚点、混算 raw/QFQ 或新增结算公式。

## 定向回归

命令：

```powershell
.venv-intraday\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp='D:\电子书\服务器\pytest-tmp' tests/test_eod_scheduler_persistence.py::test_daily_forecast_maturity_repository_uses_canonical_shared_results_root tests/test_eod_scheduler_persistence.py::test_eod_completion_runs_forward_outcome_maturity_separately tests/test_daily_forecast_maturity.py tests/test_calendar_consumers_year_end.py::test_eod_maturity_blocks_before_close_or_exchange_holiday
```

结果：13 passed，9 subtests passed。`git diff --check` 对本批修改文件通过。路径测试证明即使调用处带有旧 `legacy` 请求上下文，调度器仍解析共享 `results_dir()`，不会路由到旧账户目录。

本地补丁文件 SHA-256：

- `scripts/eod_collector_scheduler.py`: `c782013206575a50e17e3f4855ad1ba822c93f038733752869db0ad6ef3d9087`
- `tests/test_eod_scheduler_persistence.py`: `67ff90999953510e7939187c29306981ca57f5e4fc9fabb787bafee21b5fc73c`

## 真实只读数据核对

使用 `runtime/data/lumo_data.sqlite` 的只读连接；下表按目标交易日、数据集 `ohlcv`、频率 `1d`、成功批次、QFQ known contract、相应 `front_adjusted_as_of_<target day>` 锚点、收盘后接收和同批目标日/前序日正价 OHLC 核验。`persist_status=raw_only` 只描述观测持久化状态，不作为价格复权模式判断。

| 目标日 | Baostock 批次 | Tencent 批次 | 同批前序日与目标日配对 | 身份结构核验 |
|---|---:|---:|---:|---|
| 2026-12-23 | 45 | 8 | 53/53 | 53/53 `verified_non_st`，代码/交易所匹配，身份响应摘要格式有效 |
| 2026-12-24 | 52 | 1 | 53/53 | 53/53 同上 |
| 2026-12-25 | 47 | 6 | 53/53 | 53/53 同上 |

601375 的 Tencent 批次 `a49cb51f-e2ac-4148-b244-d6d029c4c8c8` 有 known QFQ contract，basis 为 `front_adjusted_as_of_2026-12-25`。该批次同批 12-24 收盘 3.49、12-25 收盘 3.52；身份引用为 `601375.SH`、截至 20261225、`verified_non_st`，具有 64 位响应摘要。结构上存在可复核的同批价格比值输入，但这**不是已授权或已写入的成熟标签**。

## 正式成熟度仍受阻

- 项目源权限登记中，Baostock、Tencent 的日线 `current_review` 状态为 `pending_written_evidence`，数据访问未确认；Sina 身份引用同样未形成已确认的研究用途权限。`tushare_pro` 也没有历史研究/前瞻验证的已确认许可证据。
- Tencent 上述 QFQ 合同还显式标记 `current_review_only=true`。EOD 12-25 的 ready manifest 虽记录 `permission_status=verified`，但它的 `raw/daily.json` 行合同是 `adjustment_mode=raw`、`basis_reference=unadjusted`、用途 `current_review`；这不证明可将该数据用于历史研究或前瞻验证。
- 现有成熟标签合同检查 `actual_close / frozen_anchor.price - 1`，因此不能把另一个锚点下的 QFQ 目标收盘直接当成标签价格。当前只读到的成对价不会被合成/折算后写入标签。运行数据、标签、正式有效分母均未变化。
- 最新 1000 份归档与已到 T+1 的 946 份是不同窗口：Ego 已验收的全 1000 份时点分组是开盘前 376、盘中 624；仅筛出截至 12-25 已到 T+1 的 946 份，则是开盘前 321、目标日 09:30–15:00 生成 625。目标日开盘后生成的记录属于盘中研究，不进正式前瞻有效分母；开盘前记录也必须有独立冻结准入。所有档案复盘数字仍属描述统计。

## 状态

- **通过**：单用户 `results_dir()` 成熟度归档路由的代码和隔离回归。
- **只读已核对**：12-23 至 12-25 QFQ 批次、同批价格对、身份摘要，以及 601375 示例。
- **阻塞/未执行**：没有确认的研究用途数据许可；旧标签合同不接受跨锚点的直接绝对价格；因此没有运行成熟度写入，也没有声称产生正式样本。
- **未测试**：Ego 对本次调度器补丁的重启后验收；需在用户指定的本地运行环境重启后检查状态和真实持久化结果。历史归档展示批次已由用户在 Ego 验收，本报告未重复验收该页面。
