# W0–W7 隔离实现状态与交付边界

日期：2026-10-24（Asia/Shanghai）  
依据：`D:\电子书\服务器\Lumo Trade需求可行性与专项技术实施方案_2026-10-23.md`  
代码根：`E:\lumo-trade-lab-20261022\lab_tmp\coordinator_isolated_patch_20261023\customer_api\working`  
生产边界：`E:\lumo-trade` 未修改。本文只记录隔离副本代码状态，不代表生产合并、真实数据接入或预测效果验收。

## 当前结论

W0–W7 的工程实现已尽可能在本隔离副本补齐；统一冻结验收尚未完成，分项工程检查以各自命令和日志为准。测试/回测、编译构建、真实行情请求、常驻采集、部署和生产修改不得混为一谈；不得据此对客户说“已经满足发布条件”。

| 工作包 | 当前实现 | 仍未闭环/强制状态 |
|---|---|---|
| W0 来源权利与时间合同 | OHLCV、实时报价、基本面，以及旧式复合情绪/板块/资讯采集均按来源×数据集×频率×用途 fail-closed；新闻、投资者情绪和旧直连 fallback 在缓存读取、浏览器抓取及 HTTP/curl 请求边界再次检查；合同与条款版本独立；精确区间取数可核对请求合同版本；本地 OHLCV 导入要求来源 sidecar 并走历史研究权利门 | 没有本项目书面许可原件及核验记录，OHLCV、`quote:realtime`、`fundamental:snapshot`、`sentiment`、`sector`、`news` 全部保持 `pending_written_evidence`；代码或 sidecar 均不能代替授权 |
| W1 统一补齐 | 日线缺口计划、取数后观察存储/复用、用途门；分钟服务支持注入已授权范围 provider/capability；观察表保存来源合同版本、发布时间和完整水位（来源提供时）；当前评分路径统一要求 `current_review`，普通 `OpportunityScorer` 收到原始 OHLCV/基本面 DataFrame/字典时重新走来源门；Eastmoney/Tencent 实时报价在各自实际请求前按实际来源准入 | 分钟股票级期望时间线/真实覆盖水位和精确区间 provider 未证明，仍 `unknown`；现有来源缺少可核验水位时不会被标完整。旧 `daily_basic` 没有来源血缘字段，当前评分不读；`HistoricalScorer` 保留离线历史入口，仅限历史研究/回测，调用边界待统一验收核对 |
| W2 后台采集 | 持久化 run/task/lease、fencing、固定池、截止/重试与容量控制；既有离线容量证据保留 | 真实源、受控运行边界及 200 股连续 5 个交易日、跨日恢复和指标尚未现场验收 |
| W3 预测输入/标签 | per-horizon input refs、不可变计划、成熟/缺失状态；monitor 将终态失败纳入分母并核对任务与预测 run 引用 | 现役预测质量未评估；须等冻结且成熟标签；真实源仍受 W0/W1 阻断 |
| W4 多日决策快照 | 决策 roster/快照/结果仓储已接入候选扫描晋级；保留未分析/未入选项目 | 当前 roster 明确为候选池而非全市场；输入来源/首次可得时间/哈希缺失则记录为 non-evaluable；无成熟样本外结论 |
| W5 AI 与费用 | 动态读取启用模型；模型只选 `fact_ids`，程序按证据本地生成文案；有限事实子集、JSON 校验、预算预留/结算与模板回退 | provider 费用/usage 未知时照实记录；不能由 AI 补事实、资格或交易结论 |
| W6 退出研究 | schema v28 草稿包含模拟买入批次、成交基准/来源/滑点、FIFO 成本与盈亏；即时/挂单卖出均逐批记 cost_basis/realized_pnl，剩余均价从余下批次重算；T+1 可卖量、信号快照、库存与信号双重挂单冻结、事务内抢占复核已实现；最新定向临时库 10/10 | 10 项只覆盖 FIFO/挂单冻结/成本迁移，不代表 A12 全面完成。本地观察与执行基准必须通过 W0/时效/完整水位门；真实成交与成熟证据缺失时不能给真实净效用结论 |
| W7 交付状态 | `/api/implementation-status` 机器状态接口；“报告与健康”页展示 W0–W7 工程/运营状态及 hard gates；本文件记录版本、边界和回退要求 | 仅隔离候选；没有统一测试、数据库迁移演练、应用构建、正式集成/发布 |

## 本轮新增或改动的工程点

- `data_store/schema.py`：新增 schema v27 模拟批次、退出信号、信号持仓快照、卖出成交分配表；既有 `paper_trade` 按时间顺序回填 FIFO 批次，重复执行时先重置批次剩余数量再重放历史卖出。
- `webui/services/paper_trading_service.py`：提供 T+1 `sellable_quantity`、持仓可卖量、退出信号和 linked fills；卖出订单必须有明确股数并通过可卖数量校验；成交按 FIFO 消耗可卖批次并记录净回款/费用关联；reset 按依赖顺序清空新表。
- `webui/robyn_app.py`：持仓 API 附带卖出量；新增模拟退出信号 API；模拟订单接受可选 `exit_signal_id`。
- `webui/services/kline_default_adapters.py`：允许显式注入 range fetcher 和能力合同，不自动挑选旧展示源；最终用途门仍由 W0 gate 裁决。
- `scripts/intraday_forecast_monitor.py`：W3 receipt 必须与监控任务的代码、频率、时槽、run/input/hash 与冻结 horizon plan 精确一致；终态失败纳入每期限失败分母。receipt 不匹配时原子回滚预测写入并单独记失败；失效时间戳按不匹配处理。
- `webui/services/implementation_status.py` 与 `/api/implementation-status`：给界面/调用方返回 W0–W7 状态、release gate 和明确限制。
- `webui/services/implementation_status.py`：同步当前复合情绪/资讯/资金流来源血缘阻塞，以及 blocked 评分维度不得参加总共识的硬门。
- `data_store/importers/import_ohlcv.py`：非 dry-run 导入要求 `<csv>.manifest.json`，记录实际来源合同版本、原始接收时刻与复权合同；逐来源走 W0，pending/无 manifest 记 blocked。
- `data_store/data_coverage_repo.py`、`data_store/ohlcv_fetch.py`、`webui/services/kline_service.py`：扩展观察记录的 provider contract version / published time / completeness watermark；没有来源声明时保留 NULL。
- `webui/services/paper_trading_service.py`、`webui/robyn_app.py`：新增本地退出对照 API；只有 W0 许可和水位检查通过才可能计算。
- `tests/test_import_ohlcv_manifest_contract.py`、`tests/test_ohlcv_source_coverage_contract.py`：W0 manifest/合同版本契约待测用例；本轮未改测试，尚未运行。
- `webui/services/implementation_status.py`：同步机器可读 W0/W1/W6 状态说明；engineering 仍与 operational gate 分开。
- `webui/templates/desktop.html`、`webui/static/lumo_implementation_status.js`：在“报告与健康”页以安全文本节点渲染现有状态接口和发布门；不会把 `release_ready=false` 显示为已可发布。
- `analysis/stock_analysis_suite.py`、`analysis/opportunity_scorer.py`：移除当前研判主取数路径对陈旧缓存的成功回退；统一请求 `ohlcv_fetch.ensure_daily_with_meta(..., purpose="current_review")`。普通 `OpportunityScorer` 即使接到调用方 DataFrame 也必须通过当前行情门；只有显式历史研究子类 `HistoricalScorer` 可接受离线原始历史输入。原验收用例尚未调整或运行。
- `webui/services/watchlist_service.py`、`webui/core.py`、`config/source_rights_registry.json`：实时报价权限从抽象 `quote_provider` 改为按真实供应商 Eastmoney/Tencent 分别检查；两来源新增 `quote:realtime`、`display_history/current_review/historical_research/prospective_validation` 的 pending scope。每个提供方请求前独立检查，未获准不发请求；当前登记没有书面合同、产品版本和许可主体，故仍 fail-closed。
- `analysis/fundamental_data_collector.py`、`analysis/opportunity_scorer.py`、`config/source_rights_registry.json`：基本面 HTTP 与 curl 回退按实际 Eastmoney/Tencent 主机先过 W0；Tushare Pro 调用也先过 `fundamental:snapshot` 门。registry 为三者新增所有用途的 pending scope。旧 `daily_basic` 表无行级来源/合同/接收时刻/hash，故不再作为当前研判输入；常规 `OpportunityScorer` 忽略无合同的调用方基本面注入，历史研究子类除外。
- `analysis/opportunity_scorer.py`、`config/source_rights_registry.json`：当前研判调用旧式复合情绪、板块与新闻采集器前，先逐个检查其所有潜在上游来源（情绪/板块：Eastmoney、Tencent、Sina、Tushare Pro；新闻：Eastmoney、Sina、10jqka、金十）的精确 `dataset × snapshot × current_review` 权利。旧采集器内部存在多源回退且无法证明单条结果的真实来源，所以任一来源未书面批准就不触发整组采集；未核验的调用方全市场热新闻不加分。registry 已将这些来源/数据集登记为 `pending_written_evidence`。即使 W0 以后获批，旧采集器还须逐条返回来源、合同版本、带时区发布时间/接收时间和 payload SHA-256，并满足时间顺序及逐条 W0 复核，否则当前研判继续排除该维度。
- `analysis/news_sentiment_collector.py`：将旧新闻/公告/研报采集器自身设为 W0 执行边界。浏览器多源抓取启动前对所有潜在新闻源 fail-closed；每个直接 HTTP 请求再按 URL 精确解析供应商并重查 `news × snapshot × purpose`。综合采集在门未通过时返回结构化 `availability=blocked` 和逐源原因。此改动封闭“从非评分服务直接构造采集器”绕过评分器前置门的路径；获取到数据仍因缺少逐条来源/时间/hash血缘而不能进入当前研判。未做真实网络请求。
- `analysis/data_sources_fallback.py`：直连 Tencent/Sina 行情及 Jin10/Eastmoney 快讯的默认 HTTP fetcher，在 `requests.get` 前按准确主机及 `quote/news × snapshot × current_review` 重查 W0；未知主机拒绝。注入 fetcher仅供调用方显式提供的离线替身，不能作为线上授权证明。
- `analysis/investor_sentiment.py`：资金流、龙虎榜、个股/大盘情绪、板块和股吧路径，在读取自身缓存或调用旧采集器前检查精确来源范围；直接 `requests`、重试 Session、curl 和新浪/腾讯 fallback 在请求前重查 W0。多源板块路径任一潜在来源 pending 即不读取缓存、不发请求；禁止用个股行情兜底伪造板块情绪。此处仍返回既有形状的默认/blocked结果以兼容调用方；调用方不可将其当成已验证中性事实。
- `analysis/async_data_collector.py`：异步新闻路径原先先读 `stock_related_news_repo`，可能绕过采集器 W0 门。现改为在本地缓存读取前对 Eastmoney/Sina/10jqka/Jin10 的 `news × snapshot × current_review` 全部做 fail-closed 预检；任一来源未获书面批准时，返回结构化 `blocked` 且不读缓存、不调用在线采集器。旧缓存缺逐条来源合同血缘，因此暂不按单行来源放行。
- `analysis/sector_api.py`：所有旧 `requests.get` 出口改走 URL 主机/路径识别后的 W0 请求门；未知主机拒绝。行业/情绪、板块列表、成分股、资金流、Tushare 行业缓存与本地板块缓存均在命中缓存前先检查相应来源×数据集×用途。未批准时返回结构化 `availability=blocked`（板块列表接口保留空列表兼容形状）；来源仍 pending。没有真实供应商请求。
- `analysis/global_hot_news_collector.py`：全市场资讯来源逐一预检 Eastmoney、10jqka、Xueqiu 的 `news × snapshot × current_review`；任一来源未登记或 pending 即不启动采集，并暴露 `last_acquisition.status=blocked`。每个 HTTP 与雪球会话请求边界再次校验。
- `analysis/sector_hot_news_collector.py`：板块资讯在入口和关键词抓取方法均检查 Eastmoney `news × snapshot × current_review`；未获准返回空兼容结果并将 `last_acquisition` 标为 `blocked`，不发搜索请求。
- `data_store/index_quote_fetch.py`：新浪指数实时报价在创建 Session 和请求前检查 `sina × quote × snapshot × current_review`。当前 registry 未登记 Sina quote 数据集，默认 `SOURCE_RIGHTS_DATASET_UNKNOWN`，因此返回空结果而不发请求。
- `analysis/market_regime.py`：指数日 K 的在线获取、写库和本地数据库回读统一检查 `sina × ohlcv × 1d × current_review`；未放行时市场环境输入为空/unknown，不继续读取历史缓存冒充本轮有效输入。
- 基本面采集在当前用途/权利门无数据时标记为 blocked；依赖旧 `market_flow_daily`/Tushare/东方财富复合路径的 `AdvancedAnalyzer` 暂不进入当前研判，保留显式阻断原因。普通研判不再接受该路径可能产生的 30% 混合分。
- 对上述明确标记为 `availability=blocked` 的基本面、情绪、板块、新闻和依赖情绪详情的龙虎榜维度，不再让占位 50 分以原权重参与总分；总分只对剩余原权重按比例归一，并在结果记录 `score_exclusions` 与 `weight_normalization`。实际采集来源获准前均为 pending/blocked；该行为改变总分聚合，属于实现变更，尚无统一测试/冻结对照结果，不代表预测质量提升。评分逻辑版本已追加 `w0-unavailable-dimension-renorm-v1`。

本次两条当前研判取数路径的静态 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `analysis/stock_analysis_suite.py` | `86390904700A90672EC5A85EB02261FC48149AF33626FE9F79BF90FCEEB461AF` |
| `analysis/opportunity_scorer.py` | `1FC2B4F99AE5BF4AF1F15D02872CA524BAD119358B09DCDAD4473FE146F21F14` |
| `analysis/fundamental_data_collector.py` | `4CAB1E8F1FA7C320B1C24D02DAB6CEE3D692D53065F19F1F30AFB6963858B461` |
| `analysis/historical_scorer.py` | `0FC2D2E53B91EC5E93EC29613ACE495E0CC4CF55A0E9DB2B1C2873106DB3939C` |
| `webui/services/implementation_status.py` | `0D7E95C8FC4290EB5E1F1E6625DE01AA38C23DDB9C076A1B0BA7CB81DC5EB7B9` |
| `tests/test_ohlcv_source_coverage_contract.py` | `312AD2E93965A872771E23EEA080D19C7472679FAF4C2082D868C381FE491426` |
| `webui/services/watchlist_service.py` | `A90016B2DACB6A16F3763581798D1F36B7AFC6C9F4B7B1C4A19CF753A7788CCE` |
| `webui/core.py` | `883BABBDE33106296E0B2859ECE1E620DC0B6D9A83F225875D9568624D8010FF` |
| `config/source_rights_registry.json` | `2CDA0A08A876DD095EC6183FD0F9F44045AC863CCC4256BC48EF3CFAFC8F99C` |
| `analysis/news_sentiment_collector.py` | `DC111A8D4E70BB37702DFD57A8408D0E28616BA702A7C87619E1C285E83A2CFC` |
| `analysis/data_sources_fallback.py` | `EBB186163EE45BA61F4792DE8C66C094A0FDFFF01CD43DC25CA2576D8DA17774` |
| `analysis/investor_sentiment.py` | `552FAD5A3E4B05CBA6C51F520329BB39251EDE6024A739C3B92E5129723E93E7` |
| `analysis/async_data_collector.py` | `42AA9E9C5D8053BD8601A892796732A32D02FA1CBECA303B03DF6445DD7BE1A1` |
| `analysis/sector_api.py` | `D25E68FCC93A6D5C5F384CF8F72991229838647238A51A16439BA19EAC87CC89` |
| `analysis/global_hot_news_collector.py` | `2EACF79BCE35EEF4EAA42DB1094CEFDA01CB0CB3EB03EF67A089D1E69676D423` |
| `analysis/sector_hot_news_collector.py` | `359F5F5191413454A745B34F8630C1A1CBD24E2CF5DDA3D3D7A4F4349A2F05E1` |
| `analysis/market_regime.py` | `0E45ACA1EDD33CD1B5B9CE78DB3905E7606602565D4C2B2BB529F301D6CC529E` |
| `data_store/index_quote_fetch.py` | `C3218DDB76ED53884AB0E4D4769319BE1C7F1515301B18E871696CBB329B9171` |
| `webui/services/quant_radar_service.py` | `9551991CE95E30A492443AD232B99124A289AAC6B0D6D7181F9098D4018A93E1` |
| `webui/services/futures_service.py` | `BBFB720FFC626E924873426FA4653444E07004D557B278A8B63093CD418310C4` |
| `webui/services/star_orbit_service.py` | `9551F9D27E574A156D312C67059587C833C787588CCFC0427D3B314BA0704931` |
| `webui/services/implementation_status.py` | `5866EB8B903782E14F842AFBB626B4955C8D7091EF7CE5C99F8CA7E77C72783E` |
| `analysis/multi_platform_news_miner.py` | `6076C35B18DA90C00FA67BB84BD93B5D68EA644F44F4B1874AFE0EC16698BB3B` |
| `analysis/trending_topics_collector.py` | `8F54F3FC643F3E85265A8B37AA9AF492B6A61055B595C8BD778AF6074A806B66` |
| `analysis/keyword_forum_miner.py` | `98046DA0441D86352B08D474476BDCE9602A6E08618C0C64A6A6B21153524D80` |
| `tests/test_sector_api_source_rights_boundary.py` | `190F15B850DC1C73E0E13A31E06E4719AA8BDC85360CB285E1222C91C8399F7E` |
| `tests/test_issue_002617_runtime_cause_fixes.py` | `DEDA8F784CEC6F1A95D7DA498ABA36D7B7642C38D03D2E76D81D2E059312FE4A` |

以上为文件完整性记录，不是业务测试结果。本次对新闻/板块相关 Python 文件做了 `ast.parse` 静态语法检查，均通过。尝试以项目 Python 和隔离 venv 执行聚焦 pytest 时均失败：环境分别提示 `No module named pytest`，隔离 venv 也未安装 pytest；没有产生可报告的测试通过率。未执行真实源请求、构建或部署。

### 本轮继续实现（2026-10-24，未执行测试）

- 复合情绪/板块/资讯的上游准入已补齐；若任一潜在来源仍 pending/unknown，采集器不启动，结果明示 `SOURCE_RIGHTS_PENDING_OR_UNREGISTERED` 和逐源原因。
- 对因权利门被阻断的基本面、情绪、板块、资讯、龙虎榜维度，50 分只作为 UI/结构占位，不再进入总共识；其原权重按其他可用维度比例归一。高级资金流复合分析因缺少逐行来源/时间血缘不参与当前研判；未经验证的外部全市场新闻不进入实时研判加分。
- 目前没有许可原件，相关来源依旧全部 pending；没有进行任何真实网络读取。新的总分归一规则尚未运行冻结对照验收。
- 进一步封闭两条 W0 绕行：异步新闻服务缓存先读绕过来源门；`sector_api` 多个独立函数直接发 HTTP 或在准入前返回缓存。当前新闻与行业服务均在缓存和传输边界 fail-closed。新增回归用例覆盖“pending 不读缓存”和“pending 不发请求”；因测试运行环境缺少 pytest，本次仅静态解析通过，回归用例尚未执行。
- 继续封闭独立资讯入口的绕行：全市场热点采集器包含未登记的雪球来源，按 W0 unknown/pending 阻止整组采集；板块资讯采集器在入口和请求边界拦截未授权来源。新增用例验证入口被阻止时请求数为 0；这些用例同样尚未执行。
- 指数报价和市场风格链路也纳入 W0：新浪指数实时报价因 quote 权限范围未登记而 fail-closed；指数日线读取、在线获取与持久化均要求 Sina OHLCV 权限。这样 source 缺权时不会用本地旧指数 bars 生成“当前”市场环境。对应边界用例已写入，但尚未运行。
- `webui/services/quant_radar_service.py`：量化雷达的盘口异动、市场快照、腾讯实时报价、Sina 指数日线及 Tushare 行业映射分别在传输/本地缓存边界检查 W0；总览、历史回看、个股分析、吸筹榜和“量化参与”筛选在读取模块缓存、kv/按日表或网络前做入口预检。未知的 `eastmoney:market_activity` 范围保持阻断，不借用 quote/sentiment 权利；总览被阻断时返回结构化状态和空数据，不显示此前缓存冒充当前分析。离线函数注入仍用于测试替身，不代表线上授权。
- `tests/test_sector_api_source_rights_boundary.py`：新增量化雷达回归用例，覆盖总览缓存/历史快照读取绕行、直接 Eastmoney/Tencent/Sina 请求和量能 TTL 缓存绕行；当前仅待统一验收时运行。
- `webui/services/futures_service.py`：期货总览、持仓排名/趋势在 TTL/KV 读取前校验所需 Sina、Tushare Pro、中金所来源范围；实时 HTTP、Tushare 日线/持仓回退和 AkShare 中金所请求各自再检查 W0。`futures_quote`、`futures_ohlcv`、`futures_position` 或 `cffex` 未登记/待许可时，返回结构化 blocked/degraded，不读取旧缓存或发请求。
- `tests/test_sector_api_source_rights_boundary.py`：再增期货服务回归用例，覆盖总览/排名缓存、HTTP 和 Tushare/AkShare 回退在无许可时不触达；尚待统一测试。
- `webui/services/star_orbit_service.py`：星轨地图、板块搜索、板块成分先预检 Eastmoney/Tencent/Tushare 的板块、报价和资金流范围，准入前不读板块 TTL/KV 关系缓存；低层 HTTP、Tushare 行业/资金流与盘口异动来源也独立检查。registry 未登记的资金流及盘口异动范围保持阻断，API 返回 blocked/空兼容形状；不能从某一个可达来源推断整张混合图获准。
- `tests/test_sector_api_source_rights_boundary.py`：新增星轨用例覆盖板块图/成分缓存和 Eastmoney/Tencent/Tushare 传输边界；尚待统一测试。
- `analysis/multi_platform_news_miner.py`：多平台资讯聚合器在开采前预检全部候选平台；雪球、财联社、巨潮、韭研公社等未登记来源使整组保持 blocked/空结果。内部 Session 的 GET/POST 按精确 URL 主机和数据类型再过 W0，直接调用单平台方法也不能绕过。没有真实网络请求。
- `analysis/trending_topics_collector.py`：通用热榜整组预检 Eastmoney、微博、知乎；未登记来源时不启动浏览器或 HTTP。东财专用入口及搜索/详情页在浏览器导航或 requests 前逐 URL 检查。
- `tests/test_sector_api_source_rights_boundary.py`：新增多平台与热榜聚合及直接传输边界用例；尚待统一测试。
- `analysis/keyword_forum_miner.py`：关键词论坛聚合在任务启动前预检 Eastmoney 与 10jqka；未登记的 `forum` 数据集使整组停止。Session 的 GET 与 Playwright 导航分别在传输前检查精确来源；未获权不爬取论坛、不回退旧数据。
- `tests/test_sector_api_source_rights_boundary.py`：新增关键词论坛用例，覆盖整体任务、动态浏览器和直接 Session 的 fail-closed 行为；尚待统一测试。
- `analysis/event_analyzer.py`：公司名称补充查询要求 Eastmoney `security_master × snapshot × current_review`；直接注入的公告/新闻也必须逐条携带来源、合同版本、带时区的发布时间/接收时间和 SHA-256，并重新通过 W0。旧格式输入整体标记为 blocked，方向事件得分为 0；空新闻返回 unavailable，不再用“无事件”冒充有效中性结论。
- `analysis/professional_stock_analyzer.py`：名称、基本面/报价、资金流和日线 K 请求分别经过 `security_master`、`fundamental + quote`、`moneyflow`、`ohlcv × 1d` W0 检查。未授权/在线失败均返回 blocked 或 unavailable；删除旧行业 PE/PB 估算回退，必需输入不可用时整体明确返回 `不可分析`，不生成 50 分中性占位建议。
- `analysis/optimized_opportunity_discovery.py`：多平台搜索在 fan-out 前预检 Eastmoney/Sina/网易/雪球资讯及淘股吧/同花顺论坛权利；每个 Session GET/POST 传输边界再次按 URL 域名和数据集检查。当前多源组合包含未登记/待许可来源，整组返回 blocked、请求数为 0；单方法直接调用同样被传输包装器阻断。
- `tests/test_research_collectors_source_rights_boundary.py`：新增事件名称查询/注入新闻血缘、专业个股分析的 blocked 无中性建议、机会发现预检和直接 Session 请求的 mock-only 回归用例；尚未运行。
- `data_store/ohlcv_fetch.py`、`data_store/efinance_fallback.py`、`webui/services/kline_service.py`：补齐此前遗漏的低层边界。OHLCV 日线 provider 与直接 HTTP helper 自身执行用途/频率 W0 校验；efinance 在查看进程内缓存前校验 OHLCV，发起请求前同时校验其可能触发的 Eastmoney `security_master:snapshot`，并把 efinance interval 映射到精确频率；Kline fallback 将 `purpose` 传至 adapter，避免 `current_review` 被默认用途覆盖。efinance 成功/失败缓存按用途隔离。W0 registry 中 `security_master` 尚未登记，故该路径保持 fail-closed；本修正没有触发在线请求。
- `tests/test_efinance_fallback_adapter.py`、`tests/test_efinance_pinned_api_mock.py`、`tests/test_kline_service.py`、`tests/test_short_history_degradation.py`：测试替身注入权利裁决与模拟行情，移除原先新浪在线测试；新增权利拒绝必须先于 efinance 进程缓存读取的待运行用例。未运行测试。
- `analysis/advanced_analysis.py`、`data_store/efinance_fallback.py`：封闭资金流旧入口。`market_flow_daily` 缺行级来源/合同/发布时间/接收时间/hash，当前研判不再读它或以之产生净流入、连续性及分数；Tushare 个股资金流在进程缓存、token/SDK 和请求前检查 `tushare_pro × moneyflow × 1d × current_review`；efinance 资金流在进程缓存和请求前检查 `eastmoney × moneyflow × 1d × current_review`。这些 scope 当前未登记/待授权，因此维度明确不可用，不将缺失伪作中性或看多/看空。
- `tests/test_capital_flow_db.py`、`tests/test_efinance_fallback_adapter.py`：将旧资金流库命中测试改为无来源血缘记录必须拒绝的边界用例；新增 efinance 资金流权利拒绝先于缓存读取用例。未运行。
- `webui/services/capital_rankings_service.py`：资金榜、龙虎榜/机构席位与个股摘要在读本地仓储、自动回填和 Tushare 前分别要求 `moneyflow`、`dragon_tiger`、`institutional` 的来源权利；缺少行级来源血缘的旧快照不再展示，API 返回结构化 `availability=blocked` 和 `reason_code`。外部 scope/许可未提供时保持阻断，不以旧缓存伪装“暂无”或成功数据。
- `tests/test_capital_rankings_service.py`、`tests/test_capital_rankings_source_rights_boundary.py`：离线服务行为测试显式注入准许的测试裁决；新增 pending/unknown 阻断必须先于本地读取与后台回填的待运行边界用例。未运行。
- `data_store/market_daily_fetch.py`、`webui/robyn_app.py`：股票池“入选后涨幅”全市场 Tushare 日线在本地覆盖读取、远端取数、回填任务启动和最新日期读取前检查 `tushare_pro × ohlcv × 1d × historical_research`；阻断时不返回旧价格，补齐接口给出明确 `blocked/reason_code`。交易日历作为独立数据集，不借用 OHLCV 权限；该 scope 未登记时既不读无血缘日历缓存，也不发起 `trade_cal` 请求。股票池 API 增加 `price_data_status`，与选股池数据状态分开。
- `tests/test_market_daily_fetch.py`：离线数据流用例注入测试许可；新增 pending 权限必须先于 SQLite 行读取、provider 获取和后台线程启动的待运行边界用例。未运行。
- `webui/services/market_intelligence.py`：主页市场云图、资讯、龙虎/异动、人气榜、板块榜、行业映射等旧数据源入口按准确来源/数据集/频率/用途过 W0；Tushare/Eastmoney/Sina/Tencent 的完整市场云图需要的全部字段范围分别核验，未登记 scope 不触缓存或请求。交易日历被单独校验；不可用时不以“工作日=交易日”伪造日期。主页聚合缓存只有所涉来源 scope 全部获准才可复用，并随响应暴露关键阻断原因。
- `tests/test_market_intelligence.py`：合成数据用例显式注入测试许可；新增未授权市场云图缓存不复用、未登记盘口异动不请求的待运行边界用例。未运行。
- 静态检查：本次修改涉及的 18 个 Python 源码/测试文件通过 `ast.parse` 语法解析；未运行 pytest/unittest、回测、benchmark、真实请求或构建。
- 上述实现和回归用例仅完成代码落地/静态检查准备，未运行目标测试、真实请求或构建；因此不构成预测准确率、来源授权或发布验收。

本轮新增文件 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `analysis/event_analyzer.py` | `3F2356665FB85460BDD291B5C637920D07B34ABC97EB04E90BD8FACA5301EDDD` |
| `analysis/professional_stock_analyzer.py` | `204D58230AAB631BB66575B4A80DB121AEEAF2DA51DD6151C5ECE1EB971379B4` |
| `analysis/optimized_opportunity_discovery.py` | `8B6EF8DC9105860E2114E0C399E2CBD6CDE9B18B28A1FFB4D39A205F47832B15` |
| `tests/test_research_collectors_source_rights_boundary.py` | `86F108F166D9435F74938F63A75B6F2B61529DED73A94D7944B8FACED09B7FAA` |
| `webui/services/implementation_status.py` | `31831B01F48B6615D43C6EA83C8E9F4C963A9C215EE7DECEF762568B38A85372` |
| `data_store/ohlcv_fetch.py` | `BDE5C7423DE2B6BAEE4187A921EAA7D09CFFB1BD85D162530E5605395CC6F079` |
| `data_store/efinance_fallback.py` | `433E12E9A3D77FCB8FEEF92165918CB1A36E180482828A4AD8DEC07F152BE490` |
| `webui/services/kline_service.py` | `6FDDD6339FEB14019A25E7D89C2740CC40238958CB8AE6EE81022FAFED475FF5` |
| `tests/test_efinance_fallback_adapter.py` | `C233D38F6AA53C16C29A12F5123D0DB06BE574B0E5D33264257BB00C3DAB1D08` |
| `tests/test_efinance_pinned_api_mock.py` | `73EF9B319B8D1E3779449029A96C25CFA090BA7D7307FAFAE6E866B4FE89503F` |
| `tests/test_kline_service.py` | `7CB4FA6C2C36762139CB3E653F65070CD320291ABEA49D2C0D7A9D1E73DA2A60` |
| `tests/test_short_history_degradation.py` | `72963D310C1C0413AAC11D843E755B74F5E7B97461CC60894D9686D57B49F918` |
| `analysis/advanced_analysis.py` | `2B59E36BCCA1CFA507AE28609E606594161C2C5B6B3B704112D8C915EC0238C6` |
| `webui/services/capital_rankings_service.py` | `6708C5976467E39E96F82BF744B3E1DEE6F4D4A470DEABFD7BC608139BC0E3D0` |
| `tests/test_capital_flow_db.py` | `E79ACCEBC3FE82811AEA78163C1633CE2AFFD72E510118A8933A2B4144D8FA4E` |
| `tests/test_capital_rankings_service.py` | `D3AA57CB05A5BECFB8A0843A292FF59BAFB69F57EDBEA772E941B05C7F9161FF` |
| `tests/test_capital_rankings_source_rights_boundary.py` | `8DC9058C010AF43E16005EDCC6429D37BC5747E03142F64318558350F391164B` |
| `data_store/market_daily_fetch.py` | `2FFA6031858C2EB7A3E582E9D9F81E5BE1611535A88544166661FA53139A1CBD` |
| `webui/robyn_app.py` | `960A88ADE7A783F1E33D3F571186F5B39984688865A6D78BAA879AFF14B0BF59` |
| `webui/services/market_intelligence.py` | `5EECF0CF9CDD0EAF890538422D6FF8AC016C3527215C5575171C9597F9D411C9` |
| `tests/test_market_daily_fetch.py` | `96BA5E20F306707739B524AD2F1D95489FC4506A74C0D48F08B732EA763EE3BE` |
| `tests/test_market_intelligence.py` | `846B76D70EA4F1FA8C2D3437019CF3E5407E7217B2C1CEB78685E6EBB8C0C8A6` |

### 本轮继续实现：机构数据缓存与 AkShare 末端准入（2026-10-25）

- `analysis/institutional/holders_provider.py`、`lhb_provider.py`、`survey_provider.py`：在仓储读取前检查本功能所有可能来源的 `current_review` 权利；AkShare 与 Tushare 的直连/回退在客户端获取前独立检查。权利未获批时返回 `SOURCE_RIGHTS_BLOCKED:<reason>`，不读旧库、不请求供应商。机构范围目前未在 registry 注册，故现状是安全阻断，不等同于数据可用。
- `analysis/institutional/dragon_tiger_list_provider.py`：龙虎榜单回填在交易日获取、existing-date 查询、供应商客户端和写库前检查 Tushare `dragon_tiger × snapshot`；pending 时只写阻断审计，不取数、不复用既有日期。
- `data_store/akshare_adapter.py`：为每个具体 AkShare fallback 函数声明精确来源/数据集/频率范围；逐源在创建 SDK 客户端之前检查 rights，仅把获准的函数放入 fallback chain。未知函数范围不调用；不同 fallback 不共享授权。当前 registry 未登记机构、筹码分布及 1m OHLCV 的对应来源 scope，因而均 fail-closed。
- `webui/services/stock_screener_service.py`：封住条件选股及其 `meta()` 对资金流、量化雷达、龙虎榜、量化席位仓储的直接读取绕行；scope 不获批时返回空维度/blocked 元信息，不把旧缓存展示为当前可用。
- `tests/test_akshare_adapter.py`、`test_institutional_providers.py`、`test_dragon_tiger_list_provider.py`：既有行为用例显式注入合成许可；新增 pending 时不得创建 AkShare 客户端、不得读取机构调研仓储的边界用例。测试尚未运行。
- 本轮最初的 9 个 Python 文件和随后追加的实现/待运行测试共 17 个文件执行 `ast.parse` 静态语法解析，结果 `AST_OK 17`；未运行 pytest/unittest/回测/benchmark、真实行情/模型请求、常驻任务或部署。

本轮新增文件 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `analysis/institutional/holders_provider.py` | `1D40F7BD8BF806C0762CA12F22EC793A80ED2A805960DE0A59C4475634B08FD6` |
| `analysis/institutional/lhb_provider.py` | `2F32F9E3E46D0DC08389F3579795D8C90A14DFB5FE43ADDE466901E11831A89D` |
| `analysis/institutional/survey_provider.py` | `EFF2EDFEBBEFFA37E75E04EFEAD44D6319AA96B195DE09F1FDFDB4F12ED8436A` |
| `analysis/institutional/dragon_tiger_list_provider.py` | `C5B6F44378A310FB17881759531E2A16E50B920BF3ABF4E657BF51364A6AB238` |
| `data_store/akshare_adapter.py` | `4C195F296311B7E217636A36D56372F30894749203F7642A0930CEAC3DE06B00` |
| `webui/services/stock_screener_service.py` | `84378ADF02726F46B1A013B5D0B42643A9CFB627686D1982E688C5F5318E3BA3` |
| `tests/test_akshare_adapter.py` | `27E3A91744CAF46E9B30B89DBC6E9AC9A3A34F3122A73F75F1FC6102E0830A88` |
| `tests/test_institutional_providers.py` | `BB13D0C3FFC6A74A4E0912DCD8768212FBF10E168FD92944AE52261956D60912` |
| `tests/test_dragon_tiger_list_provider.py` | `E6B0935767797E77E347233729752BA22788FABEE7CD6EEF364D77BF9A44D10E` |
| `scripts/sync_institutional_data.py` | `377CE743FB81CFB1C33AB4B1E72C7E1BA38AE0684CBBD279C66A9A3031C104F6` |
| `tests/test_sync_institutional_data.py` | `BDAE4B68B4A2EB44C5C90BF65FDB8C77AADD492E47DBA9AF7F81E81584AA3CC6` |
| `scripts/backfill_factor_history.py` | `5F906505F5B09FFC2DCCF182D107654E0CA4C4185E28A1AE61667D3251FEA3D2` |
| `analysis/financial_statements_provider.py` | `D681A7D377FAEB5AD000C9B835477085A8C3233F506D3FF1ACAB065D922796BD` |
| `webui/services/news_review_candidates_service.py` | `4EB0798EFD2F59EC3CED134E86163D30ABF9D30693BA9A614AE148B0810D387D` |
| `webui/services/overseas_exposure_service.py` | `99EFB01AA6D0AA0B1FFDA5FD2CD2F4FB677E89FC49595C3DC09FCE511905C5DF` |
| `webui/core.py` | `49D3A7A62AA4A8735804B5E01A64560483EC524E27E7564B4D752A104457EA6C` |
| `tests/test_financial_statements.py` | `54DF82B2CF6829E3C81E0EE8F32B37E3160B5E9C99AB9BA003194C5D8786347C` |

仍未闭环：需要责任人提供涵盖具体数据集、频率、用途、主体、产品/合同版本、环境、本地存储和衍生展示权的书面供应商/许可证据；registry 当前无 `institutional`、`dragon_tiger`、`chip_distribution`、`1m` 相关完整批准条目。代码已做 fail-closed 接入，但外部权利仍 pending，无法宣称来源可用或 W0 外部门通过。

- 后续静态追踪又发现 `scripts/sync_institutional_data.py` 可在权利检查前解析本地代码列表，且 `jgdy` 调用了适配器原先未定义的 key。现已在编排入口先按已选作业预检来源权利，pending 时只记 `blocked` 审计并在解析代码列表/构建 provider 前退出；补充 `jgdy → stock_jgdy_detail_em` 精确映射，其末端仍由 AkShare 准入表检查。对应单测已显式使用合成许可并增加“pending 早退”的待运行用例。该补充 11 个 Python 文件全部 `ast.parse` 通过；尚未跑业务测试。
- 同轮又封住条件选股直接读 `moneyflow_dc`/量化雷达缓存的路径；现金流 scope 未登记时 `flow` 维度 blocked，量化雷达沿用其完整多源 `_overview_rights_allowed` 组合门。
- `scripts/backfill_factor_history.py`：历史资金流、交易日历及期货回填分别在 DB 读取/请求前检查 `historical_research` 精确权利。当前 `moneyflow`、`trading_calendar`、`futures_position` 范围未完整登记，CLI 会打印明确 W0 阻断并退出；单独函数调用也重复检查，不能绕过入口。
- `analysis/financial_statements_provider.py` 与 `webui/core.py`：财务三表 AkShare/Tushare 各自验证 `fundamental × snapshot × current_review`；核心 API 在财报缓存读取前先检查权利，并只复用 provenance 明确且来源仍获准的缓存行。旧来源未知/无权时不展示。
- `webui/services/news_review_candidates_service.py` 与 `overseas_exposure_service.py`：个股资讯和海外敞口在启动后台抓取或读取 TTL 缓存前校验 Eastmoney `news`/`fundamental` 权利；供应商调用边界再次校验。拒绝时结构化返回 blocked，而不是“暂无新闻/无海外收入”。
- 新增 `test_financial_statements.py` 的显式合成许可 fixture 与 pending 缓存拒绝用例；其余新增待运行测试仍未执行。17 个涉及 Python 文件的 AST 解析已通过；这只是语法检查。


### 本轮继续实现：机会挖掘与热门股直连入口（2026-10-25）

- 静态核对：两份 Python 源码通过 `ast.parse`；核对热榜实现依赖的 Eastmoney quote/realtime、sentiment/snapshot、fundamental/snapshot、sector/snapshot 与 registry 频率名一致。未运行 pytest/unittest、回测、benchmark、构建、真实请求或监控。
- 外部权利仍待书面合同/许可证据和 registry 审批；代码门通过不代表 Eastmoney、Tushare、同花顺或其他来源获得授权。必须测试判断的适配/缓存边界将交给组长在隔离副本用 mock 与临时库验证。
- `scripts/hot_stocks_fetcher.py`：热门榜源按实际来源逐项校验 W0 scope，需同时覆盖接口实际返回的情绪排名、实时行情、资金流和基本面字段；来源未获准时不请求。各健康探测也有相同权利门，健康检查不再先于准入发 HTTP。缓存增加独立来源清单与数据摘要 sidecar；先验证 sidecar 中所有来源均获准，再读行情缓存；老缓存无来源清单、摘要不匹配、来源未知或混合来源无权均拒绝。Tushare 股票名称补充和东方财富基本面补充各自单独校验，避免借热榜许可扩展用途。
- `scripts/run_opportunity_discovery.py`：资金流、板块、超跌反弹、低位突破、指数环境各入口按具体 scope 前置校验；东财板块还要求 sector、实时 quote 及资金流范围，Tushare 板块要求资金流、sector 和交易日历范围。交易日历无法获准或请求失败时停止，不再用“工作日”推算交易日；`moneyflow_dc`、`sector_hot` 或全体候选源未取得有效结果时直接终止本轮，不静默降级到其他候选源继续分析。其余数据源回退只在自身 scope 获准后才会请求。现行 registry 未登记资金流/交易日历范围，相关维度保持 blocked，不以热度榜或本地旧数据伪装原数据源成功。
- `webui/core.py::_run_opportunity_job`：研判返回空报告且带阻断原因时，将任务标成 `failed`，结果字段保留 `blocked/reason_code/message`；不发“完成”通知，也不进入自动跟单。UI/API 不再把数据/权利阻断误显示为成功完成。
- `scripts/run_opportunity_discovery.py`：候选源取得股票但全市场新闻采集状态为 W0 `blocked` 时，在逐股评分前停止，并将新闻来源拒绝原因透传到任务失败结果；不把权利阻断转换为“新闻数为 0”后继续生成报告。
- `scripts/run_opportunity_discovery.py`：组长离线验收复现出 `source='sector_hot'` 在 Eastmoney 空结果时仍静默切到 Tushare；现已给精确来源模式增加 `allow_tushare_fallback=False`，只有 `multi` 等融合调用显式允许后才追加 Tushare 候选，且保留来源标记。该修复对应验收失败项，待组长同场景 mock 复测。
- `scripts/run_opportunity_discovery.py`：`run()` 在任何候选/资讯采集前先校验必要的大盘日线 scope；大盘环境返回 `unknown` 时、预加载在指数情绪返回“数据不足”、主指数涨跌无数值或情绪权利被拒绝时均记录阻断并在评分前退出，防止非主指数的单条数据掩盖主指数缺失、分析器的中性 50 分默认对象被继续当作有效市场事实；异常也按必要上下文缺失 fail-closed。组长待验证这些分支在候选请求、评分、报告和 WebUI 状态上的停止边界。
- `tests/test_sector_hot_candidates.py`：更新原 Tushare 来源测试为显式启用回退，并增加“默认不切源/显式允许才回退”“市场日线 rights pending 在候选调用前停止”“大盘情绪默认不足/50 分占位阻止预加载”三个回归用例；仅新增用例，未在本协调线程执行测试。
- 静态核对：三份 Python 源码通过 `ast.parse`；核对热榜实现依赖的 Eastmoney quote/realtime、sentiment/snapshot、fundamental/snapshot、sector/snapshot 与 registry 频率名一致。未运行 pytest/unittest、回测、benchmark、构建、真实请求或监控。
- 外部权利仍待书面合同/许可证据和 registry 审批；代码门通过不代表 Eastmoney、Tushare、同花顺或其他来源获得授权。必须测试判断的缓存 sidecar 先授权后读、失败终止与无静默回退边界已交组长，在隔离副本用 mock 与临时库验证。
- 静态核对：两份 Python 源码通过 `ast.parse`；核对热榜实现依赖的 Eastmoney quote/realtime、sentiment/snapshot、fundamental/snapshot、sector/snapshot 与 registry 频率名一致。未运行 pytest/unittest、回测、benchmark、构建、真实请求或监控。
- 外部权利仍待书面合同/许可证据和 registry 审批；代码门通过不代表 Eastmoney、Tushare、同花顺或其他来源获得授权。必须测试判断的适配/缓存边界将交给组长在隔离副本用 mock 与临时库验证。

本轮修改文件 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `scripts/hot_stocks_fetcher.py` | `BC7A68B2672EFBB799135B41FA2ED115D1EE2546B5868ECF3898AA32C2CCD977` |
| `scripts/run_opportunity_discovery.py` | `C67580C2E587C3AE58D4FC1EBF62126CF38ABA69E325467007B3486BFFE8D7B2` |
| `webui/core.py` | `844BAB75DC5802A5C5E18A441282956590DF5628E00FA63AA4855466E4E7BFFE` |
| `tests/test_sector_hot_candidates.py` | `77C40FD4802BCE8311E7BD7B7C089A25A28855BAB3FC5F1BE1E0D03DB1B68B79` |

### 2026-10-25：W6 FIFO 成本写入收口

- 接手的 v28 代码仅回填旧分配的成本，新的卖出分配仍未写 `cost_basis/realized_pnl`，且 `paper_trade` 用全仓均价、库存用 FIFO，产生两套成本口径。现将即时/挂单卖出统一为同一 FIFO 事务：先按可卖批次计算成本，逐分配写入成本和盈亏，成交总盈亏取同批成本，余仓均价按剩余批次重算；数量或成本不一致时整笔回滚。
- 补回 `place_order` 的信号查询漏列 `sellable_qty`，防止关联退出信号订单在读取冻结数量时崩溃；信号列表返回的 linked_fills 现附批次成本与盈亏。
- v28 草稿回填只在成本和数量可验证时计算；未知成本不转成零成本利润，分配不完整时成交盈亏保留 NULL；余仓成本只在批次数量与持仓相等时重算。本线程没有执行迁移。
- 新增 `tests/test_paper_fifo_cost_basis.py` 四个待执行 case：不同成本两批库存的即时/挂单卖出、无效成本原子回滚、旧数据回填及未知成本处理。固定基线：各 100 股在 10/20 元买入，30 元卖出 100 股；旧均价公式为 1488.455 元，新 FIFO 应为 1988.46 元，余仓成本 20.0502 元。这里的旧值是对旧源码公式的静态对照，不冒充旧版本执行结果。
- 上一项研判阻断同一源码 hash 的最终定向 mock 已由组长交回 9/9，完整出站拦截 runner 日志 `lab_tmp/w0_rights_gate_retest_20261025/logs/focused_retest_outbound_fenced.log`，1 runner / 1.57 秒 / 0 出站尝试。此前漏 mock 板块同步并发生线上请求尝试的旧 runner 作废，不计通过；这 9 项仅是工程边界检查。

| 当前冻结文件 | SHA-256 |
|---|---|
| `webui/services/paper_trading_service.py` | `191959FA1B8A31E4E9A012A04C4D10EF0D84B30151150F1777509F27F5826124` |
| `data_store/schema.py` | `29D0A208E0BCB5CF5F7D80F991C2F8E45727119A949A99A8A2910FB5215EB66E` |
| `tests/test_paper_fifo_cost_basis.py` | `44F8C96C21C71A4EF54BAF0233A532F9FEB1D6C8FB114CC89A76FBAD1A8F68E3` |

- 后续收口：卖单在 `BEGIN IMMEDIATE` 内复核证券可卖库存与信号剩余额度，扣除其他待成交卖单；挂单撤销/拒绝释放冻结，待成交再次核对信号仍开放，市价成交不能消费其他挂单已冻结的数量。
- 合并了另一会话留下的成本/滑点对账与旧批次重建，修正其在缺成本或缺库存时可能写入部分推测分配的路径；无法重建时不生成部分分配，成交盈亏为 NULL。未自动恢复该会话写权限；代码目前由主管单人持有。
- 最终完整 runner：10/10，1 Python 进程，14.06 秒，出站尝试 0；日志 `lab_tmp/w6_fifo_10case_rerun_20261025/logs/w6_fifo_10case_final.log`。覆盖 4 项 FIFO 原用例、4 项库存冻结/释放/确定性交错及 2 项旧分配重建/未知成本。首次适配器传参错误的 runner 作废；此处只记录修正夹具后的同一次完整运行。

### 2026-10-25：W1 已完成 K 线禁止实时报价改写

- 发现 `get_payload()` 的实时报价叠加可能改写当前研判或历史研究所用已完成 bar，使返回的 close/high 与不可变观察批次/哈希不一致。现仅允许 `display_history` 的日线叠加报价；分钟展示、当前研判及历史研究保持供应商原始 bar，不再发起附加 quote 调用。
- 单因素基线快照：`docs/implementation/baselines/w1_closed_bar_overlay_20261025/kline_service.py.txt`，SHA256 `6FDDD6339FEB14019A25E7D89C2740CC40238958CB8AE6EE81022FAFED475FF5`。Sina/efinance 两来源 × 六种用途/频率组合，共 12 场景；同一 runner 按相同输入运行旧新共 24 项，旧实现 2/12、新实现 12/12，4.90 秒，单 Python 进程，出站尝试 0。日志 `lab_tmp/w1_overlay_compare_rerun_20261025/logs/w1_overlay_compare_final.log`。该结果证明返回 bar 保真与展示兼容性，不证明供应商当前可用或预测准确率提升。

| 当前冻结文件 | SHA-256 |
|---|---|
| `webui/services/kline_service.py` | `48CAEF729101F09A70E177EBFD3D897E785600CF7D4D74CA206A4FBE258638A6` |
| `tests/test_kline_frozen_bar_overlay.py` | `B43360A3BCAFF5B7C8C6D3673F1C38C61334F98FD690E14CECB309C48233EEA2` |

## 回退与数据安全

1. 本次只在隔离副本落代码；尚无生产合并动作。
2. 测试前由统一验收负责人对隔离副本完整文件树生成新 SHA-256 manifest，并冻结测试输入与临时 SQLite 路径；不得使用生产数据库。
3. 应用代码回退使用隔离副本原始 `LAB_BASELINE_SHA256.csv` 恢复被改源文件，删除新增源文件；不要直接将实验改动复制到生产。
4. schema v27 一旦在真实库执行，不以“删表/降版本”回滚。执行迁移前备份数据库及 WAL 检查点；发生故障时恢复该备份，保留日志，再以修复迁移前进。当前实施阶段没有运行迁移。
5. 未确认许可时，网络取数继续阻断。任何授权落库必须由责任人核对合同原件和 SHA-256 后再变更 W0 registry；不得把 API 可达当成授权。

## 后续统一验收门

### 2026-10-25：W2 原子事务回归夹具适配

- 冻结实现首轮有效结果 11/15；另 4 项在 `_prepared_capture` 调用已移除的 `current_model_hash` 时即失败，未到业务断言。此前一批临时目录清理错误的 runner 全部作废。
- 仅更新 unit fixture：使用现有 `load_model_snapshot` 注入同一模型身份/hash，事务前初始化 input-ref 台账，并将原先早于输入 bar 的测试时钟改到 anchor 后 10 秒；租约过期仍相距 61 秒、既有原子性/回滚断言不变。测试原文件 hash `BA4B2DDA664FF6190529255AEE1DAE4981A38C1FBBA6C64C63ACE195C0168CC6` 已保存到 `docs/implementation/baselines/w2_atomic_fixture_20261025/test_intraday_capture_atomic_commit.py.txt`；更新后的文件 hash `312524D9330AC17EBF9BB413933D0906306ECE17EBCAAB89AFD8AC8D60D15653`。组长正在按同一 15 项重跑，未宣布通过。
- monitor `_persist_capture_receipt` 原先把所有协议 cutoff 强制等于 slot，而 `w3-input-availability-cutoff-v1` 合同明确以输入可得时刻 current 为 cutoff。现已按版本校验：旧协议保持 slot；新协议须与 prepared 冻结 cutoff 相同且 `slot <= cutoff <= as_of`，准入期限的 receipt 不晚于 cutoff；未知版本拒绝。回执保留实际 cutoff 及协议版本，目标 horizon 不改。8 项定向旧新对照与相关集成回归正交组长验证，未宣布通过。原 monitor 快照留存 `docs/implementation/baselines/w2_receipt_cutoff_20261025/intraday_forecast_monitor.py.txt`，hash `DCCD5A28E4F8DB9877FD52353669F376D07F4E7DA7BE280BD2E4180AB09C8D3A`。
- 修正夹具后暴露真实集成缺陷：`record_run → ensure_schema` 在 capture 回调事务中执行 `PRAGMA table_info(table)`，被既有 authorizer 拒绝。现将事务内检查改为固定表名的只读 `SELECT * LIMIT 0` 游标列信息，不放宽禁止 DDL/事务控制/带参数 PRAGMA 的保护。原实现 `42E51CE269EBAD054350249AB544C37E8A9B0508C02A392324D3004466616BDD` 留存于 `docs/implementation/baselines/w2_transaction_schema_20261025/prediction_input_ref.py.txt`；处理版 `EDC3AF67501DA7002A70130D1A8166796F2A6D90B7283688149394012EB9005A` 正在同 15 项重跑。Windows 长路径与复用测试库产生的环境错误另列，不算产品失败或通过。
- schema 修复最终同一 runner：原 `PRAGMA` 路径重现拒绝，处理版只读列检查通过，业务测试 15/15，1.58 秒，出站拦截计数 0。每项短 UUID 路径独立临时库；日志 `working/lab_tmp/w2x/logs/w2_capture_atomic_acceptance_final.log`。启动脚本语法/导入失败与此前环境错误均不计业务分母；当前通过仅覆盖原子提交、租约、回滚和夹具范围，不能代替真实 200 股采集验收。

本轮收回的工人旧任务残留改动保留且已核对停止状态：工人1没有写入；工人2修改 W2 monitor/task repository，工人3修改 W3 service/input-ref，工人4修改 W6 后由主管合并。W2/W3 以下版本仅通过静态 AST 解析，尚未纳入最近的 W1/W6 定向测试，不能沿用旧版本的通过结论；待当前 W1 单因素验收闭环后按依赖逐项审查。

### 2026-10-25：W2 持久化 horizon plan 时区等值修复（已通过隔离验收）

- cutoff 协议集成矩阵：固定 8/8；W2 monitor 真实入口集成 3/7。失败的 3 项均在成功采集后被 `stored_run_matches` 拒绝，任务转为 `invalid_payload`。保存日志 `lab_tmp/w2cutoff/logs/cutoff_protocol_integration_schema_diagnostics.log` 显示 run/证券/时槽/cutoff/input refs 均匹配，W3 返回的 horizon `target_at` 是 `+08:00`，`record_run()` 持久化时通过 `_aware()` 规范为 UTC 微秒文本。旧代码用两个字典直接比较，造成同一时刻仅因时区表示不同而不等；合法预测/采集被拒绝。
- 单因素修复：`scripts/intraday_forecast_monitor.py` 新增 `_canonical_horizon_plan()`；只把 `target_at` 解析为带时区 datetime 后按时间点相等比较，horizon 集合、target rule、state、reason 等字段仍逐项严格相等，坏值仍拒绝。没有放宽截止时间、输入引用或状态校验。
- 新增同偏移表示回归夹具：`tests/test_capture_receipt_cutoff_policy.py` 让 ledger 返回 UTC 微秒格式，prediction service 返回北京时间；接受与拒绝分支仍保持原 8 case。组长使用原串行、mock、出站拦截 runner 完成 baseline/candidate 与 7 项 integration 复测，结果见下节。
- 基线快照 `docs/implementation/baselines/w2_horizon_plan_link_20261025/intraday_forecast_monitor.py.before` SHA256 `4407E593A5839D5B6880FD7EB4E04CABDF18EBD101543357F63AC511DC103E9B`；candidate monitor SHA256 `7F518BCEBE4A2985EAD6F1D4C63B654D3FF2E4C81CEF2ED4FD145D382AB7227E`；候选 cutoff 测试 SHA256 `467B6F99BEF8B3A9F2B0D8D2225DF2CC06CD8F57723A778BA6AFBD84886D919F`。本地修改前检查未见 python/pytest 进程；真实供应商/业务准确率和五日 200 股验收不在本轮离线 runner 分母内。
- 同一轮剩余 1 项 integration fail 是 stale-cache fixture 未提供可信 timeline/range capability，系统正确 `unknown_expected_timeline` 且没有调用 provider/cache。该项属于 W1 fail-closed fixture/能力适配，不能修改为绕门；与本次 W2 timezone bug 分开，不在本次单因素修复里处理。

### 2026-10-25：集成用例对齐 current_review fail-closed 合同（已通过隔离验收）

- 复核 `kline_range_contract.py` 与 `StockKlineService.get_payload()`：`current_review` 未注入可信已完成 bar 时间线时，合同要求在供应商和缓存读取前返回 `unknown_expected_timeline`。旧 integration case 仍预期“先调用两个供应商、再用陈旧缓存兜底”，与 W0 默认待授权及 W1 缺时间线即停止的现行约束冲突；上一轮运行事实为 provider calls=0、cache reads=0，payload `source=none/available=false/records=[]`。这是测试期待过期，不是应放宽的产品门。
- 仅改 `tests/test_intraday_forecast_monitor_integration.py`：将该场景重命名为未注入可信 timeline 时的 fail-closed 验收，并断言 provider/cache 均未触达、无 K 线被用于预测、coverage 为 `unknown_expected_timeline`。未声称测试覆盖“有授权+可信时间线下的在线失败/缓存策略”；真实 provider 和 W0 权利仍未验。
- 前快照 `docs/implementation/baselines/w2_stale_guard_test_contract_20261025/test_intraday_forecast_monitor_integration.py.before` SHA256 `75C74AFD929AE3754C036982870262C034E10546484DF22A3C8E3371BE211928`；当前夹具 SHA256 `DC65ED3816A0EAFED5918D0329B0B280F9F4BEF543CED92A3475A8C4F4B5DB35`。组长的最终同runner结果：旧逻辑定向基线 6/8（两条合法协议 cutoff 被 UTC/+08 文本比较拒绝）；candidate 8/8 且合法回执字段 2/2；monitor integration 7/7。单进程 6.145 秒，temp SQLite/mock、全出站拦截，outbound=0。日志 `lab_tmp/w2cutoff/logs/w2_cutoff_monitor_final_retest.log` SHA256 `17044355EABD4D8F735580817F6B773F44A0BB2485D7FCB813B8DCBDBEDC4952`。结果只证明 cutoff 与关联状态的隔离工程合同，不是市场预测准确率、真实供应商可用性或 W2 整包验收；预测成熟样本 N=0。

| 待审查/验收版本 | SHA-256 |
|---|---|
| `scripts/intraday_forecast_monitor.py` | `4407E593A5839D5B6880FD7EB4E04CABDF18EBD101543357F63AC511DC103E9B` |
| `data_store/capture_task_repo.py` | `5AF5CA34B8A07C37D335790AB2BFAD1766823B3875A01BFDB71D95554ADF3011` |
| `webui/services/intraday_prediction_service.py` | `A232F13D2D144B0E3F37850510B3BCA0B3C894F0A8296A9BECB2D632C5DB7150` |
| `data_store/prediction_input_ref.py` | `EDC3AF67501DA7002A70130D1A8166796F2A6D90B7283688149394012EB9005A` |
| `tests/test_capture_receipt_cutoff_policy.py` | `CB74B8238E7718DBF27F41D60C8AE2D98D63185FEB1A04379AC4B83878792C37` |

执行顺序应从隔离副本的临时库和注入 mock 开始，再依赖门逐项推进：A01–A14 按原方案冻结样本、输入 hash、对照、分母和同一命令；失败按原范围修复再跑。W0/W1 的源权利和时间覆盖、W2 的真实 200 股五交易日运行、W3 的成熟标签、W4 的点时完整输入、W6 的真实 fill/成本数据分别有独立证据门。未取得这些证据时只可报告“工程实现”或“外部阻塞”，不能报预测成功率、业务验收通过或可以发布。

### 2026-10-25：W2 cutoff 集成测试时钟对齐（待组长复测）

- 组长冻结候选的 8 个 cutoff 用例处理版为 8/8；集成测试 7 项初跑 3/7。静态检查确认至少 3 项失败由 fixture 使用未来日期 2026-10-26，而 W3 `prepare_collection` 按设计使用自身可信 `datetime.now` 作新协议 cutoff/as_of，运行日为 2026-10-25，故 10/26 的接收时间被正确拒绝。生产安全门不得为迎合未来 fixture 放宽。
- 仅修正集成测试夹具：将 prediction service 的 `dt.datetime.now` 注入同一 FrozenDateTime。改前候选文件快照：`docs/implementation/baselines/w2_integration_clock_fixture_20261025/test_intraday_forecast_monitor_integration.py.before`，SHA256 `2F3750FACBE2ECA864BBC56C7B90A4131D8DAB3328ABA1284E735273CD037FFA`；处理版 SHA256 `66AD34A70E6B870B3E73D130ED4268E1577283B62F0859369B9FE032481F706B`。修改未运行测试，待组长用同一 serial runner 复测。
- 第 4 项 stale-cache fallback 的 provider call 断言与时钟问题无关，当前根因仍未确认；要求组长在 teardown 前记录 task `last_error`/`error_class` 和 `provider_calls`。本段报告不把它判作产品失败或测试通过。
- 预测效果/真实供应商/200股容量/五日运行仍没有新的业务证据；本项只验收协议与监控集成工程。
- 之后同一 integration fixture 的同一文件追加初始化 `prediction_input_ref.ensure_schema(business_conn)`，确保引用表在 monitor 写事务之前创建；这是根据首轮集成错误“prediction input reference schema must be initialized before transaction”修的测试初始化缺口，未更改产品边界。前一版夹具 SHA256 `66AD34A70E6B870B3E73D130ED4268E1577283B62F0859369B9FE032481F706B` 已保存至 `docs/implementation/baselines/w2_integration_schema_fixture_20261025/test_intraday_forecast_monitor_integration.py.before`；当前测试 fixture SHA256 `75C74AFD929AE3754C036982870262C034E10546484DF22A3C8E3371BE211928`，待组长同runner重跑并输出 receipt 子条件及逐项 last_error。该项还未验收。

### 2026-10-25：研判 API 当前日线失败显式停止（隔离验收完成）

- `DailyRangeUnavailableError` 不再被 stock-suite 服务包装成普通泛化错误：返回 `state=online_data_unavailable`、`reason_code=daily_ohlcv_unavailable`、`analysis=null`，并明确本次停止且不沿用旧研判；复权口径冲突使用独立 `adjustment_basis_conflict` 状态。
- `/api/stock-analysis-suite/:code` 对日线不可用返回 HTTP 503，对复权口径冲突返回 HTTP 409。桌面端错误解析显示服务端消息，刷新失败清空旧 suite payload。
- 组长隔离串行测试 16/16 passed；1 Python 进程、外部网络请求 0、本机 loopback 测试连接 9、pytest 5.24 秒、runner 8.424 秒。测试只证明 API/工程契约；预测质量 N=0，真实供应商/W0授权仍未验。
- 详细变更、五个目标文件哈希及逐次阻塞记录见 `docs/implementation/stock_suite_daily_data_failure_contract_2026-10-25.md`。另修正 `analysis/fundamental_data_collector.py` 第782行单层多缩进语法错误，未改变 W0 请求门。

### 2026-10-25：年度分钟回放 CLI 接线修复（定向验收通过）

- 发现 `scripts/backtest_intraday_universe_year.py` 声明支持 `replay` 命令，但该分支实际抛 `NotImplementedError`；独立本地回放实现已存在于 `scripts/replay_intraday_universe_year.py`。
- 将 CLI 的 replay 分支接到该本地实现，进程数约束为 1–16；BaoStock `fetch` 仍固定 workers=1。新增两个 mock-only 用例检查参数转发及上限，不触发回放、不读取行情文件、不请求供应商。
- 组长单进程定向验收通过 5/5（包含原 3 项 collector 用例和 2 项 replay CLI 用例），pytest 0.35 秒，runner 0.544 秒，出站尝试 0。日志：`lab_tmp/baostock_single_connection_acceptance.log`，SHA-256 `3DC57B2A126D0ACAFFDEB3361DDCC27EE7C11FFFE784C47989626BDED6437091`。这仅验证 CLI/工程合同，不构成回测结果或预测质量证据。
- 变更前/候选 SHA-256：`scripts/backtest_intraday_universe_year.py` BDF2CFF3C4ADA5AE736FB5CF5F4A566645B9936660FC6F8623CC40848CEF2579 → 8B1D627A0F7E5E5882EA2329FC7699F58C876BFD93AE745E1904D91572DFF101；`tests/test_baostock_collector_single_connection.py` 5679490B2188EC685E8C9BDF2F4F461EBFAB79F6F1288A32A26A612CF2F6BABF → 97B93E664D137EC38E8224B9CA57CD5DFC94BB73C45D5E57CA171E4DA4DDE117。

### 2026-10-25：A13 数据库导入迁移失败自动恢复（隔离验收通过）

- 对照 A13 发现整库导入已有导入前快照，但 `uploaded.backup(live)` 后若 schema migration 中途失败，会把升级错误后的部分状态留在当前连接；原快照只供人工找回，调用结果没有说明恢复状态。
- 最小实现位于 `webui/services/db_backup_service.py`：导入前快照名增加唯一后缀，避免同一分钟连续导入覆盖恢复点；灌库或迁移抛错时自动用 SQLite backup API 将导入前快照恢复至当前活连接，并返回 `rollback_restored`、失败类型与备份路径。若自动恢复失败，结果明确 `rollback_restored=false` 并保留备份定位，不假报恢复成功。
- 回归用例 `tests/test_db_backup_service.py` 覆盖迁移部分写入后抛错、原表/数据恢复、部分标记清除，以及同一分钟连续导入保留不同快照。
- 组长单 Python 进程在缩短的 lab_tmp basetemp 下运行完整文件：10/10 passed，pytest 14.30 秒，runner 14.527 秒，出站尝试 0。首轮失败由过长临时路径导致（Windows SQLite 路径 262 字符）；未改代码/测试，改用更短 lab_tmp 目录重跑后通过。日志：`lab_tmp/db_backup_service_acceptance_shortbase.log`，SHA-256 `7E91F8CF8AB806A9B8E7061EAB8323154CA100071BEBE2424950D2029978DCB8`。
- 文件冻结信息：`db_backup_service.py` 基线 `890812866AE9C95F7A5C2B8FDC5048E8839EEBC366DA0F1B0FDD617EE8B92D03` → 候选 `61EE372009B4E0FF6FE2F729029FCD5118586448D36D9008A89E3896EFBA8440`；`test_db_backup_service.py` 基线 `E755C68C7712EBF479EFEEEA98BD36E2517F04ADC1F529D241D13DF5E440CCA4` → 候选 `8E6F4D99DC438A7840919FAA40CFFB41B7EA18817B292AD516A29B3ABD91E594`。
- 本项仅验证隔离数据库导入/迁移恢复工程，不证明生产迁移或业务效果。


### 2026-10-25：W7 整库导入上传临时文件并发隔离（隔离验收通过）

- 静态检查发现 `/api/data/import` 把所有请求都写到固定系统临时路径 `kronos_import_upload.db`；并发上传可能相互覆盖或先删除对方仍在读取的文件，导致上传内容错配。
- `webui/robyn_app.py` 改用 `NamedTemporaryFile(delete=False)` 为每次请求创建唯一暂存文件，导入结束后在 `finally` 清理；暂存失败也走统一错误返回。文件创建后立即记录路径，确保写入失败时仍能清理。数据库业务导入逻辑没有改变。
- `tests/test_robyn_app.py::test_data_import_stages_each_upload_to_a_unique_temp_file` 用两个不同 payload 验证传给导入服务的是两个不同临时路径、内容各自匹配，并在返回后均清理。组长隔离单项验收 1/1 passed，单 Python 进程，pytest 3.59 秒、runner 3.906 秒，出站尝试 0。日志 `lab_tmp/robyn_data_import_staging_acceptance.log` SHA-256 `435FBFE6638947B8208921586BEC917B440F986841D548203E9907CBE2BC8A75`。
- 文件基线/候选 SHA-256：`robyn_app.py` `B784426A87E464BA13F84A00808CE5832A6998F190AC5C897DF32A16BA3D6C81` → `D1CA1B6E48E4921EB37B5D36CB7215D67BCEB8AFE373EF54278E2BE05BD5E2C3`；`test_robyn_app.py` `C7F77F0AAEC53897387894C2B007D0C8776179BA68A06D493E49A1B3FF75CA45` → `58BAB69D9F6BE6EBFA71FEF5606CE144574A44D87B653DF693E76A1B3DD0B441`。
- 本项仅验证隔离临时文件唯一性与清理，不是正式发布或市场预测验收。

### 2026-10-25：W0/W1 阻断无血缘 daily_basic 当前研判回退（待定向验收）

- 只读审计发现 `StockAnalysisSuite._augment_fundamental_from_local()` 仍会在当日基本面在线请求失败后读取旧 `daily_basic` 表补 PE/PB。该表没有逐行来源、合同版本、用途、收到时间或 payload hash；因此可能把过期/无授权来源的值伪装为当前研判输入，与 W0/W1 fail-closed 和用户“当天线上数据取不到就停止分析”的要求冲突。
- 最小修正：当前研判不再读取该旧表；保留在线基本面采集已经通过来源门返回的值，缺失字段保持缺失并记录阻断原因。未来只有逐行血缘和 W0 授权齐备后才可恢复复用。
- 定向回归将原“旧 daily_basic 补 PE/PB”预期改为：在线基本面失败时旧库不被读取，输出不带这些旧值。组长随后以冻结哈希完成该用例 1/1；本节后附验收明细。不宣称预测质量提升。
- 基线/候选 SHA-256：`analysis/stock_analysis_suite.py` `A75531F77C1BD0445D5C328059B61161181C788A97F7065E1FFFA18B9DC24AEF` → `239B44D6EAB7846D70E30AD3192C1489246A04B374FBC43CCDB2800FDA5C6D9A`；`tests/test_stock_analysis_suite.py` `B2E7EE865DE8BCC791C537F0F18F47AF342842129BE4530D4F28E637546FBBEE` → `6D94A00A46AAF2AF66088B6DBE304EC08CB2B79A3E15A15492CF022EC3899F7D`。
- 待组长单进程运行 `tests/test_stock_analysis_suite.py::test_fundamental_local_daily_basic_without_provenance_is_not_used`；只用隔离用户目录/SQLite，不触达供应商、生产库或部署。通过条件：不读取旧表、无未授权旧 PE/PB 注入、在线失败仍可明确识别。

### 2026-10-25：当前研判内存 TTL 缓存绕过在线复核（代码修复待验收）

- 复核确认 `StockAnalysisSuite.get_full_payload()` 在 180 秒 TTL 内直接返回内存中的上次完整研判，不重新执行 W1 当前日线在线校验。若上一请求成功、随后线上数据不可用，第二次请求仍可能返回旧研判，与“每次请求校验当日线上数据；线上取不到就停止且不返回之前判断”冲突。
- 最小单因素修复：`auto_fetch=True`（产品默认）不读取/写入完整研判 TTL 缓存，每次都进入既有 `_compute_full_payload()`，由 `_load_ohlcv()` 再走 `ensure_daily_with_meta(... purpose="current_review")` 的在线刷新/权限门；离线/测试模式 `auto_fetch=False` 保留 TTL 缓存。新增回归用例先模拟成功、下一请求抛 `DailyRangeUnavailableError`，要求第二次失败传播而非返回首个 payload。
- 候选改动仅 `analysis/stock_analysis_suite.py`、`tests/test_stock_analysis_suite.py`；哈希预检匹配后，组长单 Python 进程运行新用例和两个既有缓存回归，结果 3/3 passed，pytest 6.65 秒，runner 11.528 秒，网络尝试 0。日志 `lab_tmp/sw0_ttl_acceptance/ttl_acceptance.log`，SHA-256 `032B839775DA6670A063F4D3AAFE255DA84662F6D8C7B30FF0D3BD5A7A8054FC`。预测效果样本 N=0；此项只修正当前日数据失败时的服务行为，不代表准确率提升。

### 2026-10-25：W0/W1 无血缘 daily_basic 定向验收结果

- `test_fundamental_local_daily_basic_without_provenance_is_not_used`：1/1 passed；外部网络尝试 0，单 Python 进程，pytest 2.06 秒，runner 2.284 秒。验证 `legacy daily_basic reads == 0`、无旧 PE/PB 注入、在线基本面错误仍保留。日志：`lab_tmp/w0_daily_basic_gate_acceptance.log`，SHA-256 `68FDC2DA5EF5AFA632C992B1180BAF0B99BBDD5561393B65479A764060758ACF`。

### 2026-10-25：`auto_fetch=False` 离线读取边界与 W0 缓存门（待定向验收）

- 静态审计发现 `_load_ohlcv()` 完全没有使用构造参数 `auto_fetch`，离线/测试调用也进入 `ensure_daily_with_meta(current_review)` 在线刷新路径，和参数契约冲突；如果直接加本地回退，又会绕过 W0 缓存读取准入。
- 最小修复：`auto_fetch=False` 仅走本地仓储，不调用联网刷新；1d/5m 各自先根据 canonical basis 来源执行 `cache_read × current_review × ohlcv:<frequency>` 准入，pending/unknown 在读缓存前失败关闭。授权范围内无记录时返回明确“无本地数据且未请求网络”；历史行数继续经过既有最小行数门。`data_store/ohlcv_fetch.py` 增加按 frequency 解析 canonical source 的小助手，日线助手委托该实现。合成测试数据显式注入测试策略，不等于真实供应商权利。
- 候选 SHA-256：`analysis/stock_analysis_suite.py` `F5F49E577814DF80CD5BD22721C305744BDCEB4C2CBA7F63A337A0EC821064F6`；`data_store/ohlcv_fetch.py` `ACCF88ED93C911B73711D41AD8932C456F296E66E88A09C8502CD6766088DB40`；`tests/test_short_history_degradation.py` `890043869302FF456DB16BF31888A6F59D600B2313D8632875BD3A3507D06E8D`；`tests/test_ohlcv_staleness_refresh.py` `6D790FD6FD5CA02087200E6ABE3CD7945D0B5822D771D53D720D81A47DF8E26F`。组长单 Python 进程对 7 个定向 node 验收 7/7 passed，pytest 3.65 秒、runner 7.123 秒、外网尝试 0；SQLite 及全部运行目录隔离于 `lab_tmp/sw0_offline_w0_acceptance`。日志 SHA-256 `AE1D66F628D073044CFCC7DE64E544A9342B10F119A583B4DDA3E358DC0DED3D`。预测效果样本 N=0。

### 2026-10-25：W1 离线研判禁止把分钟 K 线当作日线（待定向验收）

- 静态审查发现 `StockAnalysisSuite._load_ohlcv(auto_fetch=False)` 曾读取 `1d` 与 `5m` 两个频率，再按行数选择最长 DataFrame。日线缺失时，数百根分钟 bar 可能冒充日线历史进入日线技术指标，属于频率语义错配。
- 单因素修复：此日线研判入口仅查询 `1d`；仍先执行 `cache_read × current_review × ohlcv:1d` 的 W0 gate。日线未授权或缺失时明确失败，不读取 `5m`，也不发起网络请求。分钟 K 线服务和其他调用路径未改。
- 新增待验收用例：日线为空、分钟缓存有 500 行时，断言只读取 `1d` 并以“本地日线 OHLCV 未取得”停止；合成 W0 policy 仅用于隔离测试，不代表真实授权。
- 冻结基线：`docs/implementation/baselines/w1_offline_frequency_20261025/stock_analysis_suite.py.before` SHA-256 `35A3FBA53778484AAB2A8B7305623AC693A75D2E332851B35578C1BF1EEB8B09`；`test_short_history_degradation.py.before` SHA-256 `7183A07D79451FC1744090E884A0EFC23B5BADF622AD45A9ACBE95C4FA1DCFDD`。候选：`analysis/stock_analysis_suite.py` SHA-256 `8F941829058685BFD634813544C797823FAD2A724A996CF604FCF8D2C10B619A`；`tests/test_short_history_degradation.py` SHA-256 `A54375E49DA10E1CF5D581C44012757857EFD97F74CF1B126EFDDB4429863EE8`。
- 尚未运行本项测试，交由组长按单 Python 进程、临时目录/SQLite、外部网络拦截执行新用例及同文件回归。结果仅为输入频率隔离的工程验收；预测效果分母 N=0。
- 首轮同一 runner 运行 8 个相关节点结果 7/8；唯一失败是旧用例 `test_load_ohlcv_prefers_sufficient_frequency` 仍要求 1d 仅 40 行时用 5m 100 行替代，正好固化了本次要消除的频率错配。未回退产品改动；仅把该过期测试改为断言输入仍为 40 行日线，重命名为 `test_offline_daily_analysis_keeps_daily_frequency_when_minute_history_is_longer`。修改前测试快照已保存为 `docs/implementation/baselines/w1_offline_frequency_20261025/test_short_history_degradation.py.candidate_before_legacy_expectation_fix`，SHA-256 `A54375E49DA10E1CF5D581C44012757857EFD97F74CF1B126EFDDB4429863EE8`；更新后测试候选 SHA-256 `1CB494E2CD0756633BE02B87D83AC80016C2DCE3F23C9ADB2305CC731F70B25E`。该夹具更新尚待同 runner 复测；首轮日志 `lab_tmp/sw0_offline_frequency_acceptance/offline_frequency_acceptance.log` SHA-256 `8A4FBD7440BB0639264536FBEC9C6AE29D67A216C029CD2214B70C7864290A6A`。首轮失败属于旧断言不兼容，不能称全绿或产品错误已回归通过。
- 复测完成：更新节点名称后，同一隔离 runner 的 8 个冻结相关节点 8/8 passed（含新频率隔离用例及相关旧用例）；单 Python 进程 PID 45820，pytest 2.67 秒、runner 5.779 秒、网络尝试 0。日志 `lab_tmp/sw0_offline_frequency_acceptance/offline_frequency_acceptance.log` SHA-256 `1B74F34A17AD5E97F7A8BB7724974D239725D4696E72FE839206ACF40706504A`。此前一次因 runner 引用了已改名的旧节点，pytest 收集 0 项并退出 4；已立即改用正确节点名复跑，不计入通过结果。工程频率隔离已验收；真实供应商授权、当日数据与预测效果仍未验，预测质量 N=0。

### 2026-10-25：W1 日线/分钟线频率隔离复测完成

- 更新旧测试对“分钟线替代日线”的错误期待后，组长用同一单 Python runner、临时 SQLite/隔离目录、出站拦截重跑 8 个相关节点，结果 8/8 passed；pytest 2.67 秒，runner 5.779 秒，Python 进程数 1，网络尝试 0。
- 日线研判输入频率、离线无网络和 W0 缓存授权边界均通过本轮工程回归。日志 `lab_tmp/sw0_offline_frequency_acceptance/offline_frequency_acceptance.log` SHA-256 `1B74F34A17AD5E97F7A8BB7724974D239725D4696E72FE839206ACF40706504A`。
- 第一次更新节点名后的收集命令仍引用旧名称，0 项运行；已改正名称后完整复跑，只有最终 8/8 计为验收。本结果不证明真实数据源权利、实时可用性、市场预测质量或生产发布条件；预测效果 N=0。

### 2026-10-25：W1 异步日线范围补齐 API（待统一测试）

- 新增 `POST /api/data/ensure`：仅接受 `ohlcv` / `1d`、证券代码、起止日期、显式 W0 用途及幂等键；创建持久后台 job 并返回 `202 + job_id + status_url`。相同幂等键和同参数复用既有任务，参数不同返回冲突。
- 新增 `GET /api/data/jobs/{id}`：只返回任务状态、请求范围、结构化结果/错误类别、日志和下一动作；不返回行情明细或研判结论。
- 执行委托既有 `ensure_daily_with_meta`，因此缓存读取、在线补齐与持久化继续走现有 W0 gate；只有完整水位明确为 complete 才记为 available。权限拒绝或线上不可用均保持 blocked/unavailable，不能继续研判。
- 分钟线请求在创建任务前以 `provider_capability_unavailable` 拒绝，因为目前没有可证明的股票级可信时间线和获准区间取数能力。W0 无书面许可时任务执行仍会 fail-closed；接口落地不代表数据源已获授权。
- 本段记录的是初版状态：当时幂等创建依赖进程锁并扫描最近 5000 条任务；该缺口已由后文“W1 持久任务跨实例幂等与 SQLite 连接释放”通过 SQLite `BEGIN IMMEDIATE`、全历史查找和事务提交后启动 worker 修正。仍未实现的是跨整个供应商调用链的总截止/可中止语义；单请求 timeout 或 UI 超时不能证明整个任务已停止。
- 新增 `webui/services/data_ensure_jobs.py`、Robyn 路由和 `tests/test_data_ensure_jobs.py`。用例覆盖日线成功摘要、同键复用/冲突、分钟能力拒绝、权限错误脱敏及请求校验；截至本记录更新时尚无有效测试执行结果（先前临时 runner 失败均为 0 项，不计入分母）。预测准确率分母 N=0。

### 2026-10-25：W1 补齐接口与权限状态定向验收记录

- 修复 `/api/data/ensure` 测试 double 缺少 `get(job_id)` 的夹具错误后，日线成功摘要、权限拒绝脱敏两个原失败节点通过；再与 K 线权限拒绝、无可信时间线状态节点串行复测，4/4 passed，pytest 2.59 秒，单 runner，临时目录在 `customer_api/working/lab_tmp/w0core/focused_tmp_v2`。日志 `lab_tmp/w0core/focused_w0w1_rerun_v2.log` SHA-256 `8E5CAC79F4DCBD2E9401CCADF996E4B7A14527906F696505DA44E5547450C1C0`。K 线缺可信 timeline/capability 时 `permission_state=unknown`；明确 W0 source-rights 阻断时为 `unknown_or_denied`。本地日线补齐和状态接口定向合同通过，未发真实供应商请求。
- 该定向修复候选 SHA-256：`webui/services/kline_service.py` `DD9CA2D624F1C1CC1AD2CC4A51117EF5CAF777FBC7AE93D7E7346EFAE91FB0FA`；`tests/test_kline_service.py` `470388FEF39EBF5CDB822FA5AE44F30D7495155EA9C9E5EDC9B1B5796D529CD0`；`tests/test_data_ensure_jobs.py` `DC42C038D2A10ECC27105C93E68356D81C0617513E68768D0733461A5D6E8C66`。
- 同日 W0/W1 broad regression 收集 233 项：204 passed、28 failed、1 skipped，196.60 秒。失败含缺失 efinance 依赖、manifest 测试未创建 CSV、FakeJobs 测试替身缺 `get`、旧研判回退/频率断言与 fail-closed 新合同不符，以及来源/mock/API 兼容断言问题；另有市场情报测试自身 `payload` 未定义。只有 FakeJobs 两项和 K 线权限状态遗漏已分别经 fixture 修复/产品字段补齐后定向复测通过；其余失败未闭环，不能称全套通过。原始日志 SHA-256 `F2066C72E25011EA03515872EC7432B894E460C2450A2ABD417B03D54F23B318`。
- broad log 未包含可核验的独立 guard 汇总，因此本次不据此声称网络/SQLite/子进程 guard 计数为 0；真实供应商访问和预测质量均未测，预测效果 N=0。生产未触及。
- 当前剩余项：job 幂等已通过持久化原子事务实现；后台供应商调用仍无跨整个任务链路的硬截止/可靠中止合同；分钟线仍因 trusted timeline/range capability 缺失而 fail-closed。后两项尚未实现，不能把 W1 或整份方案标为完成。
- 验收过程约束补充：组长确认 pytest 启动时观察到 Windows venv launcher + Python interpreter 两个 OS 进程（同一 pytest invocation，不满足严格的“单 OS 进程”要求）；本轮 broad log 未保存 guard 统计，因此网络/SQLite/子进程隔离只能记为未验证。后续统一验收需改用可证明单解释器进程的 runner，并将 guard 计数写入独立日志。

### 2026-10-25：W1 持久任务跨实例幂等与 SQLite 连接释放（隔离副本实现，待 pytest 回归）

- 针对异步日线补齐 API 的既有缺口：原幂等查重依赖进程锁并只扫描最近 5000 条任务，多个服务进程可能同时创建重复 job；原 `JobStore._connect()` 直接返回连接对象，`with sqlite3.Connection` 只提交/回滚、不负责关闭句柄，Windows 临时库清理可触发文件锁。
- 在 `JobStore.create_or_get_idempotent()` 内执行 `BEGIN IMMEDIATE`，在共享 SQLite 上跨实例串行化查询与插入，并遍历该 job type 的完整持久记录，不受 UI 最近任务窗口限制。`BackgroundJobService.start_idempotent()` 仅在事务确实新建 job 后启动 worker；`data_ensure_jobs` 优先走该能力并继续校验相同键的请求 hash，键复用到不同请求仍返回冲突。无该能力的轻量兼容适配器仍使用旧接口。
- 将 `JobStore._connect()` 改为关闭型 context manager：正常退出提交、异常回滚、finally 关闭连接。变更仅影响 JobStore，未变更 W0 gate、供应商调用、采集逻辑或业务预测。
- 验证：`python -m py_compile webui/services/job_store.py webui/services/background_jobs.py webui/services/data_ensure_jobs.py tests/test_data_ensure_jobs.py` 通过；独立 SQLite 冒烟测试由 2 个 JobStore 实例和 2 个并发线程竞争同一幂等键，恰好一个创建、另一方复用，持久行数为 1；测试结束临时 SQLite 文件成功清理。`pytest` 当前 Python 环境不可用（`No module named pytest`），因此没有声称 pytest 用例通过，相关定向和 JobStore 回归仍待可用测试环境执行。
- 本轮是任务存储工程可靠性改进，不是市场预测质量证据；预测准确率分母 N=0。外部供应商授权、可信分钟时间线、线上请求总截止/可中止语义、真实 200 股五日采集仍未验，W0/W1及整份方案不能据此标完成或发布。

- 本轮源码/用例 SHA-256 清单：docs/implementation/baselines/w1_idempotency_20261025.sha256。修改前未为这四个文件单独存快照，本条不提供伪造的 before hash。

### 2026-10-25：W1 补齐异步任务进度与更新时间（隔离副本实现）

- 问题：`GET /api/data/jobs/{job_id}` 虽返回状态字段，但任务运行中缺少可解释的进度阶段；JobStore 读取结果没有暴露 `updated_at`，前端/调用方无法区分陈旧状态和刚更新状态。
- 实现：JobStore 创建及原子幂等创建都写入并回传 `updated_at`；读取映射也保留该字段。日线补齐 job 在运行、成功、未完整、权限阻断和异常结束时写入结构化 progress，成功/未完整摘要只携带覆盖状态、权限状态、时间线能力、source 名称和区间，不带行情行或研判内容。状态 API 暴露 `progress` 与 `updated_at`，不暴露幂等键或请求 hash。
- 改动范围：`webui/services/job_store.py`、`webui/services/data_ensure_jobs.py`、`webui/robyn_app.py` 及三处相关测试文件。未改来源准入规则、模型、预测/评分逻辑、生产文件或部署。
- 静态验证：`python -m py_compile webui/services/job_store.py webui/services/background_jobs.py webui/services/data_ensure_jobs.py webui/robyn_app.py tests/test_data_ensure_jobs.py tests/test_job_store.py tests/test_robyn_app.py` 通过，单进程，约 1.2 秒。完整 pytest 未运行；当前解释器无 pytest，需在统一测试阶段用项目可用环境执行定向 API/JobStore 回归。此项仅为异步 API 可观测性/工程改进，不是预测质量证据，成熟预测分母 N=0。
- SHA-256 清单：`docs/implementation/baselines/w1_job_progress_20261025.sha256`。真实供应商授权、可信分钟线时间线/区间能力和真实行情效果仍未验证；不得据此宣称 W1 或整份技术方案完成。

### 2026-10-25：W1 可信 K 线时间轴加入 PIT `as_of` 水位校验（隔离实现，待回归）

- 缺口：旧 `TrustedBarTimeline` 虽要求键序列代表截至快照水位的已完成 bar，但没有携带 `as_of`；`StockKlineService` 因而无法验证 provider 返回的期望 bar 是否穿越查询截止时间。即便上游误给未来 bar，也可能被当作缺口目标去拉取。
- 实现：时间轴对象及解析结果增加 `as_of`；解析器要求权威仓储提供可规范化水位，并拒绝缺水位、非法/重复/乱序键及晚于水位的键。服务二次校验同一合同，不合格时返回 unknown/fail-closed；覆盖元数据和 K 线 payload 暴露规范化 `timeline_as_of`，供调用方审计。既有测试 fixture 显式携带水位。
- 新增待运行用例覆盖缺水位、未来键拒绝、时区规范化，以及服务层对旧/新 timeline callback 的二次验证。改动仅限时间轴合同、适配器、K 线服务和相应测试；未声称生产已有可信时间轴数据源，也未改变 W0 授权或联网行为。
- 验证：`python -m py_compile data_store/kline_range_contract.py data_store/bar_timeline_adapter.py webui/services/kline_service.py tests/test_bar_timeline_adapter.py tests/test_kline_service.py tests/test_kline_frozen_bar_overlay.py` 通过，单进程约 1.3 秒。pytest 回归尚未执行；统一测试仍需覆盖时间轴适配器、缓存读取拒绝、范围取数范围过滤和 K 线展示合同。预测效果 N=0。
- 外部阻塞仍在：没有可信的证券级交易/停牌时间轴与真实完成分钟 bar 水位仓储，也没有已确认权利的范围型分钟线 provider；因此生产路径仍应报告 unknown，不得以这次合同实现宣称分钟线覆盖完成。
- SHA-256 清单：`docs/implementation/baselines/w1_timeline_asof_20261025.sha256`。

### 2026-10-26：W0/W1 隔离整合回归

- 按当前需求修订并验证 fail-closed 回归合同：当日线上日线/分钟线校验失败不得返回旧结果；缓存展示状态与 provider 测试桩签名按真实实现断言；导入清单负向用例补建 CSV fixture。
- 单进程整合命令见 lab_tmp/w0w1_acceptance_20261026.log：**143 passed, 1 skipped, 11.87 秒**（`--basetemp` 与 SQLite fixture 均位于 `lab_tmp`）。首次未指定 basetemp 的运行不计验收。跳过项是修复存在后应跳过的 baseline-only characterization。
- 本次只改测试/fixture，不改业务实现或生产；未发出真实行情或模型请求。预测质量样本 N=0，不能据此宣称预测精度提升。
- 本轮测试文件哈希：docs/implementation/baselines/w0w1_regression_20261026.sha256。
- W0/W1 外部证据仍未闭环：真实供应商授权、可信分钟时间轴/范围能力、线上实时数据端到端及真实预测评估；W2 的真实 200 股连续 5 个交易日采集也不在本轮验证范围。项目整体仍不能据此标成全部完成或可发布。

- 验收日志 SHA-256：`9401D5D87DF0B7F210BB024CE04C7C8761FF8C4E33A4A8EDBC5DD452369C19B7`；最终测试命令、依赖隔离和输出记录在日志中。

### 2026-10-26：W1 跨供应商 deadline 的 SQLite 提交前回滚收尾

- 独立只读审查发现：provider deadline 虽在持久化前检查，但 SQLite 事务内的 observation insert/canonical upsert 可能跨过截止线后仍提交；调用方虽会拒绝返回，迟到数据仍可能落库。
- 修复：`data_store/data_coverage_repo.py` 的 `record_observation_and_merge` 增加可选 `before_commit` callback，并在同一 SQLite 事务提交前执行；抛出截止异常会回滚 observation batch 与 canonical rows。`record_observation_only` 透传该参数。`data_store/ohlcv_fetch.py` 传入当前总 deadline guard，并将超时转换为 fail-closed 错误。新增 `tests/test_ohlcv_deadline_contract.py::test_deadline_during_persistence_rolls_back_observation_and_canonical_rows`，模拟 upsert 期间预算过期并断言两表均无本轮写入。
- 验证：定向 deadline suite 8 passed、1.63 秒；合并 W0/W1 相关回归单次运行 156 passed、1 skipped、11.46 秒。日志为 `lab_tmp/w0w1_deadline_final_20261026.log`。命令、basetemp 与 SQLite 均在隔离工作目录/lab_tmp，`TUSHARE_TOKEN` 为空，无真实行情/模型请求。
- 语义边界：这是协作式总预算，不是强制杀死在途网络请求的硬墙钟 SLA。超时后不启动后续 provider、不返回迟到数据；截止检查在 SQLite commit 前使可观察到的过期事务回滚。但已发出的 HTTP/eFinance 后台线程仍无法由当前同步调用强杀；commit 调用本身若异常长阻塞，也不能承诺严格硬中止。
- 本轮仅关闭一个本地 W1 工程缺口；没有成熟预测样本（N=0），不代表预测质量提高。
- 当前外部门仍未通过：权利 registry 108/108 pending，written evidence 0、terms hash 0；W1分钟线权威 timeline/range provider 未证；W2真实200股连续5交易日和跨日恢复未运行；W3成熟标签、W4完整PIT池、W6真实成交/成本记录、W7正式集成/迁移/发布亦未验。逐项责任材料和解除条件见 `W0-W7_EXTERNAL_ACCEPTANCE_GATES_2026-10-26.md`。
- 本地实现 SHA-256：`data_store/ohlcv_fetch.py` `3813FE48D582519CB2972F30E618A669B4F7D92632BED87D3783E1BF94376312`；`data_store/data_coverage_repo.py` `CCE85E7C6C356F6A6ABC1DA173D9BC8762F72CE1A08A0D92467DD756B9DE080E`；`tests/test_ohlcv_deadline_contract.py` `A4396E8588D0B86CBD45595EC53621AC7F02D18E506B1520263A291054D1AB60`。完整清单见 `docs/implementation/baselines/w1_deadline_transaction_20261026.sha256`。

### 2026-10-26：W0–W7 离线收尾回归与独立崩溃恢复审计

- 按用户要求分成互不覆盖的收尾线：W0/W1 回归及旧断言整理；W2–W7 离线合同回归及测试漂移诊断；原方案 A05 覆盖审计与 SQLite 子进程崩溃测试。所有 pytest 串行单进程执行，SQLite、`--basetemp`、依赖覆盖和输出日志均在隔离工作副本的 `lab_tmp`；`TUSHARE_TOKEN` 为空，无真实行情、模型请求、常驻采集、迁移或部署。
- 修订的测试夹具仅对齐已实现合同：未证实接收时间预期为 `unknown`；`allow_forecast=False` 时不应记录模型哈希；分数合同 fixture 通过隔离临时市场日历/W0 policy 构造正式调用前提；旧 runner 测试名替换为现存 fail-closed 用例；capacity/response-clock fixtures 改用 `load_model_snapshot` 与 `model_snapshot` 参数。响应时钟用例补齐生产 `main()` 已有的 W3 input-ref schema bootstrap 和 service 时钟注入。未改这些工作包的业务源码。
- 新增 `tests/test_intraday_capture_process_crash_recovery.py`：两个真实子进程分别在 SQLite 事务提交前、提交后被杀；检查回滚/已提交 receipt、重启保留冻结股票池、fencing token 更新、旧 lease 被拒及重试不重复写入。首次合并运行暴露 marker helper 在“文件存在”时过早返回；已改为等待精确阶段内容 `inside_transaction` / `after_commit:True`，单独复测 2/2 passed。这是测试同步修复，不是业务代码修复。
- 首轮合并回归为 300 passed、2 skipped、9 个 subtests passed、1 failed；response-clock fixture 漏初始化 W3 表。隔离 DB task 记录显示 `journal_error: prediction input reference schema must be initialized before transaction`，正常 `main()` 路径在开采集前初始化该 schema。补上与 integration fixture 一致的初始化后，定向用例 1/1 passed。之后 A05 marker race 定向复测 2/2 passed。
- 最终同一冻结文件组 32 个测试模块、单次单 Python pytest invocation：**301 passed、2 skipped、9 个 subtests passed，64.69 秒**。命令模式：`python -m pytest -q --basetemp lab_tmp/pytest-w0w7-closeout-final2-20261026 <冻结的32个测试文件>`；完整冻结文件列表为 `docs/implementation/baselines/w0-w7_closeout_20261026.files.txt`，实际输出见 `lab_tmp/w0w7_closeout_regression_final2_20261026.log`。该组覆盖 W0/W1 取数/授权拒绝、时间轴、异步 job、W2 容量/response clock/receipt、W3 输入/预测合同、W4 PIT/决策、LLM 事实约束，以及 A05 崩溃恢复。跳过项按 pytest 标记跳过；9 个 subtests 单独统计。
- 日志只保存 pytest 摘要/进度，不含完整 argv、OS PID、环境变量快照或显式 exit-code 行；因此以冻结文件清单、命令模式和当前日志交叉审计，不把日志描述为完整运行遥测。A05 测试有意通过一个短生命周期子进程验证数据库崩溃边界；没有并行 pytest runner。
- 最终报告和变更测试 SHA-256 见 `docs/implementation/baselines/w0-w7_closeout_20261026.sha256`。两次失败运行日志保留供审计；仅最终全绿运行计作验收。
- **工程验收边界：**这是隔离测试合同的收尾，不是完整仓库全套，也没有真实供应商/生产运行或市场预测验证。成熟预测标签仍为 N=0，故准确率、预测率/成功率和研判有效性没有新结论；供应商权利、200 股连续 5 个真实交易日、W1 权威分钟 timeline/range、W4 PIT 全市场池、W6 真实订单/fill/成本及 W7 正式合并发布仍按外部门表 pending/unknown。不可宣称 W0–W7 整体完成或可发布。

### 2026-10-26：W0 pending 权利状态下的在线补齐阻断回归

- 复核 `config/source_rights_registry.json`：108 个 scope 中 108 个仍为 `pending_written_evidence`；授权证据记录 0、条款版本哈希 0。注册表 SHA-256：`2CDA0A08A876DD095EC6183FD0F9F44045AC863CCC4256BC48EF3CFAFC8F99C0`。
- 对同一隔离代码运行线上补齐准入相关回归：
  `python -m pytest -q --basetemp lab_tmp/rights-pending-fetch-guard-20261026 tests/test_capital_rankings_source_rights_boundary.py tests/test_research_collectors_source_rights_boundary.py tests/test_sector_api_source_rights_boundary.py tests/test_data_ensure_jobs.py tests/test_intraday_kline_availability_contract.py`
- 结果：**33 passed，4.72 秒，单 pytest runner**；测试使用隔离临时目录/SQLite，`TUSHARE_TOKEN` 为空，没有真实行情请求。完整日志：`lab_tmp/rights_pending_fetch_guard_20261026.log`，SHA-256 `FB9B27C086811AD7FAA4BCCADBF13493E65E796A8F384A51E6AC685863AA6A2C`。
- 结论限于工程行为：未获准来源会 fail closed，线上补齐不应继续进入分析；这不是预测成功率测试，也不是供应商在线可用性验证，预测结果分母 N=0。本轮**没有拉取或缓存行情**。
- 继续拉取数据的准入前置：数据/合规负责人须提供具体 provider 与产品、账户/被许可主体、端点及允许用途（实时/历史、分析展示、缓存/保留期限、衍生输出/训练/共享）、配额/速率限制、合同或许可文本版本。登记文件哈希并逐 scope 审核为 approved 后，才可用获批账户执行受控取数；允许联网本身不替代该授权。

### 2026-10-26：暂时隐藏 TuShare 配置入口

- 用户要求暂不使用 TuShare 取数，并将取数配置入口暂时隐藏。
- 在设置页隐藏 TuShare 配置卡（保留其 DOM，以免现有设置初始化脚本因找不到字段而报错），并从设置页副标题移除 TuShare 字样。其他数据源界面不变。
- 后端 provider / token 配置逻辑未改；W0 `pending_written_evidence` 仍 fail-closed，未批准范围不会发起 Tushare 请求。
- 本轮只做模板和页面元信息核查，没有运行测试、联网取数或启动服务；前端回归留待后续统一测试。
- 隔离候选 SHA-256：`webui/templates/desktop.html` `63389DB6C5A626BFC8AACEC2C41CDDCD549826CEF3B5CA0AD91DEBCE9CE6C9C3`；`webui/core.py` `7A5B9516CF5D6E4709D86A75A96FE316ED0037877196A9C6C7510FC85501B909`。


### 2026-10-26：用户可配置的日线行情来源优先级与失败停止

- 按用户最新要求撤销上一节“暂时隐藏 TuShare 配置入口”：TuShare 配置卡已恢复显示，设置页副标题也恢复 TuShare 数据源说明。
- 新增 `data_store/daily_source_preferences.py`：每用户配置保存在 `KRONOS_CONFIG_DIR/data_source_preferences.json`；默认顺序为东方财富 → 新浪财经 → TuShare Pro。用户可在前端为三个来源设置 1/2/3 不重复等级，服务端校验白名单、去重并补齐遗漏来源。排序只影响本地 OHLCV 取数顺序，不授予数据权限。
- `data_store/ohlcv_fetch.py` 按用户顺序逐一尝试；TuShare 默认最后。efinance 是东方财富的备用客户端，合并在东方财富等级内，不冒充独立数据平台。每个来源调用前仍经过 W0 `source_is_allowed`；被拒来源跳过。未获权来源不会因 UI 排序而放行。
- 全部已准入来源均失败时，来源元数据标记 `attempted_unavailable` 并记录尝试/跳过列表。既有 `ensure_daily_with_meta` 对当前研判要求当日新鲜数据且拒绝旧缓存；`StockSuiteService` 将 `DailyRangeUnavailableError` 转为 `online_data_unavailable`、`analysis: null`，前端 API 返回 503，不继续判断或返回旧研判。若所有来源都因 W0 未授权而未尝试，则维持权限阻断状态并停止。
- Web 设置 API 新增 `POST /api/settings/data-sources`；设置页显示当前顺序/每来源等级，并可保存个人选择。
- 验证：单进程命令 `python -m pytest -q --basetemp lab_tmp\pytest-daily-source-priority-final-20261026 tests\test_daily_source_priority.py tests\test_configuration_service.py tests\test_ohlcv_source_coverage_contract.py tests\test_stock_suite_service.py tests\test_robyn_app.py`，设置 `PYTHONPATH=lab_tmp\testdeps`，所有 KRONOS 路径指向本隔离副本的 `lab_tmp`，`TUSHARE_TOKEN` 为空；**74 passed、1 skipped，9.14 秒**。`node --check webui/static/lumo_desktop_app.js` 通过。全程使用 mock provider；未联网取行情、未启动常驻采集/部署。
- 这验证了配置、优先级、W0 skip、失败封闭与 API 合同，不代表线上供应商可用率或预测/研判准确率提升；成熟预测结果分母 N=0。W0 权利 registry 和真实 provider 权利仍由既有外部门槛控制。
- 文件 SHA-256 清单：`docs/implementation/baselines/daily_source_priority_20261026.sha256`。


### 2026-10-26：日线多来源 OHLCV 格式统一适配

- 响应用户对各平台字段/类型差异的要求，在 `data_store/ohlcv_fetch.py` 增加统一 canonicalizer：将标准英文、TuShare `trade_date/vol`、东方财富/AKShare/eFinance 常见中文列映射到 `timestamps/open/high/low/close/volume/amount`；接受 DataFrame、记录列表和包裹的 `data/result/items/rows` 响应。
- 日期按日历格式解析，特别避免把 TuShare `YYYYMMDD` 整数误当成 Unix 纳秒；支持斜杠日期。数字字符串去千分位分隔符；显式标注“成交量(手)”换算为股，“成交额(万元)”换算为元。缺失可选量额列保留为空；必需 OHLC/日期无法识别、或行值无效时拒绝坏行，合法行仍保留。若一个来源无法适配，则来源链继续下一平台。
- TuShare adapter 不再对整数日期先行调用通用 `pd.to_datetime`，改由公共适配层解析。Eastmoney 文本 klines 中单条数值损坏只丢弃该条，不再使整批来源响应异常。
- 单进程 mock 回归：`python -m pytest -q --basetemp lab_tmp\pytest-provider-schema-adapter-final-20261026 tests\test_daily_source_priority.py tests\test_ohlcv_source_coverage_contract.py tests\test_ohlcv_deadline_contract.py tests\test_stock_suite_service.py tests\test_robyn_app.py`，`PYTHONPATH=lab_tmp\testdeps`，所有 KRONOS 路径限定在隔离副本 `lab_tmp`，`TUSHARE_TOKEN` 为空；**75 passed、1 skipped，8.42 秒**。结果覆盖不同来源 schema、用户优先级、fallback、deadline、日线覆盖和分析不可用 API。`node --check webui/static/lumo_desktop_app.js` 通过。
- 没有调用线上 provider，没有新增行情记录；本次只验证格式适配与工程失败路径，不代表供应商可用性、权利门通过或预测/研判质量提升（成熟结果 N=0）。
- 文件 SHA-256：`docs/implementation/baselines/daily_ohlcv_provider_schema_adapter_20261026.sha256`。

### 2026-10-26：历史 OHLCV 的紧凑整数日期误读修复

- 本轮源码复核发现一个本地可修复的数据适配缺口：`OpportunityScorer._normalize_historical_df` 直接对日期列调用 `pd.to_datetime`。整数 `YYYYMMDD` 会被 Pandas 当作 Unix 纳秒（落在 1970 年），使历史回测/历史评分时间轴错误，可能导致排序、窗口切片及标签对齐失真；这不是供应商授权或线上可用性问题。
- 最小修复仅在该归一化入口识别 8 位紧凑日期并按 `%Y%m%d` 解析；无效日期行丢弃，若全无有效日期返回 `None`。其他 Pandas 可识别时间格式仍照常解析。未改变评分公式、阈值、现役模型或来源准入。
- 新增回归用例覆盖两个合法整数日期与一个非法日历日期，验证结果为 2026-10-23、2026-10-26 且非法行不进入数据集。
- 单进程隔离复测命令：`python -m pytest -q --basetemp lab_tmp\pytest-historical-date-normalization-20261026 tests\test_decision_score_completion_contract.py tests\test_stock_suite_historical_request_contract.py tests\test_stock_suite_historical_input_validation_v21.py`；环境中的 `PYTHONPATH`、所有 `KRONOS_*` 路径均指向本隔离副本及其 `lab_tmp`，`TUSHARE_TOKEN` 为空。结果：**8 passed，5.00 秒**。未发起真实行情/模型请求。
- 这是历史数据日期解析的工程正确性修复，不代表预测准确率、研判成功率或市场效果提升；本轮没有成熟预测标签或市场结果分母。外部验收门保持原状态。
- 文件哈希见 `docs/implementation/baselines/historical_compact_date_normalization_20261026.sha256`。

### 2026-10-26：W0 来源准入与供应商对照可行性复核

- 核对当前隔离 registry 与调用门：项目被许可主体为空；8 个来源当前均为 `pending_written_evidence`，来源合同/条款版本未核实、权利证据未登记。默认日线链是东方财富直连 → Sina → TuShare Pro；efinance 只是东方财富备用传输客户端。AKShare 是聚合客户端，逐函数映射到实际上游来源并由 W0 gate 校验，不是一个可统一放行的独立行情源。分钟接口目前映射到 Sina / 东方财富 `ohlcv/1m`，registry 没有对应 `1m` scope，因此保持拒绝。
- 只读审查未发现可安全通过代码将这些来源“授权”的本地 W0 缺口；把 pending 改成 approved 会伪造外部授权。未对任何真实 provider 发请求，也未进行各平台行情准确性、可用率、覆盖率或延迟实测。
- 离线合同验证：`test_ohlcv_source_coverage_contract.py`、`test_akshare_adapter.py`、`test_tushare_client.py`：**27 passed、1 skipped，3.66 秒**；日志 `lab_tmp/w0_provider_contract_20261026/pytest-mock-only.log`。更宽集合加入 `test_efinance_fallback_adapter.py` 后：**29 passed、1 skipped、2 failed，6.06 秒**；两项失败均为隔离 Python 环境缺少可选 `efinance` 包（`ModuleNotFoundError`），不能解释为来源不可达或行情质量差。日志 `lab_tmp/w0_provider_contract_20261026/pytest.log`。两组都只使用 mock/fixture，无网络请求。
- 后续平台对比的可执行条件：W0 登记中填写被许可主体，并为每个要对比的上游来源分别提供产品/端点、合同/API 合同版本、条款版本与文档哈希、允许用途/频率、可缓存及留存期限、配额和有效期；另按需要提供对应账号凭证。之后才能冻结股票/日期/复权口径，做低频同样本对比。跨平台差异只能衡量可用性、字段/时间覆盖、缺口/异常和相互一致性；若无权威基准数据，不得把一致性称为准确率。
- 本轮无业务代码 diff。审查文件及测试日志 SHA-256 记录见 `docs/implementation/baselines/w0_provider_rights_audit_20261026.sha256`。本条仅关闭 W0 本地实现审查，不代表外部权利授权、真实供应商可用性或预测效果通过。

### 2026-10-26：W0 离线供应商适配测试去除可选 SDK 环境依赖

- 在上一节审计中，加入 `test_efinance_fallback_adapter.py` 的离线用例曾因隔离环境未安装可选 `efinance` 包而出现 2 个 `ModuleNotFoundError`。检查确认该依赖是 lazy/optional，项目依赖清单也未声明为必装；这两个失败是测试夹具不 hermetic，不是 provider 连通或数据质量结果。
- 只改 `tests/test_efinance_fallback_adapter.py`：通过 pytest fixture 注入最小 fake `efinance` package/session/stock 表面，现有测试继续验证 TLS、超时、重试、调用参数、缓存及 W0 拒绝行为；不安装 SDK、不发网络请求、不改生产/业务适配器。
- 冻结模块组单进程复测：`python -m pytest -q --basetemp lab_tmp\pytest-w0-source-tests-hermetic-20261026 tests\test_ohlcv_source_coverage_contract.py tests\test_akshare_adapter.py tests\test_tushare_client.py tests\test_efinance_fallback_adapter.py`；`PYTHONPATH` 和 `KRONOS_*` 均指向隔离副本及其 `lab_tmp`，`TUSHARE_TOKEN` 为空。结果 **31 passed、1 skipped，3.69 秒**，退出码 0。完整输出：`lab_tmp/w0_provider_contract_hermetic_20261026.log`。
- 这是测试隔离性修复；未对真实来源执行请求，故不形成准确性、稳定性、延迟或覆盖率比较结果。供应商权利状态仍 pending，线上对比的解除条件按上一节办理。
- 文件 SHA-256 见 `docs/implementation/baselines/w0_provider_contract_hermetic_20261026.sha256`。

### 2026-10-26：BaoStock 日线历史源接入用户可配置回退链

- 用户要求启用 BaoStock 并允许客户按个人偏好选择行情平台。隔离实现把 `baostock` 加入日线源白名单及默认顺序：东方财富 → 新浪财经 → BaoStock → TuShare Pro；保留用户自定义完整优先级，`efinance` 仍并入东方财富等级，不作为独立平台计级。
- 新增日线适配器：登录后通过 `query_history_k_data_plus` 按 `sh.`/`sz.` 代码、起止日期和 `frequency="d"` 查询；使用 `adjustflag="2"` 请求前复权；处理 BaoStock cursor 的 `fields` / `get_row_data()`，再经公共 canonicalizer 转成项目 OHLCV schema。退出登录放在 `finally`。不支持北交所代码时返回空结果，允许现有回退链继续。
- Web 设置页增加 BaoStock 等级（1–4），服务端返回来源清单与默认 rank；前端等级去重校验按动态来源数执行，并显示 BaoStock 名称/顺序。现有用户配置缺 BaoStock 时由规范化自动补齐。
- W0 门禁在 SDK 导入/请求前执行；`config/source_rights_registry.json` 中 BaoStock 合同/条款仍为 unknown、`pending_written_evidence`，没有把任何权限设为批准。所有来源仍 pending 时，沿用现有“权限受阻/不可分析”API 失败闭环，不返回旧判断。`requirements.txt` 已有 baostock 依赖，本轮未改依赖清单。
- 测试文件加入 mock cursor schema、登录/登出、优先级和 fail-closed 用例；未运行业务测试，按全量实现后统一测试流程留待执行。已通过 Python AST 静态语法解析（4 个改动 Python 文件）和 `node --check webui/static/lumo_desktop_app.js`。未发真实 BaoStock、证券官网、AKShare、TuShare 或其他行情请求；没有可用率、准确性或预测质量结论。
- 兼容边界：官方 Python API 文档列出日/周/月和 5/15/30/60 分钟 K 线及 cursor 用法；本次只接日线。同步 BaoStock SDK 接口没有显式 timeout 参数，本适配器只能在调用前后配合总 deadline 检查，不能保证强制中断在途请求；W0 pending 时适配器不被调用。
- 依据：[BaoStock Python API 文档](https://github.com/zxygithub/baostock/blob/master/docs/pythonAPI.md)。
- 代码/测试 SHA-256 清单：`docs/implementation/baselines/baostock_daily_source_integration_20261026.sha256`。

### 2026-10-26：W0 权限证据登记表模板

- 本地流程复核发现，权限门与外部门槛清单已定义准入字段，但缺少可直接交给数据/合规负责人填写的单-scope 采集表，容易把 BaoStock SDK 登录、网络可达或来源排序误当成授权。
- 新增 `docs/implementation/W0_DATA_SOURCE_AUTHORIZATION_INTAKE_TEMPLATE_2026-10-26.md`，逐项收集许可主体、source/product/API 契约版本、dataset/frequency/purpose、操作权限、证据类型和哈希、核验人/时间、有效期、保留期、配额及环境；明确一个用途的授权不得推定给其他用途，并给出映射到 registry 的更新步骤。
- 本次仅新增流程文档和 SHA-256 清单；未修改 registry 或代码，BaoStock 及其他来源状态仍保持 pending；没有真实请求，也未运行业务测试。
- 文档哈希清单：`docs/implementation/baselines/w0_authorization_intake_template_20261026.sha256`。

### 2026-10-26：实测日线供应商成交量/成交额单位归一化

- 新证据（同一冻结样本：`600000`，`2026-10-23`，单股/单日）：修改前 BaoStock 返回 volume `75,592,632`、amount `726,344,395.85`；Eastmoney 返回 volume `755,926`、amount `726,344,396`；Sina 返回 volume `75,592,632`、amount `0`。OHLC 三方相同。Eastmoney volume 与另两源相差约 100 倍，Sina 的 amount 实为缺失却被适配器补成 0；因此这是格式语义缺陷，不是网络无法取数。
- 单因素修复：将仓储 OHLCV 合同明确为 volume=股、amount=元；Eastmoney 及其 efinance 客户端路径的日线量从手换算为股；TuShare 官方 `daily` 字段 `vol` 按手换算为股、`amount` 按千元换算为元；Sina/efinance 缺失的量额保留 unknown/NULL，不再制造 0。BaoStock 的实测值作为单位控制项未改。没有改来源顺序、评分、权利注册表或失败策略。
- 同样本修复后：Eastmoney volume `75,592,600`、amount `726,344,396`；Sina volume `75,592,632`、amount `NULL`；价格/日期不变。BaoStock 前测 control volume `75,592,632`、amount `726,344,395.85`。成交量差由约 100 倍缩至 32 股（约 0.00004%），金额差约 0.15 元（舍入差）。这只说明同日字段口径已对齐，不证明覆盖、长期稳定性或预测提升。
- 改动文件：`data_store/ohlcv_fetch.py`、`data_store/efinance_fallback.py`、`tests/test_daily_source_priority.py`；诊断脚本/日志及冻结前后对照保存在 `lab_tmp/w0_provider_probe_20261026.md`、`lab_tmp/w0_provider_adapter_probe_20261026.py`、`lab_tmp/w0_volume_unit_contract_check_20261026.py`、`lab_tmp/w0_volume_unit_contract_check_20261026.log`。
- 验证：`python -m py_compile data_store/ohlcv_fetch.py data_store/efinance_fallback.py tests/test_daily_source_priority.py lab_tmp/w0_provider_adapter_probe_20261026.py lab_tmp/w0_volume_unit_contract_check_20261026.py` 成功，单进程约 1.1 秒。隔离格式合同 harness 同命令单进程 **4/4 passed，约 2.9 秒**；仅 fake provider、未触网/未访问数据库。尝试的 pytest 命令因当前 Python 环境未安装 pytest（`No module named pytest`）未启动，不计为测试通过。在线 provider recheck 为一个串行进程：Eastmoney 0.69 秒、Sina 0.25 秒；另一个串行 BaoStock 探针 1.12 秒。全程一个活动测试/取数进程，无并发。
- 外部可用性：BaoStock SDK 已安装且本次单次历史请求成功；Eastmoney 和 Sina 本次单次历史请求成功。AKShare、efinance、TuShare Python 包当前解释器均未安装；TuShare token 为空，且此前用户要求暂不获取 TuShare 数据，因此均未发请求。`akshare`/`efinance` 实际可用性、TuShare 账号/接口可用性、其他股票及日期覆盖仍未测。
- W0 边界：在线探测为了按用户本轮授权主张检查传输，Eastmoney/Sina 的 W0 gate 仅在该次诊断进程内 monkeypatch 放行；BaoStock 探针直接用 SDK。隔离磁盘上的 registry 未修改，仍 108/108 scopes pending，因此正常项目调用仍会 fail-closed；此结果不能误报成应用端已在线可分析。生产目录未触及，无模型请求、无监控/部署。
- 预测质量：成熟预测/结果 N=0；无预测效果进步结论。
- 资料：TuShare 官方 A 股日线说明 `vol` 单位手、`amount` 单位千元（https://tushare.pro/document/2?doc_id=27）；efinance 日线实现采用 Eastmoney K 线接口字段（https://github.com/Micro-sheep/efinance/blob/main/efinance/common/getter.py）。
- 文件 SHA-256 清单见 `docs/implementation/baselines/w0_provider_unit_normalization_20261026.sha256`。

### 2026-10-26：隔离 WebUI 启动与 Windows 控制台编码修复

- 用户要求先把项目启动起来。首次直接启动在启动横幅处失败：Windows PowerShell 的 GBK stdout 无法编码 `🚀`，抛出 `UnicodeEncodeError`，Robyn 尚未监听端口。
- `webui/run.py` 在启动输出前将 stdout/stderr 尝试重配为 UTF-8，重配不支持时保留原流；这是启动兼容性修复。`webui/robyn_app.py` 的 startup handler 增加显式 `KRONOS_DISABLE_BACKGROUND_SERVICES=1` 安全开关；开启后跳过行情轮询、自动刷新及各后台调度器，普通运行默认行为不变。
- 缺失的 Robyn、Plotly、BeautifulSoup 依赖仅安装到 `lab_tmp/ui-venv`（system-site-packages），没有安装到全局 Python。启动时 `KRONOS_PROJECT_ROOT/USER_DIR/SQLITE_PATH/DATA_DIR/CONFIG_DIR/RESULTS_DIR/LOGS_DIR/MODELS_DIR` 全部指向隔离副本或其 `lab_tmp/ui_runtime_20261026`，`TUSHARE_TOKEN` 为空，绑定地址 `127.0.0.1:7071`，`KRONOS_DISABLE_TORCH=1`、`KRONOS_DISABLE_BACKGROUND_SERVICES=1`。
- 真实 Robyn 应用已启动，路由注册数 144；启动日志确认 `Background services disabled by environment`。本机 GET 验收：`/desktop/settings`、`/desktop/quick_review`、`/api/settings`、`/api/diagnostics/data-sources`、`/api/implementation-status` 和 `/api/model-status` 均返回 HTTP 200。页面用项目实际模板、静态资源和前端脚本，不是上一版静态预览。
- `/api/model-status` 返回 `available=false, loaded=false`：本次为 lite 隔离运行，明确禁用了 PyTorch，模型推理没有启动；因此本轮只确认 WebUI/配置页可启动，未执行股票研判、未衡量预测效果。W0 registry 的现有 fail-closed 规则保持原状，TuShare token 为空；没有启动常驻取数、未部署、未访问生产路径。
- 后端当前留在 `http://127.0.0.1:7071` 供本轮页面操作。运行环境临时目录为 `lab_tmp/ui_runtime_20261026`；专用 venv 为 `lab_tmp/ui-venv`。

### 2026-10-26：10 只股票页面分析路由冒烟

- 用户要求启动后跑 10 只股票。以 `600000, 000001, 600519, 300750, 000858, 601318, 600036, 000333, 601899, 002594` 固定样本，对本地 WebUI `/api/stock-analysis-suite/{code}` 逐个、串行发出 10 次 GET；没有 POST、下单或并行 runner。
- 结果 **0/10 可进入研判**（分母：10 个格式有效股票代码请求）。10 个全返回 HTTP 503、`state=online_data_unavailable`、`analysis=null`，统一提示“实时报价来源尚未通过 W0 权限准入，已在发起请求前停止本次研判”。单请求延迟 7–299ms，总计 403ms。路由在 provider 调用前命中本地 W0 gate；此次没有任何供应商网站请求，所以不是网站 401，也不能判断供应商可用/不可用。
- 用户已声明官方授权已取得，但隔离项目 `config/source_rights_registry.json` 仍为 `default_rights_status=pending_written_evidence`，服务读取的 scope 仍 pending。没有伪造合同/条款版本、没有绕开 gate，也没有更改注册表。需要 scope 级映射到 `quote:realtime/current_review`（eastmoney/tencent）和后续 `ohlcv/1d/current_review`。
- 本次运行仍为 `KRONOS_DISABLE_TORCH=1`，模型不可用；没有预测结果，预测效果分母 N=0。没有真实行情/日线下载、没有后台监控或生产访问。
- 完整请求列表、逐股票状态、延迟与限制见 `lab_tmp/ten_stock_analysis_gate_probe_20261026.md`。

### 2026-10-26：W0 访问模式配置与阻断诊断收尾

- 用户要求处理“配置还是写死默认”的准入逻辑。采用用户目录持久配置：书面登记模式保留原规则；负责人确认模式记录当前用户已确认授权的所选来源，只开放已登记的历史展示/当前研判及缓存。明确拒绝、未知 scope、训练/转发/分享和研究验证仍有原边界。原法律证据 registry 未被伪造或改为全部 approved。
- 设置页新增“数据源访问配置”卡片，可选模式、来源、可选主体记录并保存/撤销；GET/POST `/api/settings/source-access` 读写同一用户配置。负责人模式不要求填写未知公司名，保存真实确认角色、时间和记录ID。当前隔离实例按用户先前确认保存7个已登记网络来源；其他新环境无配置时仍用书面登记模式。
- W0 本地错误现在返回 `source_access_blocked/SOURCE_ACCESS_BLOCKED` 和逐来源原因码；交易日历缺口返回 `market_calendar_unavailable/TRADE_CALENDAR_UNCONFIRMED`，避免误报为官网未授权。原错误字符串兼容保留，结果为空时仍不返回旧分析。
- 单runner定向57项通过，guard外网/SQLite越界/子进程尝试均0。保存后同一10股10/10通过W0，到下一层交易日历检查停止（隔离日历表0行）；分析结果仍0/10，预测N=0，不声称准确率改善。
- 实现说明、范围和测试证据：`docs/implementation/W0_SOURCE_ACCESS_CONFIGURATION_2026-10-26.md`。最新哈希见 `docs/implementation/baselines/w0_source_access_configuration_20261026.sha256`。当前 WebUI 在7071运行，后台采集和模型推理保持关闭；生产未修改。

### 2026-10-27：P5 合成离线工程验收收尾

- P5 冻结候选单 runner 验收最终 **16 passed / 0 failed / 0 skipped**；pytest 1.64 秒、runner 5.387 秒，退出码 0。输入为 90 个 synthetic slots（horizon 1/2/3 各 30），不是市场效果样本。guard 汇总网络/子进程/lab 外写入均为 0，blocked paths 为空。
- 首轮 pytest 收集被 P5 自有 audit guard 误拦 Windows `\\.\nul`，0 项测试运行；第二轮 15 passed/1 failed，唯一失败是输出路径测试与 audit guard 抢先拦截的测试写法冲突。两次原始日志均保留。仅修正精确 null-device guard 与测试验证层次，没有修改预测业务源码；最终轮未重跑失败日志。
- 最终 run：`lab_tmp/p5_research_20261027/runs/P5-20261027-213310-953166eb/`；run_manifest SHA-256 `3D42B3DB6F0897BF973199046F6D3EC02A2A33EBCB2A0E7C742662F0C77CE5D9`；stdout SHA-256 `9DC5012AC677B1025293640586001E9BBFE289073E333D68FBD4E286E5AD6BC8`；guard SHA-256 `52651ACBC9ADD50EBE813D68CF9E77234F9094FCAD32E6F91B0C8E16018BE398`。
- 最终结论报告：`lab_tmp/p5_research_20261027/P5_ACCEPTANCE_FINAL_20261027.md`，SHA-256 `CBF1A27CBE28E6DF2952D6A3CCA94D9145AFEDB41F6DDF792F2B7DC52EEBB657`。
- 工程验收只覆盖本地合成合同，不代表真实行情、准确率或收益验证。可信 split attestation 未实现；`effect_status=not_confirmed`，不得宣称预测有效性已确认。W0–W7 总体状态和其余发布门不因本次 P5 包通过而改变。

### 2026-10-27：P6 Qlib 离线适配器/runner 预检脚手架验收

- 范围仅为隔离副本中的 Qlib adapter 与 runner 预检脚手架；没有接生产、没有真实行情请求、没有训练/推理模型。当前环境未安装 Qlib，runner fail-closed，模型执行状态为 `blocked_unimplemented`。
- 冻结后单次 acceptance runner：11/11 通过、0 failed、0 error、0 skipped，0.172 秒。固定合成合同覆盖日收益 90 个时槽（horizon 1/2/3 各 30）及横截面排序 30 个时槽；不是市场样本。guard 网络/子进程/保护路径写入均为 0，blocked paths 为空。
- 两条 run record 验证依赖不可用时终止；损坏 OHLCV 横截面样例 requested 30、rejected 10、blocked 20、outputs 0。另有一条实验室内合成写记录失败日志。此结果证明 fail-closed/记录合同，不证明模型效果。
- `effect_status=not_confirmed`；无准确率、预测率或收益结论。P5 保持关闭，P5 文件未修改。
- 最终报告：`lab_tmp/p6_qlib_20261027/P6_ACCEPTANCE_FINAL_20261027.md`。冻结清单、运行 manifest、输出、guard 摘要和逐次 run records 位于 `lab_tmp/p6_qlib_20261027/`。源码/测试/评审 SHA-256 及验收边界见最终报告。
