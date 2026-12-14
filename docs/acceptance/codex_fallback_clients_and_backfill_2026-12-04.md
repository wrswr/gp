# 600460 兜底来源与补数命令清单（2026-12-04）

## 范围与结论

本文只核对仓库中已有的来源、桥接脚本和调用入口，不修改业务代码、不重启服务，也没有在本次审计中实际发起采集。上一轮 600460 页面修复结果按请求方提供的信息记录，未在这里复测线上。

当前有三个需要区分的状态：

1. 公告/财报可以用已有适配器/API触发真实来源刷新，但“抓到资料”不等于“支持依据计数增加”。
2. 平安终端已有前复权日线导出桥、资金流文件导入器和行业映射导入器；部分链路有严格的日期、复权基准和来源核验前置条件。
3. 历史换手率序列与“全市场龙虎榜查询成功、某股未上榜”的持久化负证据没有完整的现成入库命令。不能用当前换手率冒充近20日序列，也不能把空表当作 verified_empty。

下文中 2026-12-03 都是目标交易日。若相关终端导出或同日来源快照当时没有保留，不能用当前页面数据回填并伪装成当日数据。

## 一、来源兜底与客户端桥接

| 数据 | 在线/结构化来源 | 最后兜底 | 已有项目入口与位置 | 边界 |
|---|---|---|---|---|
| 日线 OHLCV | 日线来源偏好默认 Tencent、Eastmoney、Sina、BaoStock、Tushare；权限门禁可跳过来源。项目还注册了 TdxAiData SDK 来源 | 平安证券终端逐股前复权文本导出 | 平安自动导出：scripts/pingan_terminal_auto_export.ps1；校验入库：scripts/import_pingan_qfq_export.py；导出根目录默认 E:\平安证券金融终端2.0\export；共享收件箱默认 E:\lumo-trade\runtime\research\pingan_terminal_inbox | 平安文件必须明确标记“日线 前复权”，含固定字段与平安来源尾注，末日必须等于调整锚点，并与同日行情核对。原生 .盘后 文件是不复权，不能冒充 QFQ。 |
| 通达信 | data_store/tdxaidata_source.py 使用供应商文档化 TdxAiData SDK；它不是对通达信桌面私有协议的逆向 | 可用作独立行情来源/特定已知 QFQ 合同的交叉核验 | 不存在通用的“操控通达信桌面导出任意字段并自动入库”命令。scripts/import_pingan_flow_export.py 可用同日、锚定 QFQ 的通达信合同核对平安资金流，但要求先有已入库且唯一的合同 ID | 不把通达信客户端可见页面等同于可重复调用的数据 API；也不把 TDX 价格口径与平安口径直接拼接。 |
| BaoStock | BaoStock 行情适配/验证流程 | 用于日线历史补充，不是资讯或平安资金流来源 | scripts/backfill_verified_baostock_qfq.py 可对指定日、指定代码执行 QFQ 补齐；该脚本单连接，必须 --workers 1 | 它解决的是核验过的日线候选/日线末日缺口，不会补公告、龙虎榜或历史换手率表。 |
| 平安资金流 | 适配器顺序为 PingAn terminal、Eastmoney efinance | 平安终端资金流表格导出 | 入库：scripts/import_pingan_flow_export.py；适配器收件目录：runtime/research/pingan_terminal_inbox/YYYYMMDD/capital_flow/<批次目录>，或 runtime/data/intake/pingan_terminal/pingan_flow_YYYYMMDD.xls（也接受 .tsv/.txt） | 平安值是订单规模代理，不证明下单者身份。文件需要同日行情校验；若用原生平安报价文件核验，导出时间必须是该交易日收盘后至下一交易日开盘集合竞价前。错过窗口后只能使用已有且可核验的同日 QFQ 合同，不能改文件时间冒充及时采集。 |
| 行业映射/行业资金指标 | sector_api 有线上板块来源，但历史按日行业指标需 PIT 映射 | 平安 blockupdate 行业分类快照 | 映射导入：scripts/import_pingan_industry_mapping.py；来源默认 E:\平安证券金融终端2.0\blockupdate\block_industry.ini。行业指标：scripts/backfill_verified_sector_metrics.py | 映射文件 ConfigVer 的日期必须等于目标日期；构建行业指标还要求同日完整平安资金流、同日 QFQ 合同及其锚点。今天的板块归属不能冒充 12-03 的历史归属。 |
| 公告/政策 | PublicNewsDataAdapter 多源，CNINFO 官方公告会下载 static.cninfo.com.cn PDF 并尝试 pypdf 提取 | 巨潮资讯官方披露及原文 PDF；必要时查交易所官方披露原文 | API：/api/stock-analysis-suite/600460/related-news/refresh；代码：data_store/public_news_adapter.py | API 触发后返回任务状态/写入数量；不保证每条公告都能提取 PDF，也不保证自动成为方向性支持证据。资讯不需要通过平安或通达信客户端补。 |
| 财报三大表 | 东方财富 AkShare 优先，Tushare 兜底 | 可查上市公司/交易所官方定期报告原文作人工核验 | API：/api/stock/financial-statements?code=600460&force=1；代码：analysis/financial_statements_provider.py | Compose 当前将 TUSHARE_ENABLED 设为 0；容器内强制刷新主要依靠东方财富路径，Tushare 不会因有 Token 就自动启用。 |
| 龙虎榜 | 个股研判适配器合并 Eastmoney、Sina；全市场正向列表回填走 Tushare top_list | 东财/新浪可供个股查询；有授权且启用后 Tushare top_list 可写全市场上榜记录 | 个股适配器：data_store/dragon_tiger_adapter.py；Tushare 回填：analysis/institutional/dragon_tiger_list_provider.py、webui/services/capital_rankings_service.py | 个股适配器的 empty/verified_empty 是一次查询结果，不是全市场历史负证据入库。top_list 只存榜上证券，空日也没有“本次全市场抓取完整”的独立回执。Compose 当前 TUSHARE_ENABLED=0。 |

平安 UI 只读观察脚本 scripts/pingan_terminal_uia_collector.ps1 的默认输出是 runtime/research/pingan_terminal_snapshots/YYYY-MM-DD.jsonl。它只观察前台公开研究页面，不读取账户/持仓/交易页面；它不是平安资金流或公告 PDF 的通用导入器，也不把快照自动写入上述规范表。

## 二、600460 当前缺口：可跑入口和不能假称已通的部分

### 1. technical.liquidity：近20个交易日换手率

**当前代码路径**

- analysis/opportunity_scorer.py::_score_liquidity 会读取 historical_data 中的 turnover_rate，至少需要最近20条有效数据。
- 但 data_store/ohlcv_repo.py 的规范 OHLCV 只返回日期、OHLC、成交量、成交额，不含 turnover_rate。
- daily_basic 表虽然有 turnover_rate 字段，data_store/daily_basic_repo.py 将它定义为最新估值快照：较新的快照到来时会删除旧日期记录；它不能保存历史20日序列，也不应拿它作历史序列仓库。
- 当前市值/当日 2.41% 换手率不能替代历史20日真实换手率。

**结论与命令状态**

仓库没有安全的“取 600460 过去20个交易日 turnover_rate 并写成历史序列”的现成命令或客户端导入脚本。不要把历史数值写进 daily_basic_repo.upsert_df；它会按快照语义清掉更早记录。平安前复权日线导出也没有换手率字段，无法补这个因子。

Tushare 的 daily_basic 接口可提供日期序列，但本项目尚没有把这个历史字段接入正式历史仓库的链路，且 Compose 的 Tushare 开关关闭。仓库里 scripts/analyze_dongxin_institutions.py 是针对 688110.SH、日期硬编码并输出 CSV 的研究脚本，不是 600460 入库工具，不能直接拿来冒充适配器。

因此当前不能给一条诚实的现成历史入库命令。正确补齐需要新增来源适配/规范化与有来源合同的历史换手率存储，然后将该序列按交易日 join 到 liquidity 的历史输入；在那以前页面应将历史换手率项保持缺失/不准入，不应置零或复制今天值。

#### 1.1 BaoStock 日线兜底命令

当在线日线源缺少指定日、且来源权限与目标复权合同允许时，可针对士兰微单股运行：

    docker compose exec -T lumo-trade python scripts/backfill_verified_baostock_qfq.py --trade-date 2026-12-03 --codes 600460 --workers 1

该命令是日线 QFQ 核验/补尾流程，结果和逐项状态写入 runtime/research/verified_qfq_backfills/20261203/baostock_qfq_report.json；它不是平安资金流、换手率历史、公告或龙虎榜入库命令。

### 2. information_sentiment.events、支持依据 0/5：官方公告、财报、资金流

#### 2.1 触发公告和 PDF 原文采集

服务端默认端口按 compose.yaml 为本机 7070。下面是已有 API 命令；它刷新多来源关联资讯，其中包括 CNINFO 官方公告与 PDF 提取。刷新是异步任务：

    $base = 'http://127.0.0.1:7070'
    Invoke-RestMethod -Method Post -Uri "$base/api/stock-analysis-suite/600460/related-news/refresh" -ContentType 'application/json' -Body '{"force_refresh":true}'
    Invoke-RestMethod -Method Get -Uri "$base/api/stock-analysis-suite/600460/related-news/status"

CNINFO 路径会核对精确发行人代码、发布日期、static.cninfo.com.cn PDF 主机，并要求正文提取文本足够且正文含 600460，才保留可核验文本。该刷新入口没有显式 as_of 参数；它适合当前刷新，不能作为任意历史截止日的回放 API。若任务需要严格重现 2026-12-03 当时可见资讯，不能直接用 12-04 后抓到的页面当成当时已知。

#### 2.2 刷新财报三大表

    Invoke-RestMethod -Method Get -Uri "$base/api/stock/financial-statements?code=600460&force=1"

该入口优先 Eastmoney/AkShare、失败时尝试 Tushare，并把可用报表缓存到财务报表表。Compose 当前禁用 Tushare，所以上述命令实际可用的首选是 Eastmoney。报表期不等于公开披露时间；研判必须使用发布日/可用时间，不能提前让未发布报表参与历史预测。

#### 2.3 最近资金流的在线探测

容器里的适配器能按 600460 和目标交易日探测平安本地导出及 Eastmoney efinance。以下命令只输出适配器结果，不会把 Eastmoney 记录写进平安来源表：

    docker compose exec -T lumo-trade python -c "import json; from data_store.data_acquisition_adapter import acquire_dataset; r=acquire_dataset('capital_flow', {'code':'600460','trade_date':'2026-12-03'}, source_order=('pingan_terminal','eastmoney_efinance'), strategy='merge_all'); print(json.dumps({k:r.get(k) for k in ('status','record_count','records','providers')}, ensure_ascii=False, default=str))"

Eastmoney efinance 适配器只接受最近15日窗口内的订单规模净流代理；它不是平安口径，也不能直接塞入 PingAn 的 moneyflow 表伪装同源。资金流不是公告/资讯事实，现行 review_evidence 对平安终端资金观察明确不计为方向性支持/反驳；单独抓到它不会让 0/5 自动增加。

### 3. 龙虎榜：2026-12-03 全市场分页完整性与 verified_empty

#### 3.1 可直接跑的 600460 双源查询

以下命令通过现有 Eastmoney + Sina 个股适配器查询 2026-12-03，输出状态及来源完整性元数据；它是查询，不是入库：

    docker compose exec -T lumo-trade python -c "import json; from data_store.data_acquisition_adapter import acquire_dataset; r=acquire_dataset('dragon_tiger', {'code':'600460','review_day':'2026-12-03','days':1}, source_order=('eastmoney_lhb','sina_lhb'), strategy='merge_all'); print(json.dumps({k:r.get(k) for k in ('status','record_count','providers','records')}, ensure_ascii=False, default=str))"

Eastmoney 适配器会按结果页数分页，最多20页；Sina 按日期读取并对每个查询日记录成功/失败。只有两家在目标日期都成功、声明 query_complete 且无该股记录时，研判层才可以得到 verified_empty。若任一源失败/页面结构变化或分页不完整，必须保持 partial/unavailable，不能解释为“未上榜”。

#### 3.2 全市场入库现状

全市场持久列表的已有回填入口是 CapitalRankingsService.backfill → dragon_tiger_list_provider.backfill_recent → Tushare top_list(trade_date)。服务代码能接受显式 dates，但 HTTP /api/capital-rankings/backfill 只接受 days/kinds，不接受指定交易日。容器 Compose 明确 TUSHARE_ENABLED=0，因此当前环境里此回填入口会得到 Tushare unavailable，不应声称已采集成功。

即使 Tushare top_list 成功返回 0 行，现有 dragon_tiger_list 也只保存上榜行，未建立“某日全市场抓取完成”的负证据收据；它不能单凭空表给所有股票落库 verified_empty。要让 2026-12-03 全市场完整性可审计，需增加或启用能够保存日期、来源、分页总数/页数、响应状态、代码集合摘要及完成水位的采集回执；再基于完整的同日全市场集合派生某股 verified_empty。当前没有这样的单条现成落库命令。

### 4. sector_daily_metrics：2026-12-03 资金流与行业映射回填

#### 4.1 先确认输入是否真的存在

行业指标回填要求：

- 当日完整沪深主板非 ST PingAn 资金流和逐股行情核验；
- 当日行业映射快照，映射文件 ConfigVer 日期必须是 2026-12-03；
- 同日可核验 QFQ 日线合同，adjustment_anchor_date 与 2026-12-03 一致；
- 各批次的文件哈希、来源、金额单位和行数通过校验。

如果 12-03 的资金流只在本机客户端里显示、没有在当日收盘至次日开盘前导出并留存，现有 PingAn terminal adapter 的按时采集链不能把 12-04 的 UI 页面回标为 12-03。若 PingAn 终端允许导出指定历史日期，导入脚本还要求真实文件内容与同日行情/唯一 QFQ 合同对上；不能仅凭命令行参数给当前数据改日期。

#### 4.2 平安资金流文件入库

在平安终端打开公开的“资金流向/主力净流入”数据表，按终端实际支持的日期导出正式表格，文件格式限于解析器支持的 .xls/.tsv/.txt。必须确认导出文件内容代表 2026-12-03；若客户端不支持选择历史日期且当日文件没有留存，就不能把今天的表格标成 12-03。平安 UI 观察器保存的 JSONL 快照不是这个导入器接受的资金文件。

把真实的、指定 2026-12-03 的平安全市场资金流导出放进共享 intake 路径，例如：

    E:\lumo-trade\runtime\data\intake\pingan_terminal\pingan_flow_20261203.xls

在容器内先核对目标日是否存在唯一且已验证的通达信前复权合同 ID（缺少或多条都不能选一个猜）：

    docker compose exec -T lumo-trade python -c "from data_store.connection import get_conn; rows=get_conn().execute(\"SELECT DISTINCT adjustment_contract_id FROM ohlcv_observation_batch WHERE source='tongdaxin_terminal' AND dataset='ohlcv' AND frequency='1d' AND fetch_status='success' AND adjustment_contract_status='known' AND observed_end>='2026-12-03' AND json_extract(adjustment_contract_json,'$.adjustment_mode')='qfq' AND json_extract(adjustment_contract_json,'$.basis_reference')='front_adjusted_as_of_2026-12-03' AND json_extract(adjustment_contract_json,'$.parameters.adjustment_anchor_date')='2026-12-03'\").fetchall(); print([r[0] for r in rows])"

仅当结果中只有一个正确合同，且 PingAn 文件本身确为 12-03 历史流量数据时，才可以运行：

    docker compose exec -T lumo-trade python scripts/import_pingan_flow_export.py --file /data/user/data/intake/pingan_terminal/pingan_flow_20261203.xls --trade-date 20261203 --tdx-qfq-contract-id <上一步唯一合同ID> --manifest /data/user/results/data_audit/pingan_flow_20261203.json

如果实际导出是 TSV/TXT，只替换文件名。导入器会校验代码范围、重复代码、金额分项、单位、收盘价和涨跌幅一致性，并在 market_flow_daily、moneyflow_dc 两表原子写入。没有可用 QFQ 合同而又错过当日平安报价文件的时窗时，导入应失败；不要删掉核验或改日期。

#### 4.3 平安前复权日线：实际自动/手动导出和导入

自动导出脚本在 Windows 主机运行，需要平安终端已打开并登录。它会按日期和代码操作 UI，校验导出文件，再放入共享 inbox：

    pwsh -NoProfile -ExecutionPolicy Bypass -File .\scripts\pingan_terminal_auto_export.ps1 -TradeDate 20261203 -StockCodes 600460

导出根目录默认 E:\平安证券金融终端2.0\export；共享文件位于 E:\lumo-trade\runtime\research\pingan_terminal_inbox\20261203\qfq。若自动 UI 操作失败，可在平安客户端打开 600460 日线导出，选择“前复权”，设置导出截止日为 2026-12-03，保存为文本；确认文件头、字段顺序、末日和“平安金融终端”来源尾注后放入上述 inbox。不要使用原生 .盘后 文件。

由项目容器导入已暂存且有效的文件（具体文件名以目录内实际生成的文件为准）：

    docker compose exec -T lumo-trade python scripts/import_pingan_qfq_export.py --trade-date 2026-12-03 --write /data/user/research/pingan_terminal_inbox/20261203/qfq/600460_日线_前复权_20261203.txt

导入器会保存 PingAn 来源观测并扩展已核验 QFQ 历史；缺少同日参考或文件合同不符时拒收。先看自动导出结果和目录中的真实文件名，再替换命令末尾路径。

#### 4.4 行业映射快照导入

平安终端的 E: 文件不能直接被容器读取。先在 Windows 主机确认 block_industry.ini 的 ConfigVer 日期为 2026-12-03，再将该原始文件复制到项目共享 intake，例如 E:\lumo-trade\runtime\data\intake\pingan_terminal\block_industry_20261203.ini；该路径在容器中映射为 /data/user/data/intake/pingan_terminal/block_industry_20261203.ini。

先运行默认 dry-run；报告中的 snapshot_date 必须显示 2026-12-03、当日 PingAn roster/资金覆盖精确匹配、missing/ambiguous 为 0：

    docker compose exec -T lumo-trade python scripts/import_pingan_industry_mapping.py --source-file /data/user/data/intake/pingan_terminal/block_industry_20261203.ini --db /data/user/data/lumo_data.sqlite --config-dir /data/user/config

通过 dry-run 后，完全相同命令追加 --apply 入库。若 ConfigVer 不是 20261203，此文件不能作为 12-03 的 PIT 行业归属。不要用当天最新 block_industry.ini 伪造历史映射。

#### 4.5 生成行业指标

先做只读核验：

    docker compose exec -T lumo-trade python scripts/backfill_verified_sector_metrics.py --trade-date 2026-12-03 --dry-run

重点确认输出中的 PingAn flow rows、mapping rows、QFQ pairs、600460_metric 及 crosscheck_outlier_count。只有输入来源/日期/覆盖均符合目标时，才去掉 --dry-run 执行写入：

    docker compose exec -T lumo-trade python scripts/backfill_verified_sector_metrics.py --trade-date 2026-12-03

该脚本仅接受其验证过的平安资金流/行业映射合同；当前 Eastmoney 单股资金流探测不能替代全市场 PingAn 行业输入，也不能直接喂给这个脚本。

## 三、最快的执行顺序

1. 先触发关联资讯刷新和财报 force-refresh；查看任务状态与资料来源/发布日期/PDF 正文核验状态。
2. 用单股 Eastmoney/Sina 龙虎榜双源命令检查 600460 在 2026-12-03 的查询结果。把 provider 状态、query_complete、成功日期和 records 一起保留；它不写 verified_empty 到数据库。
3. 核对本地是否已存在 12-03 PingAn 全市场资金流、同日映射快照、同锚点 QFQ 合同。若三者齐全，按顺序运行映射 dry-run/apply、行业指标 dry-run/apply。
4. 历史换手率仍然是实际代码缺口：先新增/启用合规的历史序列来源和仓储接线，再跑 20 个交易日逐日核验。不要用 daily_basic 当前行或 OHLCV amount 猜换手率。
5. 没有证据的项目就保持缺失状态。任何源返回空、请求失败、权限阻断和“成功查询但未上榜”都必须分开记录。

## 四、项目路径

- 平安前复权导出与 UI 桥：scripts/pingan_terminal_auto_export.ps1
- 平安前复权核验入库：scripts/import_pingan_qfq_export.py
- 平安资金流核验/双表入库：scripts/import_pingan_flow_export.py
- 平安行业映射快照导入：scripts/import_pingan_industry_mapping.py
- 平安行业资金指标回填：scripts/backfill_verified_sector_metrics.py
- 平安页面快照观察器（不是规范导入器）：scripts/pingan_terminal_uia_collector.ps1
- 官方公告多源适配器与 CNINFO PDF：data_store/public_news_adapter.py
- 财报三大表来源：analysis/financial_statements_provider.py
- 龙虎榜双源适配器：data_store/dragon_tiger_adapter.py
- 龙虎榜全市场正向数据回填：analysis/institutional/dragon_tiger_list_provider.py
- 换手率消费逻辑：analysis/opportunity_scorer.py::_score_liquidity
- 最新 daily_basic 快照仓储：data_store/daily_basic_repo.py
- 来源权利门禁：data_store/source_rights_gate.py


