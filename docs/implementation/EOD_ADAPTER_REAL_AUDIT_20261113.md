# 定时任务适配器取数实测（2026-11-13）

使用 worker 容器直接执行 scheduler.run_once，独立 control/roster/output/ledger，不修改用户常驻开关。目标日2026-11-12；20只沪深主板分4批。收到合格数据写入现有 market_daily，并逐批保存写库前后值、原始快照、来源记录及回执。测试名单状态 deliberately unknown，不能伪称已核实交易状态；因此整批 blocked_data 不等于没写库。

## 每轮原始结果

- baseline\batch-1\summary.json：81.626秒，返回4/5，upsert 4行，缺失['002129.SZ']；已有键保留=True。
- final\batch-1\summary.json：31.81秒，返回4/5，upsert 4行，缺失['002129.SZ']；已有键保留=True。
- final\batch-4\summary.json：43.001秒，返回5/5，upsert 5行，缺失[]；已有键保留=True。
- fixed\batch-1\summary.json：49.681秒，返回3/5，upsert 3行，缺失['600519.SH', '002129.SZ']；已有键保留=True。
- fixed\batch-2\summary.json：35.451秒，返回5/5，upsert 5行，缺失[]；已有键保留=True。
- fixed\batch-3\summary.json：25.776秒，返回0/5，upsert 0行，缺失['000001.SZ', '000333.SZ', '000651.SZ', '000858.SZ', '000568.SZ']；已有键保留=True。
- fixed\batch-4\summary.json：24.091秒，返回4/5，upsert 4行，缺失['002415.SZ']；已有键保留=True。
- retry\batch-3\summary.json：21.565秒，返回5/5，upsert 5行，缺失[]；已有键保留=True。

## 已定位与修复

1. 网络异常在底层吞掉，上层显示 empty_or_invalid，连续故障熔断不触发。current_review 的新浪/东财传输异常现以 ProviderTransportError 报告；不更改显示历史的兼容空返回。
2. 主源耗尽共享预算会 break，完全跳过备用源。各来源分配独立有界预算，来源超时继续下一来源。
3. 新浪瞬态传输失败增加一次12秒有界重试，保留两次尝试；有效空结果不重试。重试成功不计连续故障。
4. 完成时间在请求前就生成。现 ledger finished_at 在实际fetch返回后采样。
5. 可选成交额/涨跌字段异常导致整条有效OHLCV丢失。现异常非有限可选值转null，保留主行情，不以0伪造。
6. 新浪非空历史却不覆盖目标日时，保留实际最早/最晚日期，避免混同网络故障。

## 仍存在的外部数据缺口

- 东财直接传输及efinance在本次各批均没有成功行；日志包含RemoteDisconnected与search-codetable/push2his超时。来源故障熔断验证生效，不能声称恢复东财。
- 新浪是本轮唯一真实可用行情源；成功行均有OHLC和成交量，均缺amount/pct_chg/pre_close，不从开盘价编造昨收或涨跌幅。
- 002129新浪返回的最后交易日是2026-10-30，不能填入11月12日。没有证据确认是停牌或供应商缺口，保持缺失。
- 平安终端当天inbox没有批次，0行；当前适配器只读已有官方导出，不会从Linux容器自动启动Windows终端。该来源未构成真实兜底。
- fixed四批首轮合计12/20；重测第3批从0/5变5/5。多轮并集不得当作单轮成功率。后续定点修复批次另行记录，不改分母。

## 验证

45项定向回归通过。生产常驻开关未开启；实际读写由独立run_once执行验证。已有记录不会因本次缺失而删除，空可选字段不覆盖库内已有非空值。upsert行数不是净新增行数。
