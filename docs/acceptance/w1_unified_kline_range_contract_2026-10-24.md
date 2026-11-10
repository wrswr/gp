# W1 统一日线与图表 K 线范围合同验收说明（实现阶段）

日期：2026-10-24  
范围：仅隔离副本 `customer_api/working`；生产目录 `E:\lumo-trade` 未修改。  
测试状态：**未测试**。实现阶段没有运行 pytest、unittest、回测、benchmark 或真实行情请求。

## 目标与边界

让日线 OHLCV 和 K 线图使用相同的用途枚举、来源准入与缺口规划约定：先查同口径本地覆盖；只有日历能证明期望交易日后才按缺口补数；写入继续走不可变 observation 与复权口径保护；相同完整请求可复用缓存。`display_history` 可表达旧数据及缺失范围；`current_review` 强制刷新最后一个期望交易日，缺少日历、权限、在线数据或完整覆盖时停止，不回退成旧数据。

没有确认数据源授权前，来源必须经过 W0 `source_rights_gate`。W0 登记表当前所有市场数据源仍是 `pending_written_evidence`，因此本隔离副本的真实请求按预期被拒绝；没有尝试绕过。

## 接口

- `data_store.kline_range_contract.validate_purpose(purpose)`：只接受 `display_history`、`current_review`、`historical_research`、`prospective_validation`。
- `source_is_allowed(...)`：先调用 `w0_source_policy`，再由其委托 `data_store.source_rights_gate.check_source_rights`；仅 W0 明确批准后，才继续要求可选的调用方 `source_policy(request)` 明确允许。注入回调只能进一步收窄，不能覆盖 W0 的 pending/deny。来源、用途、数据集、频率都精确传递；`None`、异常、pending 和 unknown 一律 deny。
- 来源合同版本：当前隔离副本 W0 的 `check_source_rights(source_id, dataset, purpose, *, frequency, operations, at, registry_path)` 没有调用方版本参数。它从来源登记项读取 `source_contract_version`，拒绝空值/`unknown`，并要求书面 evidence 中的同名字段精确一致。W1 不臆造上游 API 版本，也不改 W0；因此当前已覆盖的是登记版本与证据匹配，尚未覆盖“每次 provider 响应实际合同版本”核验。
- `missing_key_runs(expected_keys, available_keys)`：在本地权威交易日序列上输出最小连续缺口范围，不把周末或节假日当成缺口。
- `merge_records_by_timestamp(...)`：统一图表缓存的时间戳合并和重叠修订处理，较新一组胜出。
- `data_store.ohlcv_fetch.ensure_daily_with_meta(code, start, end, purpose=..., source_policy=...)` 返回 `(DataFrame, metadata)`；metadata 包含用途、交易日历覆盖、已取范围、未补缺口、来源、接收时间、权限状态、覆盖计数、填补状态、陈旧状态。
- `ensure_daily(...)` 保留原 DataFrame 形式，并增加可选 `purpose` 和 `source_policy`。
- 公开 `fetch_daily(...)` 同样会执行 W0 来源准入；内部 provider 函数只由受门禁的取数路径调用。
- `StockKlineService(..., source_policy=...)` 与 `get_payload(..., purpose=...)` 支持用途级取数。图表覆盖返回“已观察 bar 数/请求 bar 数”；没有可信的分钟 K 预期水位时将完整性标为 `unknown`，不冒充完整。

## 调用点

- `webui/core.py::_intraday_review_payload` 将 5 分钟实时研判显式标记 `purpose="current_review"`。
- `webui/core.py::_online_quote_for_analysis` 在调用 `WATCHLIST_SERVICE.quotes(...)` 之前检查实际供应商来源准入；pending/unknown 时立即 fail-closed，不调用报价服务。
- 实时报价已改为按实际 provider 准入：`_online_quote_for_analysis` 先检查 Eastmoney/Tencent 中至少一个精确 `source_id × quote:realtime × current_review` scope；`WatchlistService.quotes` 对实际 Eastmoney 请求及缺口 Tencent 回退分别再次检查对应来源，未获准的 provider 不发网络请求。registry 为两者新增四种用途的 pending scope，不代表已授权。
- 常规 `OpportunityScorer.calculate_comprehensive_score` 不再把调用方直接传入的原始 DataFrame 当作已验证当前行情；即使调用方传入非空帧也重新通过 `_fetch_historical_data` 的 W0/W1 `current_review` 门。只有 `HistoricalScorer` 显式启用离线历史输入，用于历史研究/回测，不应被在线研判入口使用。
- 基本面采集器的所有 requests/curl URL 按 Eastmoney/Tencent 实际 host 识别后，先申请 `fundamental:snapshot × current_review`；未知 host 默认阻止。Tushare Pro 的增强调用也先检查其精确来源权限。旧 `daily_basic` 表没有来源合同、接收时间和 hash，故不再供当前研判直接读取；普通 `OpportunityScorer` 忽略未带 W0 引用的调用方基本面数据，历史研究 scorer 仍保留离线入口。
- 普通图表与历史页面默认 `display_history`，保持现有调用形式兼容。
- Sina、Eastmoney/efinance、Tushare 的 K 线请求及本地日线缓存读取都走 W0 权限检查。图表/自选实时行情按实际 Eastmoney/Tencent 来源申请 `quote:realtime` scope；登记为 pending 时默认拒绝。
- 本地日线缓存仅在 provenance 能解析出来源时按原始来源检查 W0；缺少 basis 的旧数据按 unknown 拒绝用于受门禁保护的分析。
- 分钟 K 当前缓存仅支持首取或尾段重叠刷新，然后按时间戳合并、写入 K 线缓存与 observation；metadata 明确将期望 bar 时间线和 `missing_ranges` 标成 unknown/None。尚未伪造“历史缺口已补齐”。

## 变更文件

- 新增 `data_store/kline_range_contract.py`：purpose、W0 policy adapter、缺口规划、时间戳合并。
- 修改 `data_store/ohlcv_fetch.py`：本地覆盖复用、按交易日缺口补齐、元数据和 current-review fail-closed。
- 修改 `webui/services/kline_service.py`：注入来源策略、按 purpose 控制请求、禁止 current-review 使用旧缓存、记录图表覆盖状态。
- 修改 `webui/core.py`：5 分钟研判明确传入 `current_review`。
- 修改 `webui/services/watchlist_service.py` 与 `webui/core.py`：Eastmoney 与 Tencent 实时报价在各自网络请求前独立校验 W0；只有来源、数据集、用途精确获准时才请求，未获准则跳过。
- 修改 `analysis/fundamental_data_collector.py` 与 `analysis/opportunity_scorer.py`：基本面 provider请求和调用方原始基本面注入接入来源权利门；没有来源血缘的旧 daily_basic 不再进入当前评分。
- 修改 `analysis/opportunity_scorer.py` 与 `config/source_rights_registry.json`：旧式复合情绪、板块和新闻采集器可能在内部切换多个供应商，当前研判调用前会逐个核验完整候选来源集的 `dataset × snapshot × current_review` 权利；未全部书面批准时不调用复合采集器。即使来源权利以后获批，每条证据仍须提供来源、合同版本、带时区的发布时间/接收时间和 payload SHA-256，发布时间不得晚于接收时间，接收时间不得在未来，并逐条再次通过 W0；旧采集器缺少这些血缘时仍会被排除。没有来源/发布时间/接收时间血缘的调用方全市场热新闻不进入实时研判。高级 `AdvancedAnalyzer` 还会读无逐行来源血缘的资金流缓存并内部回退多个 provider，因此普通当前研判会明确跳过该复合分析；历史研究子类保留既有路径。对明确被 W0 阻断的基本面、情绪、板块、资讯、龙虎榜维度，50 分占位不参与总分，剩余原始权重按可用维度归一并记录被排除字段；评分版本已标记该语义变更。此为总分聚合变更，尚未统一测试，不能据此宣称预测质量提升。
- 修改 `config/source_rights_registry.json`：Eastmoney/Tencent 新增 `quote:realtime`，Eastmoney/Tencent/Tushare Pro 新增 `fundamental:snapshot` 来源范围，所有用途保持 `pending_written_evidence`；合同版本未知、许可主体未设置，不代表实际授权。
- 更新 `tests/test_ohlcv_source_coverage_contract.py`、`tests/test_kline_service.py`、`tests/test_intraday_kline_availability_contract.py`，为统一验收准备 mock policy/cache/缺口/陈旧拦截用例；这些用例**没有运行**。
- 更新 `tests/test_robyn_app.py`：增加 W0 报价拒绝时必须先于报价 provider 调用的回归用例；没有运行。
- 新增本文档。

## 基线记录（只代表改动前）

本轮实现前曾按当时指令运行一次定向基线：Python 3.11.5、pytest 9.1.1、单进程，`29 passed, 1 skipped`，耗时约 7.73 秒。输出和哈希在 `lab_tmp/w1_unified_kline_baseline_20261024/`。这是**改动前历史基线**，不能当作当前代码验收；当前代码尚未测试。

## 验收状态与限制

实现覆盖了用途区分、缺口规划、同范围缓存复用、来源策略回调和旧数据 fail-closed 的工程接口。覆盖和来源版本的事实仍受 W0 数据源权限、交易日历覆盖以及供应商时间戳/完整水位制约。图表缺少权威分钟 K 日历时只报告观察数量，完整性保持 unknown。

尚未完成：接入已获书面批准的数据源记录；验证真实提供方是否能按指定缺口区间返回、增量缓存是否覆盖修订；针对所有旧 OHLCV 读取者逐个迁移到 purpose 接口；统一测试、桌面运行和 UI 展示验证。上述工作不得被描述为预测准确率或投资有效性验收。

W0/W1 对接阻塞项：若要做到每次请求都显式核验供应商当前合同版本，建议后续 W0 提供 `check_source_rights(..., requested_source_contract_version=...)`；W0 应与登记项及 evidence 版本逐字匹配，缺失或不一致时拒绝。当前 W1 仅能消费 W0 登记的来源合同版本和其 evidence 裁决，实际服务端/API 版本未暴露时保持未知，不应推断通过。

分钟 K 缺口阻塞项：当前没有可证明的分钟 bar 交易时间线/水位（含交易日、午休边界、停牌/临时中断及 provider 可用覆盖）；Sina 取数接口只接收周期和条数，不提供指定时间范围补取。虽然可用交易日历推算常规交易时段，但这不能证明某股票当日应有的完整 bar 集合，也无法据此精准请求缺失子区间。因此本轮只保留首取/尾部重叠刷新、缓存持久化复用和 unknown 缺口 metadata；“按真实缺口区间补取并验证完整覆盖”未实现。解除阻塞需 W0 对应频率/用途授权、分钟交易时段/股票级 bar 水位及支持 start/end 的取数源。

W1 与 W0 汇总交付后再执行统一验收；当前没有测试结论。

## 当前文件 SHA-256

| 文件 | SHA-256 |
|---|---|
| `data_store/kline_range_contract.py` | `3AE6D98D37C4CF372E7D9F930D5E18361F94D4022DD61FFF09477A9E2360798E` |
| `data_store/ohlcv_fetch.py` | `DB3948A17903B9E15CDDAFD026805EDB360AEBAA5BFA78630CE41CECC0D9821C` |
| `webui/services/kline_service.py` | `535C0C7D7FA303607824624ED79BFF725FB830A71A909DA49D08A215DC19907E` |
| `webui/core.py` | `883BABBDE33106296E0B2859ECE1E620DC0B6D9A83F225875D9568624D8010FF` |
| `analysis/stock_analysis_suite.py` | `86390904700A90672EC5A85EB02261FC48149AF33626FE9F79BF90FCEEB461AF` |
| `analysis/opportunity_scorer.py` | `4B19F516E16E53CE34C6730D4DD25E316AB4F09D1F57E6CE9C18C7763E7FFC8E` |
| `analysis/fundamental_data_collector.py` | `4CAB1E8F1FA7C320B1C24D02DAB6CEE3D692D53065F19F1F30AFB6963858B461` |
| `analysis/historical_scorer.py` | `0FC2D2E53B91EC5E93EC29613ACE495E0CC4CF55A0E9DB2B1C2873106DB3939C` |
| `webui/services/watchlist_service.py` | `A90016B2DACB6A16F3763581798D1F36B7AFC6C9F4B7B1C4A19CF753A7788CCE` |
| `config/source_rights_registry.json` | `2CDA0A08A876DD095EC6183FD0F9F44045AC863CCC4256BC48EF3CFAFC8F99C` |
| `tests/test_ohlcv_source_coverage_contract.py` | `312AD2E93965A872771E23EEA080D19C7472679FAF4C2082D868C381FE491426` |
| `tests/test_kline_service.py` | `D501D718A0157137C068E17E578C83101197497A6E5981B8A8F150051695E20A` |
| `tests/test_intraday_kline_availability_contract.py` | `C7D1107D590816FBF8EC3456EB02E1E35D82F36CAC8B891F71BD0409C4043751` |
| `tests/test_robyn_app.py` | `1DF370B58EF38D59D803F44D417FB23ED111C41A48B2974CD7F6DE500F599A61` |

## 本次继续落地（2026-10-24，未执行测试）

- 当前研判主消费路径 `StockAnalysisSuite._load_ohlcv` 与 `OpportunityScorer._fetch_historical_data` 不再先读 SQLite/文件缓存、再在在线刷新失败后退回陈旧数据。两者统一调用 `ensure_daily_with_meta(..., purpose="current_review")`；W0 pending、日历未知、当日区间未在线取得并持久化、覆盖不完整或输入行不足时均停止该股评分/分析。

- W0 现在可接受请求侧 `source_contract_version` 并与权利登记中的来源合同版本逐字比较；不匹配或显式 unknown/pending 返回稳定拒绝码。W1 精确区间补取将 capability 的版本传入该门。条款版本仍独立核对，二者不能互相替代。
- 在线日线成功观察现在持久化供应商完整水位、发布时间和来源合同版本（仅当 provider provenance 提供值时）；缺值保留 NULL/unknown。没有增加本地接收时间来冒充 provider 水位。
- 本地 CSV 导入要求同目录 `<csv文件名>.manifest.json`，至少声明 `manifest_version=1`、`source_id`、`source_contract_version`、真实带时区 `received_at`、`adjustment_contract` 和原始 CSV `file_sha256`；导入时先过 W0，再读取 CSV 并重算摘要，不匹配即 blocked。dry-run 也走准入门。manifest 仅描述数据包，不授权来源；W0 仍逐来源/频率/历史研究用途校验。无 sidecar、无效时间、合同来源不匹配或 W0 pending 会记为 blocked，不导入。
- W6 新增 `POST /api/paper/exit-signal/:signal_id/evaluate`，只读授权来源的本地 immutable 日线观察；接口无在线回退、无实盘下单。它必须有记录的来源合同版本、目标日收盘和 `provider_complete_through` 水位，否则为 blocked/not_evaluable。缺预测/成熟标签与真实成交链时仍不能得出预测准确率或真实交易净效用。
- 新增/扩充了对应的待执行用例；按用户要求，当前只完成代码/规格落地，没有运行 pytest、unittest、回测或真实来源请求。

### 本轮追加文件 SHA-256

| 文件 | SHA-256 |
|---|---|
| `data_store/source_rights_gate.py` | `B000B57160AC9D8498FABE2A244CD47E5E825AD42A8761B6CA3DD0281D318FF0` |
| `data_store/data_coverage_repo.py` | `BBCA2C76EDA2400A4EBB9B79E016C728D356172A6B0904FC1A1C8D4E02E5B178` |
| `data_store/importers/import_ohlcv.py` | `3B92729EA0A0E5AB094E442630076848365B46D95CBC24378F5CFC034263BC14` |
| `webui/services/paper_trading_service.py` | `9BE22C9AEFAF2B584F79A279929ADACC7770C2BD4A65B6E414693277515EC69D` |
| `webui/robyn_app.py` | `3B82AFF6B3B24BF68590E3DAEE109700DACB686570F67336E2B1E4A1AEAFEC47` |
| `webui/services/implementation_status.py` | `4CE1D2B6D837B205EDF798A4E0DFB9026F6C9E94558E4AD7246F31B2205AA99E` |
| `webui/templates/desktop.html` | `EE7FED73426A564B0BC85DBA7618AFBB0AC3234E815740180870AD9EB1CE9C6E` |
| `webui/static/lumo_implementation_status.js` | `62C4DCD8C8A00E7D0135AA188166CE7832EA2C6F40E13BCFFB7136C68EEEE094` |
| `tests/test_import_ohlcv_manifest_contract.py` | `2033FAA8F9B4175CB52FA7FFCFBE47BF71EDDD37B274585AF21F5E4A498ECCC4` |
