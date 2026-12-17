# 换手率逐股接收与冻结截止验收

## 修复

- `data_store/turnover_history_adapter.py` 原先在登录前记录整批时间。现每股游标完整读取且无错误后记录带时区、保留微秒的接收时间。空响应与过滤记录不产生有效换手值。
- `data_store/turnover_history_repo.py` 复用 `parse_timestamp` 校验时区，按截止读取，核对代码、日期、来源、单位、合同与有限正值。重复写保留原观测，异值单列冲突。
- `scripts/eod_collector_scheduler.py` 分开回读数量与实际冻结可用数量。使用真实 manifest 截止评估已读回的记录，无新增采集或重复预检。迟到合法记录留在库中供后续独立截止使用，原冻结不追认。
- `analysis/batch_processor.py`、`analysis/opportunity_scorer.py` 和 `data_store/market_data_service.py` 传递并使用冻结截止。冻结读取不触发在线获取，20 日合同和评分阈值保持原样。

## 隔离证据

12 项 pytest 通过，`git diff --check` 通过。`tests/test_turnover_pit_receipts.py` 使用模拟时钟、假 BaoStock 游标和临时 SQLite，验证 A 截止前、B 晚 1 微秒、空响应、后续截止可读取、19/20 缺失与 20/20 完整、冲突及无时区时间拒绝。另运行原换手适配器、流动性来源、EOD 换手与本地历史读取定向回归。

## 边界

12/14 历史缺项的具体原因不能由本次模拟推定。旧记录没有重新打时间戳，也没有回改历史。现有历史单键表不保存同日同源异值修订，冲突需单独核查。本次未联网、未写生产库、未改准入、未部署或启动调度。

## 冲突分支补验

同批同键先分组，异值整组不写入，相同值幂等。EOD 回读前已记录的冲突优先于存库成功状态，冲突股不计入该批截止覆盖。已有观测保持不变，旧冻结不追改。

隔离回归覆盖异值顺序交换、并发已有值、同值重复及正常股票继续通过。换手专项与相关 EOD 回归共 13 项通过，`git diff --check` 通过。未操作生产库或联网。
