# P1 新闻版本 PIT 与估值接收截止修复

日期：2026-12-15

## 问题

- 关联新闻的 content_hash 是事件身份去重键，不能代表公告正文/核验材料版本。
- 同一事件后续补到 CNINFO PDF 正文时，旧仓库会覆盖当前缓存；历史读按发布日期过滤，可能把后到正文和核验状态回灌到更早研判。
- 先写晚到正文、再乱序写较早标题时，若从合并后的 canonical 行快照，会把正文错误地标成较早可见。
- 估值仓库已支持 received_at_cutoff，但 FundamentalDataCollector 的两个本地 BaoStock 读取入口没有透传。

## 已修改

1. data_store/schema.py
   - 新增迁移 v50，创建追加式 stock_related_news_version，按稳定事件 ID 和内容/证据 SHA-256 保存版本。
   - 不回填旧新闻时间；旧行无可信接收时间时，历史读取保持未知。
2. data_store/stock_related_news_repo.py
   - 每次归档原始输入证据版本，不从已合并的 canonical 行快照，避免未来字段倒灌。
   - latest_for_code(..., received_at_cutoff=...) 只重建截止时已收到的版本；缺失时间和无版本归档时 fail-closed。
   - 相同版本重采时首见时间不被回拨，末次时间只单调前进；replace_for_code 继续追加，不删除历史。
3. analysis/opportunity_scorer.py、analysis/batch_processor.py
   - 批量评分将冻结的行情接收截止传给事件评分。
   - 有研判日期时，事件评分只读截止前的版本，并继续按发布时间过滤；缺接收截止或版本不可用时保持事件缺项，不回退到当前缓存、预采集旧格式或在线新闻。
   - 历史/冻结研判不使用没有同一截止证明的全局热点新闻加分。
4. analysis/fundamental_data_collector.py
   - 新增可选 valuation_received_at_cutoff 与 valuation_trade_date，并透传至两个本地 BaoStock 估值读取入口；历史截止存在但目标交易日缺失时，不回退机器当前交易日。
   - 核查到当前代码没有显式历史回放实例化 FundamentalDataCollector 的调用点；现有历史 PIT 批处理在采集前 fail-closed 返回。此参数链已隔离测试，但不声称估值历史回放已接通。

## 回归证据

执行命令： .venv-intraday\Scripts\python.exe -m pytest -q -p no:cacheprovider tests/test_stock_related_news_repo.py tests/test_event_score_news_pit.py tests/test_fundamental_daily_basic.py::test_fundamental_collector_passes_explicit_valuation_receipt_cutoff tests/test_daily_valuation_repo.py

结果：20 passed。

覆盖：

- 10:00 仅有标题、11:00 收到已核 PDF，10:30 查询不含正文/核验，11:30 查询可见正文。
- 先写 11:00 PDF、后乱序写 10:00 标题，10:30 仍看不到 11:00 内容。
- 旧 canonical 缓存已有 PDF 但无可信接收时间时，不把其 PDF 注入新建的 PIT 版本。
- 同一版本以较早时间乱序重采，canonical 和版本表的首/末接收时间都不回退。
- 版本内容与 SHA-256 不一致时历史读取阻断，不消费损坏版本。
- naive/缺时区时间不被历史查询接纳，也不推造旧时间。
- 事件评分确实把冻结截止传入仓库；缺接收截止时不读当前新闻、不触发在线兜底。
- 同日只有日期而无发布时间时排除；带时区的精确发布时间按冻结瞬间比较，晚发布/发布时间晚于接收时间均排除。
- UTC 与上海跨日时以带时区瞬间比较，不用字符串日期推断早晚。
- PIT 事件评分不把缺失情绪字段填成“中性”参与评分。
- 基本面采集器两个估值读取入口均向仓库传递显式截止。

git diff --check 对本批涉及文件通过。另一次较宽测试尝试遇到工作区已有问题：tests/test_issue_002617_runtime_cause_fixes.py 导入缺失的 analysis.decision_framework；其他不相关测试也有既存断言/本机路径失败。未将这些结果归因于本次 P1 改动，未修旧分或更改业务门槛。

## 未做 / 未验收

- 未对生产 SQLite 执行迁移；迁移只在 pytest 隔离库验证。
- 未启动采集、调用外网/第三方 AI、重启服务或部署。
- 当前规范历史回放不执行评分，因此尚无调用方为估值历史 PIT 参数提供具体冻结时点；新接口要求调用方同时指定交易日和接收截止，但具体历史消费者接线待对应回放链启用后验收。
