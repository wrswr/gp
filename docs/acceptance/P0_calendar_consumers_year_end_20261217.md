# 跨年日历消费端隔离验收 2026-12-17

## 范围

使用仓库已审定日历（仅覆盖至 2026 年），价格和临时账本均为明确标记的测试夹具。未改日历、策略、参数及生产库，未运行采集、调度或部署。以下结论只适用于列明的消费函数，不代表生产批次已就绪。

## 触发与结果

| 消费路径 | 触发 | 实际返回及边界 |
|---|---|---|
| `official_calendar.latest_completed_session`、调度 `_latest_completed_session`、`prospective_target_session` | 12/17 15:04:59、15:05 | 最近完成日分别为 12/16、12/17，下一目标分别为 12/17、12/18。 |
| 同上 | 12/31 15:04:59、15:05 | 最近完成日分别为 12/30、12/31；下一目标分别为 12/31、未知。2027 未登记，不推算。 |
| 同上 | 2027/01/01 15:05 | 最近完成日和下一目标均为未知。 |
| `DailyForecastService.predict` → `_calendar_targets` | 12/17 收盘前、后 | 三个目标分别为 17/18/21、18/21/22 日。 |
| 同上 | 12/28 收盘后 | 29/30/31 日均已确认。12/29 收盘后及 12/31 收盘前后，无法确认完整三日，三个目标均为空，`target_resolution=unconfirmed`，原因 `calendar_does_not_cover_three_sessions`，标签仍 pending。服务可能保留数值 B0 基线，不能当成已确认日期的正式预测。 |
| `_mature_research_five_day` | 12/17 15:04:59、15:05 | 分别 `not_due`、`retired`。旧五日研究账本已退役。当前 `_calibrate_horizon` 是历史五根后续股票日线的样本筛选，末五根不算已实现样本，不是前瞻五日成熟账本或校准概率。 |
| `market_regime.forward_returns_for_dates` | 截至 12/31 的 20 根前向窗口 | 只有后续 20 根齐全的报告日返回收益；19 根和无后续数据不返回。该函数按输入序列的 bar 计数，不能证明停牌或缺行情况下的固定市场交易日标签；目前调用位于研究审计脚本。`trailing_changes(chg_20d)` 是历史窗口，另行计算。 |
| `run_forward_ledger_maturity` | 12/17 15:04:59、15:05；12/31 15:05；2027/01/01 15:05 | 截止前返回 `after_close_cutoff_not_reached`，缺年返回 `official_completed_session_unavailable`，两者未建临时库。已知完成日的空临时账本返回 checked=0、matured=0；该结果不代表全链数据齐备。KG 标签成熟独立。 |
| `mature_daily_forecast_labels` | 12/31 合格隔离快照与到期标签 | 首次复现 `KeyError: mature`，原因是状态名与汇总键 `matured` 不一致。仅修正该计数映射，隔离用例现返回 matured=1、due_labels=1。 |

## 回归与限制

命令 `./.venv-intraday/Scripts/python.exe -m pytest tests/test_calendar_consumers_year_end.py tests/test_official_calendar.py -q --tb=short --disable-warnings` 得到 44 passed。新增用例使用真实消费函数、已审定日期、隔离价格和临时库。

另运行既有 `tests/test_daily_forecast_maturity.py`，结果 11 failed、4 passed（含 unittest 子用例）。其旧夹具未提供当前要求的 `formal_chain_touched=false`、规范快照路径和 64 位快照 ID，首先触发 `manifest_formal_chain_guard_failed`，导致原预期未到达；未修改旧夹具或放宽验证。需另行迁移该组测试的有效快照夹具并核对断言。

本轮没有证明 2027 日历已发布或已登记，也没有验证生产数据的成熟结果。未发现通用固定 20 个市场交易日的生产标签消费者，不新增该合同。全量 EOD 采集及部署未执行。

## 追加 12/17 成熟测试夹具复核

`tests/test_daily_forecast_maturity.py` 改用 `build_eod_manifest`、`write_immutable_manifest`、`read_snapshot_rows`，临时目录保存真实规范路径及原始行，计算 SHA，显式提供完整账户范围。权限与字段负例仍逐项修改对应字段；哈希负例实际篡改临时原始文件，确认无写入且标签保持 pending。新增历史快照缺失时 pending 的隔离断言。到期计数、幂等、重复、错股、复权和非法价格断言均已到达。

同一命令复跑 `./.venv-intraday/Scripts/python.exe -m pytest tests/test_daily_forecast_maturity.py tests/test_calendar_consumers_year_end.py tests/test_official_calendar.py -q --tb=short --disable-warnings` 得到 **51 passed、3 failed、0 skipped，6 subtests passed**。三处失败保留原断言，未改业务门禁。

| 最小反例 | 实际行为 | 待定方案 |
|---|---|---|
| 账户档案总数 2、返回 1 | `scope_incomplete`，账户原因 `forecast_scan_limit_exceeded`，零写入；旧测试要求 `incomplete_scan` 和 `forecast_total`。 | 现有汇总未返回 `forecast_total`。确认是否仍有调用方依赖旧字段，再决定兼容映射或迁移合同。 |
| 合格当日快照中无该证券行 | `unavailable / coverage_unknown_security_not_observed`，missing=0；旧测试要求 `missing / target_bar_not_in_ready_batch`。 | 无独立目标名单覆盖证明时保留未知，不能据空行断言缺失。若要认定 missing，先确定覆盖证据合同。 |
| 目标行交易所为不支持的 BJ | `unavailable / forecast_security_identity_mismatch`；旧测试要求 `forecast_security_identity_unconfirmed`。 | 若需区分未知与已知错股，在读取身份映射后单独处理未知交易所；两者均不得成熟。 |

本次仅改测试和报告，未修改生产业务逻辑。上述三个语义差异需确认合同后处理，不能宣称全组通过。

## CTO 定案后复验

按现行合同处理上述三项。总数 2、实读 1 时保留输入差异，断言汇总和账户均为 `scope_incomplete`、原因 `forecast_scan_limit_exceeded`、扫描 1 且零写入。目标行缺失按无名单覆盖证据断言 `unavailable / coverage_unknown_security_not_observed`，`missing=0`、`matured=0` 且无收益。目标行代码一致但交易所无法解析时，最小修正为 `forecast_security_identity_unconfirmed`。BJ 与空交易所均拒绝成熟，已识别 SH/SZ 错配仍为 mismatch，预测方越界仍为 `out_of_scope_exchange`。

上述三文件同一命令得到 **53 passed、0 failed、0 skipped，9 subtests passed**。此前 3 处差异已按本节定案收口。仅修改目标行身份原因分类、测试及本报告，未改准入门槛、历史或模型，未联网、写生产库或部署。
