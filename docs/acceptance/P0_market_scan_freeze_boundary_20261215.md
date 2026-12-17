# P0 全市场筛股冻结边界复核

## 结论

手动与定时入口原先共用 `start_stock_push_scan`，通过
`_market_cloud_payload(force_refresh=True, trade_date=...)` 触发行情适配器，
并由 `market_cloud_universe_coverage` 调用 `acquire_dataset(security_identity,
merge_all)`。条件筛股路由也走该云图路径。盘后日期参数本身不能证明请求时点、
身份时点或完整名单。市场总览的独立云图功能保留。

工作区已将这两条筛股入口改为本地只读边界。原始行情、名单和个股身份分别绑定
批次 ID、摘要和冻结时点。无证据时不发在线补采请求，不覆盖推荐快照。对没有
同截止证据的资金、龙虎榜、机会等筛选条件明确返回未完成，不能静默读最新值。
零候选也须有冻结批次证明才能替换快照。

## 两条独立生产端缺口

1. `scripts/eod_collector_scheduler.py::_collect_full_market_daily` 的
   `market_wide_daily` 是独立于选定名单的盘后采集回执。12/15 当前状态文件记录
   3052/3052、Tushare、raw_unadjusted、canonical_merge_enabled=false。
   它写 `market_daily` 与逐股原始观测，回执包含来源摘要，未提供本次筛股所需的
   可按统一截止读取、可复验全池内容的不可变行情 manifest。不能把 51 股
   EOD manifest 的 rows 当作 3052 行情，也不能用可更新的 market_daily 最新值
   冒充冻结批次。原价数据不能代替研判所需的 QFQ。
2. `resolve_expected_roster` 读取显式选择名单，不能证明全市场身份覆盖。
   `fetch_mainboard_daily_batch` 请求身份并记录摘要，但未发布可独立重读的
   完整目标日身份快照。旧 `market_cloud_universe_coverage` 是在线调用。
   因此独立名单提供者目前为 not_connected，行情冻结提供者也为 not_connected。
   这两项状态分别呈现，不能用 3052 或 51 反推名单完整。

本轮只保留只读接口与合同校验，未新增生产者、采集、调度、迁移。实际全市场
筛股目前无法通过，不能宣称已完成。现有 3000 行源门槛继续生效。

## 最小接线方案

经另行授权后，行情生产端应发布不可变的目标日原价全池快照，包含来源合同、
权限、完成交易时段标记、真实接收与冻结时间、逐行证券代码/交易日/原始价格基准、
全行摘要和由 manifest 内容生成的 ID。必须能按 ID 重读和核验；逐股观测
摘要或可变表的最新状态不足以证明整批。

名单生产端应独立发布沪深目标日主板非 ST 名单，保留交易所或合规证券主数据
原始证据、完整分页/唯一证券数、状态及停牌排除证据、来源版本、首次接收和
冻结时间、名单摘要、独立批次 ID，并绑定可重查的身份批次 ID。两批须同交易日，
且均不晚于共同截止。用证券唯一键逐项对账，单列缺失和额外代码。QFQ 另按
已核复权合同及锚点核验，正式评分和准入继续各自检查。晚到修订只能进入新批次。

当前 `data_store/local_market_scan.py` 的两个 reader 均明确返回未接入。
其合同校验和测试使用合成独立批次，不代表真实数据已可用。接入时还须验证
生产者的证据、来源权限及身份批次关联，禁止仅填 ready 或摘要形状。

## 四次定时失败

以 SQLite URI mode=ro、query_only 查询 `runtime/data/webui_jobs.sqlite`，
限定 stock_push_scan 且 manual_scan=false。最近四条分别为
660f9f539fa3、d00541da8301、b52746b58ab3、e7c9d4c9849b，均报
`_stocks_from_result_df() got an unexpected keyword argument
'market_observation_cutoff_at'`。当前工作区的函数签名与批量调用均包含该参数，
定向回归通过。另有手动 batch_analysis 发生同类错误。运行版本未重启或发布，
不能据此断言线上已修复。

## 验收

定向 pytest 共 37 项通过，覆盖实际手动/定时入口、条件筛股路由、3000 行真实
门槛与 51 行反例、独立名单缺失、错日、晚到、权限/合同/哈希异常、重复行、
零涨幅、旧空候选保护及结果参数。合成数据仅用于隔离测试。请求、采集适配器及
非回环 socket 均被拦截，计数为零。无生产写入。

## 追加纠偏

进一步核查发现机会挖掘启动路由与命令中心重算仍引用不存在的
`_run_opportunity_job`，实际请求可触发属性或名称错误。当前没有满足盘后冻结
边界的全市场挖掘执行器，两个入口现在返回 HTTP 410、结构化原因和失败文案，
不创建任务。页面原有错误处理展示该原因。旧挖掘脚本未恢复。

桌面页实际加载 `static/lumo_desktop_app.js`。本地面板继续渲染规则证据，
第三方覆盖层和触发函数保持停用。原模板字符串断言改为运行真实静态渲染函数的
隔离行为测试，验证本地内容、缺证状态、外部污染隔离及零请求。
进度聚合器的纯逻辑测试保留，旧执行器集成测试改为验证不可用时零任务。

完整复跑 `test_webui_core_surface.py`、`test_robyn_app.py`、
`test_discovery_progress.py`，结果 88 通过、0 失败、0 跳过。
两个实际 HTTP 路由均验证 410 和零任务。测试禁非回环网络、隔离 SQLite 和写入。

未执行线上页面、真实筛股、部署、重启或采集。生产全市场行情冻结和独立名单
提供者接线仍待验收。
