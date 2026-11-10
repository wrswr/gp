# 多日研判资格、点时数据与标签配对只读审查

日期：2026-10-22（Asia/Shanghai）  
范围：实验副本的多日批处理/资格逻辑、数据与证据生成、对应单测，以及已完成的 R2/R3/R4 验收报告。未访问生产数据库；未运行测试；未修改源码、配置、模型或数据库。本报告是本次唯一新增文件。

## 隔离与基线

- 实验副本：E:\lumo-trade-lab-20261022；依据 LAB_BASELINE.md 与 LAB_BASELINE_SHA256.csv。
- 本次审阅时，analysis/batch_processor.py、tests/test_review_admission.py、tests/test_stock_screener_service.py、webui/services/stock_push_service.py、analysis/review_evidence.py、analysis/decision_framework.py 的副本哈希均与复制基线一致。
- webui/core.py 副本与基线不同；与生产源只读比较后，唯一差异位于盘中审查 payload 的行 4111–4112（data_source、received_at），不在本次核查的多日批处理段。data_store/schema.py 的差异为盘中迁移 24/25。生产源两文件哈希仍与清单中的 source_sha256_before_copy 一致。此处只记录跨工作流文件变化；没有覆盖这些文件。
- 测试状态：本报告未运行任何测试。LAB_BASELINE.md 已记录盘中基线单测 21 passed；不等于多日测试已通过，也不代表市场表现。

## 结论摘要

**当前推荐资格门是 fail-closed 的，但它不能补出历史决策当时的数据。**当前代码要求 validated_oos、原始筛选通过、研判完整、分数/风险/覆盖率有效、短线风险门通过、至少五条有效支持依据。decision_framework.py 明确把当前 70/20/10 分数标为 research_only。缺失信息不会被安全地解释成正式推荐；当前 R2 记录也没有 eligible=true。

**生产扫描是现时快照，现有多日路径不能回放为 point-in-time 研判。**行业代表的筛查从当前行情云快照构造，ST 和涨停排除也使用该快照状态。随后批处理收集器没有 as_of/首次可得时间参数，且会读取本地最新关联资讯。core.py 对 history_start 的历史日期处理只约束市场周期的历史部分，未向逐股行情、新闻、财务或资金流采集传递同一截止点。

**1/3/5 交易日成熟标签及同样本基线配对尚未由这条生产路径生成。**现有正式任务/旧机会榜历史不能充当该策略候选的完整标签集。R2/R3/R4 已明确指出唯一决策关联、点时状态、交易日历、复权/公司行动及执行成本缺失。故目前可下结论的是数据与验收阻塞，不是预测准确率或收益高低。

## 逐项证据

### 1. 当前资格门：缺失默认不通过，规则本身保守

- webui/services/stock_push_service.py:58–100：assess_review_admission 必须同时通过沪深证券范围、原过滤通过、status == complete、有效研判分不低于配置门槛、score_validation_status == validated_oos、有效风险分不高于上限、未触发 short_heat、加权覆盖率至少 60%、五条未过期且方向为支持的依据。数字缺失/非有限会失败；未知 coverage 不假定完整。
- webui/services/stock_push_service.py:103–119：旧结果适配器仍保留“原筛选通过”和分数是否存在的边界，不会把缺少历史结果自动转成通过。
- analysis/decision_framework.py:17–24：当前评分被标为 research_only，说明 70/20/10 是研究假设，缺逐时点资讯及扣成本样本外验证，且分数不是概率。它不会自然满足上述 validated_oos 门。
- tests/test_review_admission.py:32–84：单测覆盖旧筛选通过但当前门未过、任一门失败、research_only 不进入官方榜、无效数值 fail-closed、缺 coverage 不完整。测试证明门控函数的预期，不证明历史输入完整或门槛有预测力。

**已确认：**资格门不会把缺失 score/risk/coverage/validation 状态自动放行；当前 scoring framework 未经样本外收益验证。  
**仍未知：**线上每次任务是否持久保存全部逐股“通过/未通过/未知”记录和具体原因，不能由单测覆盖推断。

### 2. 预测时点与输入可得时间：当前扫描不是历史可回放

- webui/core.py:832–847：全市场候选基于 _market_cloud_payload(limit=6000) 返回的当前 stocks，记录 provider source、trade_date；筛选只按当前证券代码前缀、ST 标志与涨停条件做 A 股范围初筛。
- webui/core.py:888–905：批处理参数记录代码、数据类型及 market snapshot 来源/日期；没有显式 decision_at、统一 feature_cutoff_at、每项输入 available_at 或候选宇宙快照哈希。
- webui/core.py:4696–4702：process_batch 接收股票代码、data_types、filter_strategy 与 skip_scoring；没有接收历史 cutoff。
- webui/core.py:4715–4733：market_calendar_context(as_of=history_start) 只给市场季节/周期上下文使用。此历史日期没有继续传入逐股采集。
- analysis/batch_processor.py:127–165、213–238：批处理走 AsyncDataCollector 当前采集路径；接口无 as_of 参数。
- analysis/batch_processor.py:297–305：整合时再读本地 latest_for_code 最新关联资讯快照，没有按决策截止时间筛记录。
- analysis/review_evidence.py:68–80：build_review_evidence(..., as_of=None) 未给 cutoff 时用当前日期。
- analysis/review_evidence.py:108–141：新闻取 publish_time/date/time，保存来源、URL、日期和证据分类，但未要求系统首次取得/可用时间。
- analysis/review_evidence.py:244–276、280–289：有效性和支持数依赖日期新鲜度；has_minimum_support 在读取时使用当前日期重新判断。它可以防过期旧证据，却不能重建历史当时已可见的新闻集合。

**已确认：**代码记录了行情云来源及交易日期等部分血缘；市场周期有一个历史日期参数。  
**已确认的限制：**此参数没有贯穿批处理的价格、证券状态、资讯、财务、资金流和证据门。仅以文章发布时间不能证明系统在该时点已取得文章。将现时扫描结果套到旧日期，会引入未来信息/幸存者风险。  
**仍未知：**供应商接口和本地资讯库对历史修订、首次推送/抓取时间、停复牌/证券状态的完整语义；本次没有访问生产数据库或外网核实。

### 3. 股票池、上市/ST/停牌/涨跌停与复权：历史资格不可还原

- webui/core.py:839–847、863–905：现时沪深候选由当前行情云行构建；当前 ST/涨停排除不能替代历史逐日状态。
- webui/core.py:4744–4749：行业代表只决定扫描优先级，代码注释要求其余筛选候选仍做个股独立研判。这是当前扫描结构的优点，但它没有使证券池成为历史 PIT 样本。
- 历史可用性依据只来自已完成验收报告，不读取数据库：R2 round2_multiday_sqlite_inventory_2026-10-21.md:58–62 记载本地行情只有日线 OHLCV，trade_calendar 为空，不能重建当时沪深全市场、退市、ST、停牌或资讯可见性。R4 round4_multiday_readiness_crossaudit_2026-10-21.md:30–34、65–68 将历史点时证券状态、公司行动/复权、交易日历和可成交性/成本列为硬阻塞。
- 范围更正：后续组领导提供的只读聚合盘点区分了 `E:\lumo-trade\data\lumo_data.sqlite` 与 `E:\lumo-trade\runtime\data\lumo_data.sqlite`。运行库确有1,081,038行日线及盘中快照，但其 `trade_calendar`、`sync_log` 均为空；先前 R2 对本地行情/日历的结论不能理解为两个 SQLite 文件所有业务表都为空。运行库同样不能据此还原交易日历谱系、数据源版本或历史证券状态，原报告关于 PIT 多日研判受阻的结论仍成立。本报告未直接访问生产库。

**已确认：**当前筛选器有现时证券前缀与 ST/涨停过滤；这不是历史规则引擎。  
**仍未知：**本地之外是否存在已获授权、含历史失效证券和逐日规则版本的数据源。即使补到历史行情，也需同时验证上市/退市生效区间、ST/板块、停复牌、涨跌停价、公司行动和首次可用时间。

### 4. 标签成熟、结果状态与冻结基线：当前链路未形成完整配对

- analysis/batch_processor.py:127–211：职责是采集、评分、过滤和汇总，没有创建 R3 的 1/3/5 交易日 outcome label。
- webui/core.py:5071–5090、5092–5106：任务可保存结果 CSV/JSON 与一个 prediction-history 快照；快照记 job_id、结果和 start/end 日期、创建时间，审查路径未见逐股唯一 decision_id、标签期限成熟状态、失败原因、冻结基线 ID 或标签数据哈希。
- R2 round2_multiday_sqlite_inventory_2026-10-21.md:37–56 的既有 SQLite 盘点报告：batch_analysis 89 行/24 代码、明确 eligible=true 为 0、eligible 缺失 35；stock_push_scan 484 行/174 代码、true 为 0、eligible 缺失 400。旧机会榜 backtest_recommendation 12 行中 11 行有 1 日毛收益、0 行有 3/5 日收益；它没有准入状态、精确决策时点或 decision ID，缺失收益的原因也不能一概视作零。
- R3 round3_multiday_candidate_ledger_spec_2026-10-21.md:27、35、44、69–79：冻结候选是每周时点按前 5 交易日收益取底部 20%，下一可交易日开盘尝试买入、持有 5 个交易日；唯一主要基线为同日同点时池等权组合，5 日为主期限，1/3 日为次要诊断，并要求按周切分及标签窗口 purge。R2/R4 说明现有数据不足以实施这些定义。
- R4 round4_multiday_readiness_crossaudit_2026-10-21.md:59–68、71–73：不能把旧机会榜与正式研判 JSON 近似配对；R3 研究方向可继续，但收益验证及正式推荐 NO-GO，直到 PIT 股票池/状态、公司行动、交易日历、执行成本、未见时间段和唯一决策标签就绪。

**已确认：**当前多日生产扫描没有在 reviewed code path 中产出按 decision ID×horizon 键控、含 pending/mature/no_trade/halted/limit_locked/missing_data 的成熟标签。  
**仍未知：**供应商价格回填的具体更新时间/修订历史；旧记录空白究竟未成熟、行情缺失、不可成交还是任务失败，R2 标明未区分。  
**公平比较条件：**候选、全部筛选通过与未通过行、冻结版正式研判输出和同一时点基线必须用相同 decision ID/证券/截止时间/标签定义配对；没有这些字段时，不能报命中率或超越基线。

### 5. 资格分母与持久化：行级理由部分可见，服务摘要不完整

- webui/core.py:5047–5057 为每个结果行计算准入并填入研判结论与未达标原因；5071–5075 将完整 result_df 交给结果保存器。
- webui/services/stock_push_service.py:241–251 将输入 candidates 经准入门筛选；253–281 对代码去重并只保留最多 MAX_SLOTS 个 fallback observation；327–337 记录总扫描数、原始过滤通过数和合格唯一代码数。
- 代码中 skipped 在 246–248 增加，但服务摘要没有单独保存被准入拒绝数量或按原因计数。last_qualified_count 是去重后的代码数，因此用 filter_pass_count 减 qualified_count 会把拒绝和重复代码混在一起。fallback 列表最多 10 行，不是完整拒绝分母。任务 CSV/JSON 可保留行级信息，但需核实它们是否被长期保留、能否按唯一决策键无损检索；R2 旧快照显示很多资格字段缺失，故当前历史分母仍不完整。

**最小审计补充：**每次扫描保存不可变 run manifest，并对扫描宇宙、原过滤通过数、准入 true/false/unknown 数、各原因互斥/并存计数、去重数、缺输入数给出明确分母；逐证券保留原始判断与原因，不只持久化 top-K。

## 最小、安全补丁提案（描述，不写源码）

1. **先闭合时间语义：**新增统一 decision_at/feature_cutoff_at 和点时输入契约；各数据源必须给 event/published/first_available/retrieved 时间及版本。只有当输入可证明 first_available_at <= cutoff 才允许历史评分。任何数据源不能提供该证明时，将 run 标记为 non_evaluable 并禁用历史推荐结论；不以现时快照回填。
2. **不可变决策台账：**在隔离的新版本中为每次决策和证券生成 decision_id，保存候选宇宙/来源/哈希、证券资格、所有评分分项/覆盖、模型/规则版本、eligible 三态及原因；所有被扫与被拒行均可追溯。保留 research_only 的现行 fail-closed 门槛，不修改生产推荐阈值。
3. **标签另表或独立记录：**按 (decision_id, horizon) 建 1/3/5 交易日标签，至少有 pending/mature/no_trade/halted/limit_locked/missing_data/delisted/invalid 状态、maturity_at、缺失原因、毛净收益、成本、基准版本及数据哈希。按 R3 仅 5 日为主比较，1/3 日不择优晋级。
4. **先补可证伪测试再接逻辑：**增加 cutoff 晚于 available_at 必须剔除/拒绝、未知证券状态进入 unknown 而非通过、未到第 N 个交易日必须 pending、同一 decision_id 下候选/基线键严格对齐、filter/review gate 各分母与原因计数可重算等测试。全程保留旧生产规则；只有独立未来日期/未查看时间段验收后再讨论晋级。

以上建议不假定当前可以用本地字段复原缺失的 PIT/成交数据，亦不建议调参或把 R3 接入正式推荐。

## 候选安全单测及精确命令（仅提案，未执行）

### 可作为最小基线候选

- tests/test_review_admission.py：纯门控函数；合成证据使用 example.com 字符串但不会访问 URL；test_recommendation_read_and_write_match_the_shared_policy 将 config/state 明确写入 tempfile.TemporaryDirectory()。执行时须把 TEMP 与 TMP 指向实验副本内临时目录。
- tests/test_stock_screener_service.py：_screen 注入行情、资金流、雷达、龙虎榜、机会分及 K 线函数；其 fixture 数据为本地合成列表。末尾的模型信号 smoke 使用合成 OHLC bars。静态检查未发现外网调用或生产服务初始化。
- tests/conftest.py:7–29 的 autouse fixture 会清除 KRONOS_CONFIG/DATA/RESULTS/LOGS/MODELS_DIR 和 TUSHARE_TOKEN，但保留 KRONOS_USER_DIR 与 KRONOS_SQLITE_PATH；命令显式固定全部路径仍有必要。-B、PYTHONDONTWRITEBYTECODE、禁插件和 cacheprovider 降低副作用。审阅未运行测试，因此建议先由任务负责人确认错峰与 basetemp 唯一性。

### 后续错峰执行命令

先确认目标 basetemp 不存在；若已存在，换一个新的 lab_tmp 子目录，不删除已有目录。下列命令按普通 pytest 顺序串行运行两文件，并将 unittest tempfile、pytest basetemp 与项目所有数据路径置于实验副本：

    $lab = 'E:\lumo-trade-lab-20261022'
    $baseTemp = Join-Path $lab 'lab_tmp\pytest-multiday-baseline-20261022'
    if (Test-Path -LiteralPath $baseTemp) { throw '选择一个新的唯一 basetemp，不要清理现有目录' }
    Set-Location -LiteralPath $lab
    $env:KRONOS_PROJECT_ROOT = $lab
    $env:KRONOS_USER_DIR = Join-Path $lab 'lab_tmp\user'
    $env:KRONOS_SQLITE_PATH = Join-Path $lab 'lab_tmp\data\lumo_data.sqlite'
    $env:KRONOS_DATA_DIR = Join-Path $lab 'lab_tmp\data'
    $env:KRONOS_CONFIG_DIR = Join-Path $lab 'lab_tmp\config'
    $env:KRONOS_RESULTS_DIR = Join-Path $lab 'lab_tmp\results'
    $env:KRONOS_LOGS_DIR = Join-Path $lab 'lab_tmp\logs'
    $env:KRONOS_MODELS_DIR = Join-Path $lab 'lab_tmp\models'
    $env:TUSHARE_TOKEN = ''
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
    $env:TEMP = Join-Path $lab 'lab_tmp'
    $env:TMP = Join-Path $lab 'lab_tmp'
    & 'E:\lumo-trade\.venv-intraday\Scripts\python.exe' -B -m pytest -p no:cacheprovider --basetemp $baseTemp -q tests\test_review_admission.py tests\test_stock_screener_service.py

该命令未执行。测试通过只验证代码行为，不能证明真实市场准确率、点时可用性、推荐收益或标签成熟。

## 阻塞与验收判断

- **硬阻塞：**无 point-in-time 股票池/状态、无决策快照与可复核的输入首次可得时间、无完整 1/3/5 标签成熟和失败状态、没有可证明未查看的历史窗口。
- **指标阻塞：**现有历史资格分母和失败原因大量缺失；旧机会榜与正式研判不能按唯一决策关联。
- **可做：**隔离单测、台账结构和输入可得时间契约设计；不需要调阈值。
- **当前裁决：**逻辑门控设计大体 fail-closed；历史预测/研判率与成本后收益仍 NO-GO。没有证据证明本轮预测准确率或研判率已有提升。
- **测试及写入状态：**不执行测试；不写源码/配置；不访问生产数据库；只新增本报告。

