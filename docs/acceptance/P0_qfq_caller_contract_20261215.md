# P0 前复权入口与盘后只读边界验收

## 范围

仅工作区代码与隔离测试。没有启动采集、调度或部署，没有写生产库、修改配置或调用外部 AI。未接入晚到 QFQ 自动重冻结。

## 修复与边界

- `data_store/review_qfq_fallback.py` 将本地预检与显式采集分离。预检只检查目标日、截止、身份、同锚点 QFQ 和窗口覆盖。缺项分别记录，不能将写入的新观测算作原截止已可用。
- `data_store/market_data_service.py` 和 `scripts/backfill_verified_baostock_qfq.py` 只接受调用者提供的可追溯身份及带时区截止。脚本要求身份文件与截止参数，不从请求代码推导身份。显式采集仍受原来源合同限制。
- `data_store/frozen_review_identity.py` 从本地不可变 manifest 和关联请求账本读取身份，核对快照哈希、请求键、参数摘要、来源合同及请求起止时间。缺失、冲突、晚到或不可解析均阻断。`data_store/security_identity_adapter.py` 提供共享身份来源合同。
- `webui/core.py` 页面批次不再自动调用身份采集器或前复权补采。批次与扩展使用同一截止；结果保留本地预检原因，模板显示汇总与逐股原因。
- `analysis/batch_processor.py`、`analysis/async_opportunity_scorer.py`、`analysis/opportunity_scorer.py` 传递本地只读模式，阻断旧的实时预采集、无冻结合同的情绪、龙虎榜及高级分析路径。缺证按不可用处理，不恢复旧分或更改正式准入。普通批次任务结果仍按原有机制持久化，预检本身不写库。

## 证据与限制

12 月 15 日只读检查实际本地快照 `6f469bd79a…`。其声明冻结时间为 08:37:13.502793 UTC，关联请求完成于 08:37:13.553128 UTC，晚于冻结点 50.335 毫秒。读取器返回 `snapshot_request_outside_frozen_cutoff`，不能把该批身份作为冻结前已核验证据。原快照仍保留，未回填。此前读到的 51 条原始身份记录也不具备完整身份溯源字段。此结果不代表 51 股研判全链通过。

隔离 pytest 六个文件共 51 项通过。覆盖本地齐备、缺证、错股、迟到、窗口不全、请求摘要被改、请求晚于冻结、显式入口参数传递、真实批次评分跳过在线采集。测试使用合成夹具，拦截外部连接与请求；对被捕获的违规调用也计数。页面批次入口测试保留真实冻结身份读取逻辑，仅隔离后续任务执行。另运行 `node tests/qfq_preflight_ui_regression.cjs` 和 `node tests/review_home_regression.cjs` 通过。

尚未进行真实浏览器在线验收或生产部署。真实身份与 QFQ 覆盖须由后续合规盘后新批次提供；不能把隔离测试通过当作真实数据齐备。
