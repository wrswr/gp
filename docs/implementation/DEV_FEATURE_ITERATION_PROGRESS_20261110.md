# dev 主目录功能迭代台账（2026-11-10）

范围：研判、三日预测首屏与研究支撑；量化交易链路、B1、5 分钟模型、70/20/10
不在本轮改写。所有接口默认不调用真实供应商/模型。

## 已落地增量

| 增量 | 调用链/边界 | 提交或标签 | 当前证据 |
|---|---|---|---|
| 因子来源盘点 | `GET /api/diagnostics/factor-inventory` → 纯函数盘点；不进评分 | `5594067` / `dev-factor-inventory-api-20261110` | CLI 合成输出 9 项；8 unknown、1 not_started；内容哈希已记录在命令输出 |
| 首屏 V2 合同 | `stock-analysis-suite` + `contract=2`；旧请求保持原语义 | `29a2f7f` / `dev-first-screen-contract-20261110` | 支持 auto/historical/realtime 状态分支；unknown 不补默认价 |
| V2 GET 刷新边界 | `contract=2` GET 收到 `refresh=1` 仅返回 `ignored_read_only`，不创建任务、不执行联网刷新 | `f2ede24` | AST + 纯函数冒烟通过 |
| 本地历史读取 | V2 historical → 精确 `1d` 持久范围；不拼接区间、不联网 | `d8a51e5` / `dev-first-screen-history-20261110` | 合成 ready / missing 分支；历史 `as_of` 显式必需 |
| 未验证来源边界 | 历史观察可展示；`formal_usable_for_prediction=false` 时不得入正式预测 | `dfd0faa` | 合成 `not_confirmed` 分支通过 |
| 只读存储边界 | historical reader → `readonly_conn(mode=ro, query_only)`；不懒迁移、不写库 | `d98dca3` / `dev-p0-1-readonly-storage-20261110` | AST；临时 SQLite 只读核验通过 |
| V2 缓存边界 | V2 JSON 统一 `Cache-Control: private, no-store` | `a593176` / `dev-first-screen-v2-20261110` | AST + diff 检查 |
| auto 历史降级 | 实时报价失败且请求给出显式历史范围时复用本地读取；无范围仍 `data_insufficient` | `921ccdf` / `dev-p0-1-auto-fallback-20261110` | 纯函数分支冒烟通过 |
| P0.2 幂等登记 | `submit_data_ensure` → `BackgroundJobService.start_idempotent` → SQLite `BEGIN IMMEDIATE`；仅新建任务启动 worker | `8349976` / `ad8b52e` / `dev-p0-2-idempotency-20261110` | 临时 SQLite 原子幂等合成核验通过；连接提交/回滚后关闭 |
| P0.2 租约/fence | `start_idempotent` → `claim(owner, fence, lease_until)` → worker 线程；过期任务可接管，旧 owner 的迟到进度/日志/结果拒绝；scope 仅同账户复用 | `fc1edf1` / `dev-p0-2-lease-fence-20261110` | AST、后台 worker 合成完成、过期接管与旧发布拒绝、跨 scope 幂等隔离均通过；未做多进程/崩溃回归 |
| P0.2 租约心跳 | worker 生命周期内按 owner+fence 自动 `renew`，退出后停止续租；不改变任务终态与远端请求语义 | `e78cfdb` | AST、短 worker + renew 合成核验通过；长任务、多进程和进程崩溃仍待验 |
| 补数 scope 快速查找 | `submit_data_ensure` 的近期任务预查 → 当前 `user_scope`；账户任务不跨 scope 复用，匿名旧记录仅匿名兼容 | `9a8a3de` | 纯合成三账户场景通过；不改变远端请求、额度或正式研判结果 |
| 补数任务读取授权 | `/api/data/ensure`、`/api/data/jobs/:id` → C6 Bearer `user_scope` → JobStore scope 过滤；跨账户详情按不存在处理 | `0d8f040` | AST、两账户任务详情/列表读取合成核验通过；真实 HTTP/C6 服务回归待验 |
| dev 状态可见性 | `/api/implementation-status` 增加 `dev_feature_iteration`，明确主目录已接入能力与未宣称门槛；不改量化 W7 原状态 | `1b9b201` | AST + 纯函数接口冒烟通过；真实页面渲染和 HTTP 回归待验 |
| 日历观察 | 历史读取附带 `calendar_sha256`；无来源合同仍 `observed_unverified` | `c0ad9e0` / `dev-p1-calendar-observation-20261110` | 内存 SQLite 日历合成核验通过；不把缺行猜成休市 |
| A 日线方向诊断 | `/api/daily-forecast/evaluation` 附加三分类混淆、双侧反向、成熟/缺失分母；只读不改评分 | `3b984dc` | 纯输入冒烟通过；效果仍 `not_confirmed` |
| D/H05 行业广度探针 | 冻结点时成员 + `next_3_valid_stock_bars_v1` → 目标股排除、有效/未知分母、可行范围和 `up_minus_down_breadth`；不进正式评分 | `6895b04` | AST + 合成 ready/unknown 分支通过；无历史点时成员或成熟样本时保持 `unknown` |
| H05 因子登记 | 因子清单 runtime_entry 指向 `build_industry_breadth_diagnostic`；因子仍受来源权利/PIT/成熟标签门禁 | `6e735bd` | 盘点显示已实现 shadow probe，但因权限/覆盖未知仍不进入正式评分 |
| 5 分钟方向诊断 | `/api/intraday-forecast/review/:trade_date` → 已持久化评估 → 反向侧别/成熟分母/覆盖率；只读不改模型和正式评分 | `0a3ca2c`（含 `a171fd3`、`1aefde9`） | AST + 合成 `up_to_down` / `down_to_up` / unknown 分支通过；无真实成熟标签时保持 `not_confirmed` |
| 因子关系诊断 | `research_daily_forecast.py` → `diagnose_factors()` → 按 horizon 的 pairwise Pearson/Spearman、配对/未知分母；只读不改权重 | `0696bb2` | AST + 合成常量/缺失分支通过；仅描述性，不能据此宣称因子有效或权重更新 |
| W7 状态边界 | `/api/implementation-status` 将研究接口标记为 dev 主目录 shadow candidate；不声称正式发布 | `06e7d10` | 静态状态对象核验；正式评分/推荐/量化链路保持不变 |
| A 日线完整槽位审计 | `evaluate_account_archive()` → `build_direction_audit()`；保留成熟真值、预测弃权/不可用和全槽位 unknown 分母 | `bcb2b74`（含 `e995cd6`） | AST + 合成成熟/未成熟/弃权/零收益/畸形槽位分支；只读诊断，`effect_status=not_confirmed` |
| 知识网运行数据边界 | 主站 `/api/research/knowledge` → `<USER_ROOT>/research/knowledge_graph`（Compose 为 `/data/user`→`runtime`）；状态返回 main-directory/runtime-volume；源码目录不写 SQLite/索引 | `7303a33`（含 `80ee47c`） | AST + 静态路径核验；需保留 runtime 数据卷，未自动迁移旧数据 |
| B 分项证据适配 | `contract=2` → `build_evidence_sections_v1()`；技术/资金/基本面/市场周期/方向分别标状态、时点、来源、原因和证据 ID | `7cca81a` | AST + 合成 ready/unavailable/not_qualified 分支；不改旧字段和排序 |
| 复权口径 fail-closed | `stock-kline` 明确返回 `price_adjustment`；Sina/本地未知保持 unknown，efinance 按既有 qfq 合同；快速研判未知口径不请求预测 | 本轮 `dev` | Node 回归覆盖已知 raw 与未知口径分支；K 线服务 AST 通过 |
| 移除浏览器旧回放 | 删除浏览器侧旧 B2 漂移回放函数与命中率计算；快速研判只保留统一 `/api/daily-forecast/preview` 结果，历史方向验证改走服务端评估接口 | 本轮 `dev` | `rg` 无旧函数/旧回放文案；Node 回归确认页面展示统一服务边界 |
| 预测不可用时保留实际日线 | 复权口径未知时不请求预测，但仍展示最近三根真实日线及高低范围；不把“预测不可用”渲染成“没有行情” | 本轮 `dev` | Node 回归覆盖 unknown 分支的状态、日期和实际行情表 |
| 预测请求透传行情时点元数据 | 快速研判 → `/api/daily-forecast/preview` 透传来源、接收时间、供应商最后一根、缓存状态/来源、`data_stale` 与 `provenance_status`；陈旧缓存不能被重新标成新鲜 | 本轮 `dev` | Node 回归分别核验 fresh 与 stale 请求载荷；仍由服务端唯一生成正式预测 |
| 新鲜度 unknown 保留 | 页面仅把明确的 `data_stale=false` 视为新鲜；字段缺失透传 `null`，由服务端按缺少时点证据处理，不再默认 fresh | 本轮 `dev` | Node 回归覆盖明确 fresh、明确 stale、字段缺失三态；不改变 B1 算法 |
| 页面状态显式区分 | 快速研判读取服务端 `status` 并显示“未确认/不可用/状态未知”；不把研究预览或历史频率渲染成已验证概率或正式推荐 | 本轮 `dev` | Node 回归夹具返回 `not_confirmed` 并断言页面显示“研究状态 未确认” |

## 关键源码哈希（当前 HEAD）

截至 `012e117`（快速研判统一服务路径、复权口径 fail-closed、未知口径展示、行情时点元数据透传、旧回放移除、新鲜度三态及未确认状态展示同步后）：

- `webui/services/first_screen_history_reader.py`：
  `9C7B53E03D80375839FAFEF5F367A6EE8A43A5D88E066040016CA7A120E3EB1C`
- `webui/services/first_screen_contract.py`：
  `4D930A226245BA52CA0B71AC92C1AA47F1FADBC8034D691FB1A2AC36DCBA5045`
- `data_store/connection.py`：
  `DDDDB0D2ED5DFB8B3BEC30D079E8BC3C6C05779221CCBCC33B72C21DEC07EAF3`
- `webui/services/job_store.py`：
  `5D24107AFF1E9327A6A650CDDDF3DA551D94819E5181112444E84ED7E74C6714`
- `webui/services/background_jobs.py`：
  `2069FF199B2CF4D7269AAB3907D21ECD7425F46372030221B0D6E63338A5A947`
- `webui/services/data_ensure_jobs.py`：
  `E4FB670552EAE4777E864F26CBA318C920D28A07283D5AD560CA121FC734DAE0`
- `webui/robyn_app.py`：
  `9A7B803CC0B43A9829CADF045F5C8247632CD9A717DB06BAC9D831B935835938`
- `webui/services/implementation_status.py`：
  `6FEFEAA9ABC3FE8B387D240D83FACB874C475F1440A42278021AAF6703030083`
- `research/knowledge_graph/api.py`：
  `1E10E960BF9F6DB75D7F8025A21ACF4E2A257EBE92B1E658AA2360E0FC1C05C0`
- `research/knowledge_graph/view.py`：
  `AB95D38182A853239EADE6B44E178BAA091F5DDEF34CD8B1FAE9DA68D0984A54`
- `analysis/industry_breadth_diagnostics.py`：
  `1593BF311ED2846323E400221180101BA7DD33FE3BB08E608540E22250A24675`
- `analysis/factor_inventory.py`：
  `247422FFB1DCB5FAB694FA155C0A9EA6D0CBF939F23F29AD278DAF42FDDBB59A`
- `analysis/evidence_sections.py`：
  `E4F4C58F413BA91B33D346DED8F5BAB6055EC42768832C96C566B1D88DBDC221`
- `analysis/daily_direction_diagnostics.py`：
  `3711F872DFF95655E5392BF90387627241F1A65808CFCCD4EC2F54AB613A165E`
- `webui/services/daily_forecast_evaluation_service.py`：
  `6DD91ABB015A40586124D7ED9DAAD5F94E3F83A7B90DB44DBE8561082FD634AA`
- `analysis/intraday_direction_diagnostics.py`：
  `ED3D5BB528B49B93915AE959C1C52938C576AD8602D36E2EDF6E8C022AD9CA57`
- `webui/services/intraday_forecast_journal.py`：
  `35132795EE18A13A6562895C59D41935AAAD0247BDE895488A6D050DA02816DF`
- `analysis/factor_diagnostics.py`：待本轮提交后记录
  `310CA693E8DD748D887161347D59B9755399380C4B8C5E5A7A55286F1B4E8CF9`
- `analysis/daily_direction_audit.py`：
  `DA9C340F786404A1D11507C54AF07D7EAD8032A73076F72A384367DCBAB0952E`
- `webui/services/daily_forecast_evaluation_service.py`：
  `7FEBB9EE531074C254226EDD686121895E270765131EDC9CEBE5BC4EAA890B40`
- `webui/services/knowledge_graph_application_service.py`：
  `25974BCACAE061A84FD13B5D1E3997076F0C0FFF81C667526E1B24A49129324B`
- `webui/services/implementation_status.py`：
  `546B0610F4C7838B478A4CCC25D8919096B416B6927C4A92E5FF09375E37FE44`
- `webui/services/kline_service.py`：
  `FC1BB1F9EBB33AFBE6ACE57D15F9F1C9058C064EBE9398EDBC3F120EECF7AF93`
- `analysis/daily_horizon_windows.py`：
  `D52FEAA4EE121A638B8F020F82F79A1BFC9CAD19522722C1E35F0EDB60322A7B`
- `analysis/daily_forecast_service.py`：
  `E6E1D5D250F04C957559D22848DE86C315039236E73FC866DE9D885D3E404324`
- `webui/static/lumo_c6_daily_forecast.js`：
  `122BB03C06E0BEFFA211D33AB58451C268C5A3F4DB6D2B9D3602DFBB293D9081`
- `webui/templates/stock_analysis_home.html`：
  `F318C4318BB9097B89CF196976DF5102D047B989A17952C0076515679DA9519A`
- `tests/review_home_regression.cjs`：
  `EE22599F4D7283965C0E9995F4BF8F84D29591693CE386EAF12837AEABFB2B42`

## 尚未签收

1. P0.1 三模式真实消费者回归、出站阻断和原路径回归尚未运行；当前只完成代码接线与合成核验。
2. P0.2 多进程、崩溃恢复、账户权限及供应商未知计费仍未验收；本地 fence/心跳拒绝迟到发布不等于远端恰好一次。
3. 日历、来源权限、点时可得性、复权口径和完整覆盖仍按 `unknown/pending` 处理。
4. C/D/E 只读诊断、H05 行业广度候选尚未进入正式评分/推荐；A 已接入诊断字段，但没有成熟
   `next_3_valid_stock_bars_v1` 标签和独立日期块，不能宣称方向准确率或收益提升。
5. 全量 pytest/回测/真实数据验证按用户约定留到本地代码冻结后统一执行。

未跟踪的隔离保留清单 JSON 是历史生成物，本轮没有加入 dev 源码提交。

## 2026-11-10 5 分钟方向诊断补充

新增 `analysis/intraday_direction_diagnostics.py`，并由 `review_day()` 输出
`direction_diagnostics_by_horizon`。诊断按 5/15/30/60 分钟逐期限统计请求槽位、成熟槽位、方向覆盖、反向率、看涨转跌/看跌转涨及未知分母；缺失、未成熟、无方向和中性实际结果不补零。实现 SHA-256：

- `analysis/intraday_direction_diagnostics.py`: `ED3D5BB528B49B93915AE959C1C52938C576AD8602D36E2EDF6E8C022AD9CA57`
- `webui/services/intraday_forecast_journal.py`: `35132795EE18A13A6562895C59D41935AAAD0247BDE895488A6D050DA02816DF`

## 2026-11-11 W2 PIT 行业广度研究子项落地

按因子增量方案新增研究专用 `analysis/research/industry_breadth_pit.py` 与任务卡
`docs/implementation/INDUSTRY_BREADTH_PIT_TASK_20261111.md`。该函数只接受调用方已经冻结的点时成员快照和锚点前可得的过去 `return_3d`，要求来源、日历、复权、版本、可用时间和行哈希一致；未知成员保留分母并令 `value=null/status=unknown`，不以未来
`next_3_valid_stock_bars_v1` 标签、0 或前值补齐。已知不适用成员单独计入排除分母，结果始终
`formal_usable_for_prediction=false`，未接入正式 B1、推荐、评分、五分钟、70/20/10 或交易链路。

当前只完成纯函数代码落点和静态合同，尚未接入 KG `factor_observation`、M0/M1 trial、配对 evaluator，
也未运行统一 pytest、真实行情、来源授权或效果回测。下一子项必须先核对该函数的契约测试和既有
`factor_observation` 字段映射，再决定是否接入研究存储。

W2 第一轮契约测试已补入 `tests/test_industry_breadth_pit.py`，使用 `.venv-intraday` 和本地合成输入
运行结果为 `5 passed / 0 failed`。测试执行过程中发现并修正了日期锚点与同日截止时间比较、以及 unknown
结果未保留有效成员分母两个问题；修正后保留 `valid/up/down/flat/unknown/excluded` 计数和可行范围。
本轮仍未接入 `factor_observation` 或任何正式预测链路；真实 PIT 来源、授权和成熟标签继续保持 pending/unknown。

仅完成 AST 与合成诊断分支核验，正式 5 分钟模型、阈值、评分和交易链路未改；统一回归及真实成熟标签仍待后续冻结验收。

## 2026-11-10 因子关系诊断补充

`diagnose_factors()` 新增 `factor_relationships_by_horizon`：对每个 horizon 的六个已注册因子做 pairwise Pearson 与 Spearman 描述，保留 `requested_slots`、`paired_slots`、`unknown_slots` 和 `coverage`；缺失/未成熟记录不填零，常量或样本不足返回 `status=unknown`。结果仍是研究诊断，不更新因子权重、不进入正式评分/推荐。

## 2026-11-10 A 日线完整槽位审计补充

新增 `analysis/daily_direction_audit.py`，由 `evaluate_account_archive()` 对每个预测
horizon 输出 `direction_audit`。与原有已评分配对诊断并列保留请求槽位分母，分别统计
`mature_truth_slots`、`mature_truth_unusable_slots`、`paired_direction_slots`、
`forecast_abstain`、`forecast_unavailable`、`label_unmatured` 和 `label_missing`；零收益保留
为 `flat`，不进入双侧反向率分母。实现不改变原 MAE/方向准确率/正式评分/推荐/交易链路，
`effect_status` 固定为 `not_confirmed`。畸形槽位保留在请求分母并计入 `invalid_slot`。本轮仅做 AST 与内存合成分支核验，统一回归和成熟标签
仍待冻结验收。

## 2026-11-10 知识网运行数据边界补充

主站内挂载知识网不再把 SQLite/不可变账本/索引写到源码目录
`research/knowledge_graph`，默认改为 `runtime/research/knowledge_graph`，并把
`runtime/research` 作为允许根。这样部署和源码更新不会混写或覆盖研究数据；旧目录如有
数据仍需按文件哈希人工核对迁移，本轮不自动复制/删除。仅完成 AST 与静态路径核验，未启动
服务或真实数据库。

## 2026-11-10 T7 主目录调用链校正

`webui.robyn_app` 已在主目录注册 `/api/research/knowledge`，由
`knowledge_graph_application_service` 调用 research-only Flask 应用；状态保留旧
`research_isolated` 兼容值，并新增 `integration_scope=main_directory`。这里的“主目录接入”
只描述工程部署位置，不解除研究授权、成熟标签、统计方法或正式评分门禁。

## 2026-11-10 D/H05 台账校正

行业广度探针已提交到 dev：`6895b04`。本轮只做静态 AST 与合成分支核验：目标股排除、点时成员日期、来源合同、日历哈希、成熟标签版本、有效/未知分母和可行区间均按 fail-closed 逻辑保留；`ready` 仅表示诊断输入齐全，不表示统计方法或预测效果通过。当前主目录工作树无该项未提交代码，后续统一回归仍待代码冻结门。

## 2026-11-10 三日预测历史窗口诊断补充

新增 `analysis/daily_horizon_windows.py`，并由主目录的
`analysis.daily_forecast_service.DailyForecastService.predict()` 在同一份已验证的
P1 日线输入上生成 `horizon_window_diagnostics`。这不是第二套预测逻辑：正式 B0/B1
仍只使用既有近 5/近 20 收益与波动；新字段只回答“当前输入实际覆盖了多少历史”。

- `available_history`：输入快照中全部有效日线，最早日期不冒充上市日；
- `recent_year`：锚点前 365 个自然日，少于 200 根标记 `partial`；
- `recent_20`：最近 20 根有效日线，不足 20 根标记 `partial`；
- 空窗口标记 `unknown`，所有窗口保留实际起止日期、数量、证据口径和
  `listing_coverage=unknown`，不补造缺失历史，也不改变正式评分、推荐、量化交易、B1、5 分钟模型或 70/20/10。

静态证据：新增模块与日线服务 AST 解析通过，使用合成行验证了长历史、短历史、20 根、
空窗口四种状态；本轮未运行 pytest、回测、真实数据请求。外部历史覆盖、来源授权、PIT
完整性与成熟标签仍保持 `pending/unknown`。

同日更新 C6 日线预测页面：服务端快照中的三层历史窗口现在直接显示在状态行，包含窗口状态、
实际条数和实际日期范围；缺失时显示覆盖未返回。页面只消费 `horizon_window_diagnostics`，
不在浏览器重新计算预测中心线，避免新增第三套预测逻辑。JS 仅完成语法检查，完整浏览器回归留到代码冻结后统一执行。

## 2026-11-10 快速研判页预测路径收敛

`stock_analysis_home.html` 原先在浏览器内独立计算 B2 中线；现在改为调用同一个
`POST /api/daily-forecast/preview` 服务端 B1 预览，并仅用返回的三日中线/上下情景绘图。
浏览器保留历史不重叠窗口、事后回放和形态说明，但预测失败时直接显示不可用，不回退到旧公式，
从而避免快速研判页和 C6 页出现两套正式预测结果。输入仍标为浏览器提供、来源/复权未认证，
不改变正式评分、推荐、量化交易、5 分钟模型或 70/20/10。已同步调整 `tests/review_home_regression.cjs`
为异步服务契约的静态测试夹具；本轮只做 Node 语法检查，未执行回归测试。

同轮将研究知识网页面文案从“隔离研究台”校正为“主目录研究知识网”：明确代码已由主站挂载、
数据落运行时研究卷，但仍不覆盖正式评分/推荐/交易链路。旧 `research_isolated` 状态值和兼容错误码保留，
仅作为现有客户端合同，不代表代码仍在隔离项目目录。

快速研判页也展示同一服务端返回的长期/近一年/近20根窗口状态、条数和日期范围；
窗口不足或上市覆盖未知时原样展示 `partial/unknown`，不在前端补造历史。

本轮移除浏览器侧旧 B2 漂移回放函数及其命中率计算，避免快速研判同时存在
服务端正式预测和浏览器旧预测两套口径；页面只显示统一服务端结果，历史方向验证保留在
服务端评估接口和独立诊断报告中。

本轮受控回归：`node tests/review_home_regression.cjs` 通过。夹具验证六根日线窗口、
历史不重叠三根日线频率、统一预览服务契约、来源计数缺失边界、正式推荐低分拒绝与
同一任务重渲染；另验证复权口径缺失时页面显示 unknown 且不发起预测请求，并分别核验
新鲜、陈旧缓存及缺失 `data_stale` 的来源/时点/缓存元数据会原样透传到预览服务，缺失值保持 `null`。
同时核验服务返回 `not_confirmed` 时页面明确显示“研究状态 未确认”。测试只使用合成输入和内存 VM，
不联网、不调用真实供应商或模型。

## 2026-11-10 正式三日预测运行异常边界

正式 `/api/daily-forecast/run` 仍只有一条服务端预测链路；本轮没有新增第二套模型或页面回退。
对证据解析、账户存储打开、输入读取、Kronos/B0/B1 生成和快照落盘分别增加固定错误码，基础设施或
运行时失败统一返回 `status=unavailable`、`persisted=false`、不携带内部异常文本；研究准入不足仍保持
`status=not_confirmed`，避免把“系统不可用”误报成“证据未确认”。Robyn 路由将 `unavailable` 映射为
HTTP 503，其余准入拒绝继续使用 409，未改变认证、点时、P1 合同、B1、Kronos、5 分钟模型、70/20/10
或量化交易链路。

实现提交：`e79fe7c`（`fix(dev): classify daily forecast runtime failures`）。

源码与测试哈希：

- `webui/services/daily_forecast_application_service.py`：
  `D2DFDCDBBC95D8E7956550751BE7A56845D0BCCC3650C9C68765F9026684AC63`
- `webui/robyn_app.py`：
  `6AAE9510BAEF2919B02A500CD6EAB4E7D2416997038638BC258E097429F542DC`
- `tests/test_daily_forecast_application_service.py`：
  `DEBF1A38739A747302AB68A20728F4ADFD3D4C84B85AE6DDFC68274B7FE601C4`
- `tests/test_robyn_app.py`：
  `91F2818FE2256F2DF8B6BC643B06FC2945F8A75DC583913BCC9A5BAC881ABDE5`

定向证据：`.venv-webui/Scripts/python.exe -m unittest tests.test_daily_forecast_application_service -q`
通过 10 项；两份 Python 源码 `py_compile` 与 `git diff --check` 通过。Robyn pytest 路由回归未运行，
因为当前项目解释器与 `.venv-webui` 均未安装 `pytest`；不以未运行冒充通过，待统一测试环境补齐后复测。

## 2026-11-10 兼容日线研判入口异常语义收口

主目录兼容入口 `/api/daily-forecast` 仍复用同一个 `DailyForecastService`，不是第二套模型；本轮只收口
运行时异常边界：模型生成失败固定记录 `forecast_generation_failed`，不再把 Python 异常类型拼进公开
`reason_codes`；归档失败继续使用 `forecast_persistence_failed`。C6 正式预测页面同步增加证据解析、存储、
输入、模型和归档不可用的用户提示，`not_confirmed` 与“系统暂时不可用”不再混淆。预测公式、因子计算、
P1 准入、B1/Kronos、5 分钟模型、70/20/10、评分/推荐和量化交易链路未改。

实现提交：`b8a2f7e`（`fix(dev): normalize review runtime errors`）。当前源码哈希：

- `webui/services/review_orchestration_service.py`：
  `55D2E9692430D7FA655AC7059ECA7EEA0114EBF963A90AE901AF49E20003C9E1`
- `webui/static/lumo_c6_daily_forecast.js`：
  `0D1A22835EFFF4D975C8361C9E2F435578F0A5DB3CD9191FCD2D40E7214BEC10`
- `tests/test_review_orchestration_service.py`：
  `672225A7B3DA5D1FDE5515974234865E6B7B9F4BE6AD13BD2ACCE1B2AE0E87CA`

静态证据：Node `--check`、Python `py_compile` 和 `git diff --check` 通过；pytest 路由/编排回归待统一
测试环境补齐后执行，当前不以未运行冒充通过。

## 2026-11-10 日线研判兼容 API 错误合同收口

主目录 `/api/daily-forecast` 旧入口原先在核心失败时返回 409 且缺少统一 `error/data` 结构，
与既有 API 合同和 C6 页面处理不一致；`/api/daily-forecast/:forecast_id` 的 400/404 也缺少
`data=null`。本轮以单一 `_daily_forecast_error_payload()` 替换旧响应分支：成功仍为 200，核心
数据/准入/模型/归档失败统一为 503 并保留完整 `data`、稳定 `error.code`、去敏 `message` 和
`reason_codes`；请求合同错误仍为 400，缺失快照仍为 404。没有新增模型、评分、推荐、5 分钟或量化链路。

实现提交：`9054f46`（`fix(dev): restore daily forecast api error contract`）；`webui/robyn_app.py` 当前 SHA-256：
`853CAA0939715627F0FC1911AD723905013731E2D3E6A2DCFF803B08397C7AC3`。
静态证据：Python `py_compile`、`git diff --check` 通过；`tests/test_daily_forecast_api_contract.py` 的
pytest 回归待统一测试环境补齐后执行，当前不以未运行冒充通过。

## 2026-11-10 正式准入状态语义校正

实现提交：`03afdf4`（`fix(dev): distinguish unavailable daily forecast inputs`）。依据 FR-07/8.3，正式 `/api/daily-forecast/run` 的身份、时间、行情、P1 合同、目标日历、模型身份和
输入存储等必要条件失败统一返回 `status=unavailable`；只有输入满足后对效果/候选验证不足才保留
`not_confirmed`。这次仅把旧 `_blocked` 别名改为同一 `unavailable` 实现，并同步正式服务、Robyn/C6
夹具断言；预览接口仍是浏览器未认证研究结果，保持 `status=not_confirmed`，不与正式归档混用。

当前哈希：

- `webui/services/daily_forecast_application_service.py`：
  `CAC8094120887A0AD01D215C3629267868E40490E0F44A3F014AE452AA3393AE`
- `tests/test_daily_forecast_application_service.py`：
  `CA208C8A06ED40505D4D2FF77597B5ECCC16BCCFBC16412950503ED06079EEB5`
- `tests/test_robyn_app.py`：
  `98C52269384159FD2205CEB805D246D8997D0D0FE73E031B46E85C60BB8C723E`
- `tests/test_c6_daily_forecast_ui.cjs`：
  `0A6285F8DD7C5C12FDE42ADF632DEC26E0E8AE3CD9AAA8F09607AE1CDA17A5EA`

验证：定向 `unittest tests.test_daily_forecast_application_service -q` 通过 10 项，Node/py_compile/diff
检查通过；Robyn pytest 与全量回测仍待统一测试环境和成熟标签，不宣称效果通过。

## 2026-11-10 兼容研判缺交易日历时 fail-closed

实现提交：`ddae485`（`fix(dev): fail closed without target calendar`）。

主目录 `/api/daily-forecast` 旧编排在 `calendar_supplier` 未提供时仍会调用模型并可能归档无目标日期
结果。本轮将该分支改为 `validation_status=unavailable`、`gate_state=target_calendar_unavailable`、
`reason_codes=[target_calendar_unconfirmed]`，不调用预测、不持久化；已提供且通过结构校验的权威日历
仍走同一 B0/B1/Kronos 核心服务。生产未配置日历时页面会显示不可用，不再伪造三日目标。

哈希：

- `webui/services/review_orchestration_service.py`：
  `DD8DC9DC15B6CBE5072502E6CA78CF0789151457D597A39A1AF80AEA0B52184E`
- `tests/test_review_orchestration_service.py`：
  `71E56BB4FA25DCEA0BBF5308DF3876C3008E2C2E725C2D4FC46FE606C27586D0`

静态证据：Python `py_compile` 和 `git diff --check` 通过；新增合成日历/缺日历断言，pytest 待统一
环境补齐后运行。

## 2026-11-10 兼容链路按主目录迭代收口

本轮没有保留第二套预测实现，也没有恢复已删除的隔离目录。针对定向回归暴露的旧逻辑/旧夹具，做了三项最小替换：

1. `webui/core.py` 的正式获取适配器先校验 `STOCK_KLINE_SERVICE.get_payload()` 必须是 `(payload, error)` 二元合同；畸形返回统一转为 `kline_fetcher_return_contract_invalid`，不把 Python 解包异常泄漏给上层。
2. API 测试改为显式注入合成认证会话、固定交易日历快照，并按真实账号作用域读取 `accounts/<user>/results`；这只修测试夹具，不放宽生产认证或路径隔离。
3. 旧 decision-framework oracle 不再读取已删除的 `lab_tmp/p4_integration_20261027` 隔离 manifest，改为校验主目录合并基线 `analysis/decision_framework.py` 当前 SHA-256，并按当前正式输出合同移除已废弃的 `rule_version` 字段断言。没有为旧字段回补兼容分支。

实现与验证文件哈希：

- `webui/core.py`：`E294EB8F49B03CDCBC412C395DED170E8A88D448C46BA0833741EE1C9B8B3D2D`
- `tests/test_daily_forecast_api_contract.py`：`5FE3ED5B4ECDBBAAED710ED29CDFFBB9CAA1D24387789300E710710FEF7556C5`
- `tests/test_review_orchestration_service.py`：`FE197AA5FF8EA4C5F2204B439753C22DDCF6E8041D7EDCEF751191FD4D86CA1E`
- `tests/test_robyn_app.py`：`AA9B988C78511EF0C2B5FA33A7D746AD33A86645CF2427361FA2D50BED121D7F`

定向回归：

- `.venv-intraday/Scripts/python.exe -m pytest -q tests/test_daily_forecast_api_contract.py --tb=short`：`21 passed`
- `.venv-intraday/Scripts/python.exe -m pytest -q tests/test_review_orchestration_service.py tests/test_daily_forecast_application_service.py tests/test_robyn_app.py -k "daily_forecast or review_orchestration or formal_daily_forecast" --tb=short`：`35 passed, 35 deselected`

边界仍保持：生产兼容 `/api/daily-forecast` 未配置权威目标交易日日历时 fail-closed（`target_calendar_unavailable`）；当前只在测试注入合成日历，未把工作日近似或旧缓存提升为官方日历。B1、Kronos、5 分钟模型、70/20/10、评分/推荐和量化交易链路未改。完整 pytest、真实供应商/模型、成熟标签和效果回测仍不是本轮结论。

## 2026-11-10 实施计划当前状态校正

复核发现 `docs/implementation/LUMO_KG_MULTIFACTOR_EXECUTION_PLAN_20261108.md` 顶部和末尾仍保留
2026-11-09 的历史描述（“隔离副本唯一写入”“没有执行开发版合并”），容易把已进入 `dev` 主目录的研究代码
误判为仍停留在隔离目录。本轮只做文档状态校正，不改研究代码、正式评分/推荐/预测或量化链路：

- 当前事实：`dev` 主目录的主站调用链已接入研究知识网，研究运行数据继续写独立 runtime 研究卷；
- 历史证据：原隔离验收记录保留不删，明确标注为历史时点，避免篡改证据链；
- 未解除门禁：来源授权、真实点时覆盖、成熟标签（N=0）、统计方法独立审查和预测效果仍保持
  `pending` / `not_confirmed`，不因目录迁移而提前宣称通过。

计划文档当前 SHA-256：`D5D6DE3FA911C6C3CAFBC22CB0BEA2B70F1C8868DDF3F3E0A030D5998F520576`。
`git diff --check` 通过；本轮未运行服务、联网请求、模型请求或回测。

## 2026-11-10 T7 主目录研究页面合同回归

主目录研究页面已经使用“主目录研究链路/研究知识网”文案，但 `tests/test_knowledge_graph_t7_research_ui.py`
仍断言早期“隔离研究台/隔离研究”文字，导致真实主目录回归出现 2 个旧合同失败。按当前调用链更新了两条断言，
没有恢复旧文案，也没有改变研究授权边界或正式评分链路。

- 文件：`tests/test_knowledge_graph_t7_research_ui.py`
- SHA-256：`96FD8F615C75ED13F611B10816D27E6AE03AB066E734284FDF88975C30BBA657`
- 验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_knowledge_graph_main_application.py tests/test_knowledge_graph_lab_server.py tests/test_knowledge_graph_t7_research_ui.py --tb=short` → `7 passed`
- `git diff --check` 通过；测试仅使用本地合成输入，无网络、真实供应商/模型、服务或部署操作。

随后执行知识网主目录全套回归（29 个 `test_knowledge_graph_*.py` 文件）：

- 命令：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_knowledge_graph_*.py --tb=short`（由 PowerShell 展开为明确文件列表）
- 结果：`432 passed / 0 failed`，`38.17s`，stderr 为空；只使用本地合成输入和临时存储。
- 这次回归覆盖主目录注册、研究授权、T1–T7合同、页面渲染、快照/标签/统计边界；不等同于真实数据授权、成熟标签或预测效果验收。

## 2026-11-10 研判/三日预测合同回归收口

定向回归初次发现 5 个失败，复核后确认均为历史测试合同未跟随已落地门禁：

- 日历缺失时主目录接口已经固定返回 `503/unavailable`，测试仍期待旧 `409`；
- 证据夹具使用未识别来源和 `example.com`，不符合当前官方来源准入；
- 推荐候选夹具缺少现行 `score_validation_status=validated_oos`，不能绕过独立样本外验证门。

本轮只更新测试夹具/断言，没有放宽生产准入，也没有修改评分、推荐或预测公式：

- `tests/test_review_evidence.py`：`37C062DA0DB3FB33EA24FCDB6A29761AF1F34D517E7C305DA6A826A985635F77`
- `tests/test_main_review_routes.py`：`0DF8100DD323D2D89C9713836AAEB7FE849B77DFAF2E97C8AE774547014B4E25`

复测：

- `.venv-intraday/Scripts/python.exe -m pytest -q tests/test_review_evidence.py tests/test_main_review_routes.py --tb=short` → `12 passed`、`5 subtests passed`；
- 18 个研判/三日预测/C6 定向文件 → `313 passed`、`27 subtests passed`、`0 failed`、`32.27s`。

`git diff --check` 通过；无网络、真实供应商/模型或部署操作。

## 2026-11-10 主目录状态合同与 Robyn 回归

主目录 `/api/implementation-status` 原先仍返回 `focused_checks_passed_full_acceptance_pending`，与本轮已完成的
知识网/研判定向回归不一致。本轮更新为“主目录定向回归通过、外部门禁仍待确认”，并嵌入可追溯的本地回归分母：

- `webui/services/implementation_status.py`：`E691B6B458122E13F98F69BC662226AD2B9AF3E7B3790003881A1B069223148C`
- 状态证据：知识网 `29` 文件 / `432 passed`；研判、三日预测和 C6 `18` 文件 / `313 passed`、`27` 个子测试；统一 HTTP/浏览器、真实数据和效果仍明确列为未声明项。
- `tests/test_robyn_app.py`：`41C637B0F39F11D2379B49B00BA34D78EC4DEF443E33A79249C2F1F194BBDE99`
- 认证夹具补齐后 Robyn 全量路由回归：`42 passed / 0 failed`，`75.90s`；`py_compile` 与 `git diff --check` 通过。

本轮没有放宽 C6 身份、来源授权、交易日历或预测效果门槛；测试仍只使用本地合成输入和临时存储。

## 2026-11-10 主目录接入状态文字校正

复核发现最新主目录调用链已经由 `webui.robyn_app` 挂载
`/api/research/knowledge`，但方案表中的 T7 行仍使用早期“正式产品页面未接入”的历史描述，且
`research/knowledge_graph/lab_app.py` 的模块说明仍声称不会被正式应用导入。此次只校正状态文字与 Flask
应用标签，不改变研究授权、运行时数据根、正式预测/评分/推荐或量化交易链路：

- `research/knowledge_graph/lab_app.py` SHA-256：`82ABFB0884E12496F4D49056D975BA09849899E38353DB15642DA16B9389527C`
- `research/knowledge_graph/run_lab_server.py` SHA-256：`572268434811D7E9FF5D941492190284D1D021BBA852DD24677B9E6560E33DFD`
- `docs/implementation/LUMO_KG_MULTIFACTOR_EXECUTION_PLAN_20261108.md` SHA-256：`39F96B88D38F27B64BE0DCAD90E75B7CF2DF12CADBAEBBCDD27C8722AD20989D`
- 验证：`tests/test_knowledge_graph_main_application.py`、`tests/test_knowledge_graph_lab_server.py`、
  `tests/test_knowledge_graph_t7_research_ui.py` → `7 passed`；两份 Python 文件 `py_compile` 通过；
  `git diff --check` 通过。

仍保留 research-only 边界：研究数据写配置的 runtime research volume，正式评分/推荐/预测/交易链路不被替换；真实来源授权、PIT 覆盖、成熟标签和效果门仍为 `pending/unknown`。

补充主目录挂载断言：`tests/test_knowledge_graph_main_application.py` 新增
`integration_scope=main_directory`、`source_code_scope=main_repository`、
`data_persistence_scope=runtime_research_volume` 三项状态合同检查；文件 SHA-256 为
`45685F4D6BA9247B399CFBE8A4943600168FDA14EFAF044ABF89C24216F70EC3`，同组 `7 passed`。

## 2026-11-10 Docker 部署边界补齐

只读核对发现 Compose 可解析，但部署文档未说明主目录研究 API 的 token 和 runtime 研究卷。已在
`DOCKER_DEPLOY.md` 补充 `/api/research/knowledge` 主站挂载、`LUMO_RESEARCH_TOKEN`（至少 32 字符）、
`LUMO_RESEARCH_ENABLE_LOCAL_SEMANTIC_INDEX` 默认关闭、研究数据卷位置及 Basic Auth 示例；没有改变编排或
正式链路。验证：临时占位 token 下 `docker compose config --no-interpolate` 退出码 0，并确认研究变量与
`E:\lumo-trade\runtime` 映射存在；`git diff --check` 通过。文件 SHA-256：
`67CA69FDF0E35A6BEECB0B49DD95B114CA5681AD69D5A6D7A1DC7D367F85657C`。

## 2026-11-10 离线浏览器回归收口

首次运行发现测试环境 `.venv-intraday` 未安装 Playwright，改用已有 `.venv-webui` 和本机 Chrome
（`C:\Program Files\Google\Chrome\Application\chrome.exe`），未下载浏览器。Robyn 浏览器夹具原先
mock 了旧的通用 `load_model_payload`，而当前 C6 路由实际调用 `load_c6_pinned_model_payload`；仅修正
测试绑定点，保持生产模型资产门禁不变：

- `tests/browser_c6_daily_robyn_integration_smoke.py` SHA-256：`5F281B4B11884702760253105A1CF0B59A8526FE08C50396F3A8260732FA7A73`
- `tests/browser_c6_daily_smoke.py`：`CHROMIUM_C6_DAILY_SMOKE_PASSED scenarios=14`
- `tests/browser_c6_daily_robyn_integration_smoke.py`：`C6_DAILY_ROBYN_BROWSER_INTEGRATION_PASSED routes=15 python_socket_attempts=0`
- 结果文件 `lab_tmp/c6_daily_robyn_browser_e2e_20261103/run-233454/result.json` SHA-256：
  `614aaeb7eaa3fc92313fd2e7526b4a1db53980f76b95f8afa4e1353ef3a57608`

该回归只使用合成行情/认证并拦截外部 socket；不代表真实来源授权、成熟标签或预测效果通过。

## 2026-11-10 状态接口同步离线浏览器证据

离线浏览器回归已通过后，`/api/implementation-status` 的机器可读状态同步细分为“主目录定向回归和离线
浏览器回归通过，生产环境门禁仍待确认”：

- `webui/services/implementation_status.py` SHA-256：`C48EEBDC8E9DED40D26402FBB13C56D7E1ECE84A067D2C34B2A362ACD8FE7E5B`
- 新增证据：2 个离线浏览器脚本、C6 14 个场景、Robyn 15 条路由、外部 socket 尝试 0 次；生产环境
  HTTP/浏览器回归仍不宣称。
- 状态合同验证：`py_compile` 通过；`tests/test_robyn_app.py` → `42 passed`、`80.67s`；
  `git diff --check` 通过。

## 2026-11-11 W1 行业广度数据就绪合同

新增 `analysis/research/data_readiness.py`：在 `industry_breadth_3d` 计算前逐项核验行业成分、证券交易状态、历史价格、交易日历和复权口径的来源权限、点时可得时间和 artifact hash；`allowed` 也必须绑定 evidence_ref、证据/条款 hash、核验人和核验时间。任何 rights unknown/denied、证据缺失、资料缺失、PIT 未确认、晚于 cutoff 或无哈希均返回 `blocked_permission`/`blocked_data`，`calculation_allowed=false`；不联网、不猜测、不回填。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_data_readiness.py --basetemp D:\电子书\服务器\lab_tmp\data_readiness_test_tmp --disable-warnings --maxfail=1` → `3 passed / 0 failed`；使用 `PYTHONPYCACHEPREFIX=D:\电子书\服务器\lab_tmp\compile_cache_readiness` 做 `py_compile`。未联网、未启动服务、未调用真实供应商/模型。当前真实来源权限和 PIT 完整性仍保持 `unknown/pending`。

本轮新增文件 SHA-256（提交前冻结）：

- `analysis/research/data_readiness.py`: `47312D8DC3B1A0CE43A872CC93733ADB345FCE54646B952B9F8BC391328E8B81`
- `tests/test_data_readiness.py`: `9F0B3E74FDD5F59CF1CC533EE6A78CE6C34D27C220236621B07E9BC52BDE59CF`
- `docs/implementation/DATA_READINESS_TASK_20261111.md`: `3D182994C5C37B0A1D5D8FDD18FECE1A718F0825094C0A7E1E1EA3C52022B510`

## 2026-11-11 W2 PIT 行业广度因子合同适配

在 W2 纯函数构建器基础上补齐研究知识网的因子定义/观测合同适配，仍保持
`industry_breadth_3d` 为 `research_candidate_shadow_only`，没有加入生产因子注册表：

- `analysis/research/industry_breadth_observation.py` 新增版本化定义构建器和观测适配器；输入绑定 PIT roster/row 哈希，完整成员覆盖才添加 `coverage_manifest`，否则观测保持 `unknown`。
- `research/knowledge_graph/factor_observation.py` 新增唯一的 `net_equal_weighted_breadth_v1` 映射：只接受 [-1,1] 有限值和完整覆盖，不把缺失成员变成 0 或前值。
- `tests/test_industry_breadth_pit.py` 扩展为 7 个合成合同断言，覆盖 ready/unknown 观测、定义合同和 coverage manifest 边界。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_industry_breadth_pit.py --basetemp D:\电子书\服务器\lab_tmp\pit2_test_tmp --disable-warnings --maxfail=1` → `7 passed / 0 failed`，`0.71s`；未联网、未启动服务或调用真实供应商/模型。下一顺序缺口是冻结同一 T/B 交集的 M0/M1 trial manifest，暂不运行统一回测。

本轮文件 SHA-256：

- `analysis/research/industry_breadth_pit.py`: `D4D823BD78D085024075DDA0FAA4536963F16C7EC4FBA7835C9023CCF0B4A920`
- `analysis/research/industry_breadth_observation.py`: `3F9DE66CE7CC8F1925F4E0299B409989BCA8929ABEBDD650CE881711D5FECE66`
- `research/knowledge_graph/factor_observation.py`: `72F7416730BB02069FDF25F74563000BDEA6121919C65CD25714C33F67B8BB18`
- `tests/test_industry_breadth_pit.py`: `FBC37996A2D03BD88C525B1468948148D2FA5D70EE8810640E28D5E72F9A1494`
- `docs/implementation/INDUSTRY_BREADTH_PIT_TASK_20261111.md`: `B9A5B49E7017D29DD911B19081DAF50C61E316F7D1ED6B3D2E74A00587E9EF19`

## 2026-11-11 W3 M0/M1 配对样本清单

继续按依赖链落地 W3 的最小本地合同：`analysis/research/paired_trial_manifest.py` 现在能从两侧研究候选行构建共同 T/B 交集，记录输入/公共行集/manifest 哈希、完整请求和排除分母；`validate_paired_trial_specs` 要求共同 fit cutoff、训练/验证/确认/universe 元数据一致，仅允许 M1 增加 `industry_breadth_3d` 候选面。该模块不训练、不写正式预测、不接生产评分。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_paired_trial_manifest.py --basetemp D:\电子书\服务器\lab_tmp\paired_test_tmp2 --disable-warnings --maxfail=1` → `5 passed / 0 failed`，`0.40s`；新增断言拒绝 M0 携带 `return_5d` 等额外基线特征，强制 M0 单一 `return_3d`、M1 仅为 `return_3d + industry_breadth_3d`；另对本轮 Python 文件使用 `PYTHONPYCACHEPREFIX=D:\电子书\服务器\lab_tmp\compile_cache_w3` 做 `py_compile`，退出码 0。未联网、未调用真实供应商/模型或启动服务。

当前 W3 仍未生成真实冻结 trial，也未进行统一回测；数据授权、点时覆盖、成熟标签与效果门禁保持 `pending/unknown`。下一顺序缺口是把该 manifest 作为 research assembler 输入，生成 M0/M1 研究快照前的可追溯 feature-observation 行集。

本轮新增文件 SHA-256：

- `analysis/research/paired_trial_manifest.py`: `447AC5C7F8679A5C0862314227C6F509938D68C2D9160CE69048377C9041FBDD`
- `tests/test_paired_trial_manifest.py`: `A74188511F6503F9522E9405FE4FF3EE96A57BC242CA967D8086D5AF517349EC`
- `docs/implementation/PAIRED_TRIAL_MANIFEST_TASK_20261111.md`: `4331E149148A41BE29D11747F5EC1CCDA7F5E12912D1FB28972FF3EA2A4B980E`

## 2026-11-11 W4 研究特征接线

新增 `analysis/research/paired_feature_assembler.py`，以 W3 manifest 的共同行集为唯一入口读取 M0/M1 的精确 `factor_observation` ledger revision；逐行校验身份、哈希、创建时钟、factor/transform version、PIT availability 和完整 feature_ids。任一 M1 `industry_breadth_3d` 缺失/unknown 时该行被拒绝并保留原因，不回退 M0、不填零。输出只带研究样本与完整分母，固定 `formal_chain_touched=false`、`raw_score_eligible=false`。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_paired_feature_assembler.py --basetemp D:\电子书\服务器\lab_tmp\assembler_test_tmp2 --disable-warnings --maxfail=1` → `3 passed / 0 failed`，`0.66s`；`PYTHONPYCACHEPREFIX=D:\电子书\服务器\lab_tmp\compile_cache_w4` 下 `py_compile` 通过。未联网、未启动服务、未拟合模型。

当前 W4 仍未把该研究 assembler 替换正式 assembler，也未生成 raw score/forecast snapshot；下一顺序缺口是研究侧 raw-score candidate snapshot 的不可变、未校准输出合同。

本轮新增文件 SHA-256：

- `analysis/research/paired_feature_assembler.py`: `D36305F6B47AA4A4F408C338F5BE61847407641BCB0965E7A11B5AA13D1CF1BC`
- `tests/test_paired_feature_assembler.py`: `4AFA3E0E97767353D1D3CE72FEAEFF4693B4BCF8E4A23905281986CD75F6C107`
- `docs/implementation/PAIRED_FEATURE_ASSEMBLER_TASK_20261111.md`: `B5D4E65D7D2F729465C8443F209B0056ABD1739FC56C6E3A8ACC65F02BF830A1`

## 2026-11-11 W5 研究 raw-score 候选快照合同

新增 `analysis/research/raw_score_snapshot.py`：用现有 `forecast_snapshot` 合同承载 M0/M1 研究原始分数，强制 `abstain + direction=unknown + probability=null + uncalibrated`，绑定输入/特征/检索/代码 manifest 和 candidate model snapshot 哈希；同一请求和输入生成确定性 snapshot id，不改正式 forecast route。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_raw_score_snapshot.py --basetemp D:\电子书\服务器\lab_tmp\snapshot_test_tmp2 --disable-warnings --maxfail=1` → `3 passed / 0 failed`，`0.57s`。未联网、未启动服务、未调用真实模型；校准、成熟标签、效果和发布门禁仍未确认。

当前 W5 只完成研究快照合同，尚未从真实 KG Store 批量写入或运行 evaluator。下一顺序缺口是对 M0/M1 快照与成熟标签计算保分母的配对描述性指标，确保哈希/roster/标签不一致时 `not_evaluable`。

本轮新增文件 SHA-256：

- `analysis/research/raw_score_snapshot.py`: `6DD517226CAEC460D0473829B5A5EA5B5F8D267194D7F7D5452E87FB8CA17C39`
- `tests/test_raw_score_snapshot.py`: `B1F2196B458C0DD142F102291A8ADF3C6E9D632950BA1001B165A83FDF65377D`
- `docs/implementation/RAW_SCORE_SNAPSHOT_TASK_20261111.md`: `77DC2C0CAA3487D1CFD1DF81A38537C076D5EB04D4F35C1451B3C45B661C6538`

## 2026-11-11 W5 配对概率研究 evaluator

新增 `analysis/research/paired_probability_evaluator.py`：从两侧 `forecast_snapshot` ledger 行、共同 roster hash 和成熟标签构建保分母的配对描述报告；raw score 只在报告内通过固定 sigmoid 计算 `p_eval`，不写回 snapshot 的 probability/direction。主指标为非平盘成熟标签上的 Brier 差，并附 LogLoss、方向命中/反向和按锚点 rowset 哈希；损坏 ledger、roster 不一致、未成熟/平盘行均显式计数。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_paired_probability_evaluator.py --basetemp D:\电子书\服务器\lab_tmp\evaluator_test_tmp3 --disable-warnings --maxfail=1` → `3 passed / 0 failed`，`0.57s`；`PYTHONPYCACHEPREFIX=D:\电子书\服务器\lab_tmp\compile_cache_eval` 下 `py_compile` 通过。新增 evaluator metadata 的 paired manifest/trial spec/universe/method/rowset hash 与完整 denominator 字段。未联网、未启动服务、未调用真实模型；无成熟真实确认集时不作效果结论。

evaluator 仍不接真实 KG Store 的自动批处理，但已通过独立研究 API 暴露只读计算入口；API 不持久化、不改正式 evaluate。方法版本、完整分母和独立统计门禁继续由 W6 date-block bootstrap 与 W8 决策合同约束，禁止在确认集调参。

本轮新增文件 SHA-256：

- `analysis/research/paired_probability_evaluator.py`: `598F93B952C9C3D60B4C3554DCC5D1ABB4C35D4ED260CD2C54D314B595FEB02D`
- `tests/test_paired_probability_evaluator.py`: `B453327907301346B6C125EED22C72F4527E1628BDC27F7A7AF440621DB2814F`
- `docs/implementation/PAIRED_PROBABILITY_EVALUATOR_TASK_20261111.md`: `22BB0DC90A00FF9ED568E07FABBCCA2ED42B1E5F67952F7F7BDF901BC3D20F88`

## 2026-11-11 W5 配对概率研究 API 接入

新增 `POST /api/research/knowledge/evaluate/paired-probability`：沿用研究 API 的 Bearer/Basic 授权，仅调用研究 evaluator，返回 `evaluation_record` 和完整分母；请求不写 SQLite，响应固定 `formal_chain_touched=false`、`persisted=false`，正式 `/evaluate` 路由行为不变。可选 paired manifest/trial spec/universe hashes 必须为 64 位十六进制，metadata 透传并标 `research_only`。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_paired_probability_evaluator.py tests/test_paired_probability_api.py --basetemp D:\电子书\服务器\lab_tmp\paired_api_test_tmp --disable-warnings --maxfail=1` → `4 passed / 0 failed`；未联网、未启动服务、未调用真实供应商/模型；空 rows 保持 `not_evaluable`，不伪造效果。

本轮文件 SHA-256：

- `research/knowledge_graph/api.py`: `DDAA6C0716DD1909A29465A25703AA4E05FE1F7619F650018115024C34D79528`
- `analysis/research/paired_probability_evaluator.py`: `598F93B952C9C3D60B4C3554DCC5D1ABB4C35D4ED260CD2C54D314B595FEB02D`
- `tests/test_paired_probability_api.py`: `6542F143054F3B544F27444ADEBCDDB5EAE5A260F8137968EC3EFE86FFADD5C7`
- `docs/implementation/PAIRED_PROBABILITY_API_TASK_20261111.md`: `927D77F811B2857EA9A45A96768ADF4FF33B349D1836E40DD0F7456070CAABD6`

## 2026-11-11 W7 前瞻 shadow 槽位

新增 `analysis/research/forward_shadow.py`：在候选 `forecast_snapshot` 锚点时创建只追加 shadow 槽位，保留来源合同、授权状态、快照 revision/payload hash 和完整 pending 状态；未来只接受同一快照、同一目标版本的 `label_event` ledger。未成熟标签保持 `pending_label`，成熟后才转为 `complete`；错配、损坏、正式链路触碰均 fail closed。该模块不生成概率、不写正式 forecast、不接推荐或交易链路。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_forward_shadow.py` → `3 passed / 0 failed`；`PYTHONPYCACHEPREFIX=D:\电子书\服务器\lab_tmp\compile_cache_shadow` 下 `py_compile` 通过。新增采集时钟不早于锚点、来源合同非空、槽位哈希不可变校验；未联网、未启动服务、未调用真实供应商/模型；来源授权、成熟标签、效果与发布资格仍为 `unknown/pending`。

W8 决策合同已在后续提交完成；本段 W7 仍只描述 shadow 边界。不得把 shadow 槽位误接入生产评分。

本轮新增文件 SHA-256（提交前冻结）：

- `analysis/research/forward_shadow.py`: `3228ACC8C8B5675AA3C5ABD55156794E4D95123C38A2E088ACB98CA17DD65E09`
- `tests/test_forward_shadow.py`: `721029BA884AFBC45B3CF6A43A66A46D7CCE1F73BF51E8811FD5CDA925F5E168`
- `docs/implementation/FORWARD_SHADOW_TASK_20261111.md`: `28ECBB0776400C88F16D4D4D1E1C9CFE48FCF02C628F730CB164D4ECF0561BC2`

## 2026-11-11 W8 配对研究决策评审

新增 `analysis/research/paired_decision_review.py`：将 W2-W7 研究状态、配对/成熟分母、覆盖率、独立统计审查、模型增量、市场状态拆分和业务效应证据汇总为 `pass`/`fail`/`insufficient`。数据未 ready、成熟标签为 0、签名/审查/业务证据缺失时保持 `insufficient`；明确推断或业务失败才返回 `fail`。即使全部门槛齐全，输出仍固定 `production_status=research_only`、`production_update_allowed=false`，不修改生产权重、评分、推荐、概率或交易链路。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_paired_decision_review.py --basetemp D:\电子书\服务器\lab_tmp\decision_review_test_tmp --disable-warnings --maxfail=1` → `3 passed / 0 failed`；使用 `PYTHONPYCACHEPREFIX=D:\电子书\服务器\lab_tmp\compile_cache_decision` 做 `py_compile`。未联网、未启动服务、未调用真实供应商/模型。当前真实状态仍为 `insufficient`：成熟标签 N=0、来源/PIT/授权和独立统计签署未确认。

本地方案 W1-W8 代码合同已完成，统一真实数据回测和效果验收仍不能伪造；下一步仅能在真实授权、点时数据和成熟标签满足后运行研究 evaluator/bootstrap，并由独立审查决定是否有资格进入后续发布评审。

本轮新增文件 SHA-256（提交前冻结）：

- `analysis/research/paired_decision_review.py`: `F9355EB5131275442C950CDD7F2FCC987569EE920CBC44B998834AF8AFDD94F7`
- `tests/test_paired_decision_review.py`: `FBAFE6F1B3412B1769AB459CD8A20E6A44FA84B3A67D9F19764D1ABBEBBDB34C`
- `docs/implementation/PAIRED_DECISION_REVIEW_TASK_20261111.md`: `1D8D8FF9E5FA5B6ECED9F8F6A893AECA1FCAF29D383ABFD3C60293E4656C255B`

## 2026-11-11 W6 配对日块 Brier bootstrap

新增 `analysis/research/paired_daily_brier_block_bootstrap.py`：按连续交易日块重抽 evaluator 的日均 `delta_brier(M1-M0)`，固定最小块长 3、Monte Carlo 重抽下限 10,000、seed/method/input/report hash，并明确 `exploratory_only` / `pending_review`，不输出正式通过或生产决策。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_paired_daily_brier_block_bootstrap.py --basetemp D:\电子书\服务器\lab_tmp\bootstrap_test_tmp --disable-warnings --maxfail=1` → `3 passed / 0 failed`，`0.66s`；`PYTHONPYCACHEPREFIX=D:\电子书\服务器\lab_tmp\compile_cache_boot` 下 `py_compile` 通过。未联网、未启动服务、未调用真实模型。

当前 W6 仍未有独立统计审查或成熟确认集，不能宣称显著/准确率提升；下一顺序缺口是把研究 evaluator/bootstrap 的输出封装为不改正式链路的 API/运行清单，或在无授权/无数据时明确 `blocked_data/blocked_permission`。

本轮新增文件 SHA-256：

- `analysis/research/paired_daily_brier_block_bootstrap.py`: `EDD69DD10CD6634F29D68AC2EFE6597CDF3AB2BF57E28B7ED9F7C67B927BBA7A`
- `tests/test_paired_daily_brier_block_bootstrap.py`: `1C59768ADC9AE0D71B4A4C27D2E291D45BF1EDC57B53D6A408A39D2FA980394F`
- `docs/implementation/PAIRED_DAILY_BRIER_BOOTSTRAP_TASK_20261111.md`: `A182452138846ED08352BF700A62B9252D94043260B9101088638BAB5CF395D9`

## 2026-11-11 收盘后 EOD 采集与不可变快照

新增 `data_store/eod_snapshot.py`、`data_store/eod_collector.py` 和
`scripts/eod_collector_scheduler.py`，并在 `compose.yaml` 增加默认关闭的
`eod-collector` profile。收盘后批次按点时股票池逐代码核验：活动股票缺失、
重复/意外行、日期错位、证券状态未知分别计入完整分母；不再用固定行数阈值
把零星行情当作完整。请求 ledger 追加写入并对同 key 冲突拒绝覆盖，原始响应
写入 `runtime/research/eod_snapshots/<trade_date>/<snapshot_id>/raw/`，manifest
不可变且固定 `formal_chain_touched=false`。页面正式研判仍只读本地输入，不由
页面请求线程触发网络补数。Compose 主服务同时设置 `LUMO_PAGE_AUTO_FETCH=0`
（可由本地 `.env` 显式覆盖），`StockSuiteService` 在该模式下只读本地行情/EOD
快照并把 `data_fetch_policy` 返回给页面；补数职责归 `eod-collector` 后台 profile。

验证：`.venv-intraday/Scripts/python.exe -m pytest -q tests/test_eod_snapshot.py`
→ `7 passed / 0 failed`；新脚本 `py_compile` 通过，Compose YAML 用 PyYAML
解析通过。默认运行脚本只输出 disabled，不访问真实供应商。真实 Tushare 权限、
点时股票池、日历/新闻 PIT 覆盖与真实效果仍为 `pending/unknown`。

本轮新增文件 SHA-256：

- `data_store/eod_snapshot.py`: `090F5912762D81DF3BFD9F0AACBDF5FAEF2CD0A4A7658F70E988C095CF5C76CE`
- `data_store/eod_collector.py`: `5E9E2A27CE7BF77DC94282DD7547D9DF94F0AB18985F270B9F2F21454802646B`
- `scripts/eod_collector_scheduler.py`: `5395F0519A9AE741FABC4AA66CF8A27A3F5961530901005DBF3BE64A4ED2CEB7`
- `tests/test_eod_snapshot.py`: `02B361CBA9E210EEEC55B9C64758B0D263177F93E9D18C8CA32DF7891C6A1DE3`
- `docs/implementation/EOD_SNAPSHOT_COLLECTOR_TASK_20261111.md`: 本轮任务说明
- `webui/services/stock_suite_service.py`: `D0C01355C31713597D72EBC92BBA4F1EC718F2FB48B972C7D9CF02F3FB500E98`
- `tests/test_stock_suite_service.py`: `8FEBF0813AFF4DD46FEF1D66C230CBECE5C832D9F79590BB57AA732F083AC96D`
- `.env.example`: `6716F6E134AE9E2E792E922864ECC211D52781676D22B41F442DFD8A9F3D7CBF`
- `compose.yaml`: `D352A185AB431516B9F3F4433859FAF366F73C5064D6994A9C4F70B451C294A4`
