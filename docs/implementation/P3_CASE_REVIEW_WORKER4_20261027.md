# P3a 独立验收用例审查（Worker 4）

日期：2026-10-27（Asia/Shanghai）  
范围：只读审查 `INTEGRATION_P3_TASK_CARD_20261027.md` 的 P3a F01–F10，可执行前提、枚举与边界；随后检查组长固定测试文件是否已形成。未改源码/测试，未运行测试。

## 结论

**P3a 当前不可进入固定验收；F01–F10 尚无组长测试文件可审。** `tests/test_daily_forecast_service.py`、`docs/implementation/P3_ACCEPTANCE_LEADER_20261027.md` 和 `lab_tmp/p3_integration_20261027` 均不存在。静态检查到的隔离服务文件 SHA-256 为 `90A071C0A61694F766D38E613AF69EBBF92B285F60C7581716ACF6C8187C0B12`。该服务有多项与已冻结卡片不符的接口/门槛，不能仅补测试来适配当前代码；先按唯一写者流程修正服务并冻结哈希，再由组长落 F01–F10 测试。

当前缺少明确的可用/不可用返回枚举实现：输入和数值异常多数通过 `ValueError` 退出，而任务卡要求返回结构化 `data_status=unavailable`、稳定 `reason_codes`、三期限 `point_return/point_price=null`。期限目标状态也应冻结为 `target_resolution=confirmed|unconfirmed`，初始 `label_state=pending`；当前代码使用 `target_date_status`，没有统一 `data_status/reason_codes/origin_mode`。

## 可执行前提与枚举核对

| 项目 | 任务卡冻结要求 | 当前静态实现 | 审查 |
|---|---|---|---|
| 服务签名/时钟 | `predict(input_snapshot, model_ref, *, generated_at, request_id, calendar_ref=None)`；所有时间调用方注入 | `generated_at` 可省略，省略时服务调用 `datetime.now()`；输入是 `calendar_confirmed/target_dates` 而非验证 `calendar_ref` | 阻塞：签名不符且违背纯服务/无读钟要求 |
| 模型枚举 | `zero-return-b0-v1`、`legacy-drift-b1-v1` | 只接受 `B0`、`B1`，输出版本 `daily-close-*-v1` | 阻塞：身份/公式版本不兼容，未知模型也只是抛异常 |
| 输入身份 | code、exchange、anchor_date、records、input_contract、origin_mode | 只处理 code、records、input_contract；无 exchange/anchor_date/origin_mode | 阻塞：无法审计市场、截止与回放来源 |
| P1/完整性门 | schema、1d、64 hex、整数行数、last_bar=anchor、可用、当前模式获准、完整调整口径、已完成日线 | 检查 schema、1d、hash、行数数值相等、available、complete、analysis_allowed、provisional=false；没有要求 `record_count` 必须整数；未拒绝 adjustment/source unknown；未对账 anchor_date | 阻塞：浮点行数可能借相等语义通过，未知复权仍可预测 |
| 时间/未来行 | 严格升序唯一；每根不晚于冻结 anchor；生成时间 aware 且晚于/等于 anchor | 检查升序和唯一日；无 anchor_date/future-record 比较；aware generated_at 只在显式提供时要求，且未与 anchor 比较 | 阻塞：未来记录/早于锚点的生成时间可进入结果 |
| 行为模式 | `prospective` 与 `retrospective_reconstruction` 分离；历史重建保留原资格/原因 | 无 `origin_mode` 分支；只要求 `analysis_allowed=true` | 阻塞：历史回放不可表达，历史资格语义未实现 |
| 期限状态 | 每期 `target_resolution=confirmed|unconfirmed`；日历未知仍保留数值、日期 null | 使用 `target_date_status`；非空任意 `calendar_ref` 即可配 `calendar_confirmed=true`，不核验字段/交易所/覆盖/时间 | 阻塞：可伪造已确认日期 |
| 输出/失败 | schema、数据状态、原因、锚点、引用、模型引用、三个完整期限；拒绝时三期 null | 返回结果缺 code/exchange/origin_mode/data_status/reason_codes；异常直接退出；没有 unavailable 三期限 | 阻塞：调用方无法按 API 合同渲染/审计失败 |

## F01–F10 独立 oracle 与边界审查

以下是组长冻结用例应覆盖的独立期望；oracle 不得调用被测函数、共享其中间量或只断言字段存在。每个服务调用应使用合成 P1 输入和显式 aware `generated_at`，并将输入副本前后比较。数值比较按卡片 F02 的 `rel_tol=1e-12, abs_tol=1e-12`；所有有限结果用严格 JSON 编码（`allow_nan=False`）。

| ID | 必须独立计算/固定的断言 | 当前静态实现可测性/结果 |
|---|---|---|
| F01 | 手算 B0：给定 anchor `123.45`，h=1/2/3 的累计 return 均为 `0`、point price 均为 `123.45`；interval 无波动依赖，label 初始 pending。 | B0 算术主体匹配；只接受 `B0` 别名，缺少卡片的完整输出/状态合同。 |
| F02 | 由冻结 JS 公式独立写 oracle：`r[i]=C[i]/C[i-1]-1`；`mu=(mean(last5)+mean(last20))/2`；样本 std `ddof=1`；`drift=clip(mu,±0.5*sigma_close)`；h 价格为 `C[t]*exp(drift*h)`，return 为 `price/C[t]-1`。分别固定 11 根、21 根、长样本黄金结果及公式源 SHA。 | 代码公式主体使用 20 return；但服务错误要求至少 21 根日线，11/21 边界与卡片不符。11 根应可算（有 10 个收益）；21 根含 20 个收益。 |
| F03 | 独立构造正/负收益窗口使 `mu` 超过上下限，核验 drift 恰为 `±0.5*sigma_close`；复制同一 close、只改 H/L，使 sigma_band/上下界改变而中线三点完全不变。 | 中线限幅公式可核；服务未返回 sigma、上下情景或 interval 结构，无法断言 range 只影响情景带。 |
| F04 | 边界固定：10 根 close 拒绝、11 根有效正波动可用；21/长样本；close 常数导致 B1 `sigma_band<=0` 不可用但 B0 仍成功；至少 5 根合法 H/L 才能产生 range 项；有限极值导致中间溢出时返回 null+原因、不抛未捕获数值异常。 | 当前 11 根被错误拒绝；B1 `sigma_band<=0` 门未被单独验证；`expm1/price` 溢出没有结构化失败处理。 |
| F05 | 独立参数化坏行：非对象、缺/非法/重复/乱序日期、bool/NaN/Inf/非正价、OHLC 越界、未来行、hash 格式/行数类型或数量不符、last_bar/anchor 冲突、未知 adjustment、缺 P1 合同；逐项都应得到 unavailable+稳定原因且三期点值 null，不压缩/排序/拼接窗口。 | 多数行级结构会抛错；float `record_count=实际数量` 可通过；未检查未来行、anchor_date 和 adjustment；无结构化 unavailable 断言面。 |
| F06 | `provisional=true` 与 `provisional=null/缺失` 均拒绝收盘模型；已有完整、确认收盘锚点即使落在休市日也不能因“今天休市”被拒绝。 | provisional 非严格 false 会抛错，符合拒绝方向；服务不读取“今天/开市状态”，故周末锚点不会被现在代码主动拒绝。需要用结构化失败返回冻结枚举。 |
| F07 | 两种 `origin_mode`：prospective 必须 `analysis_allowed=true`；retrospective 可在保留原 `analysis_allowed=false` 和原 reasons 下按历史结构重建，但绝不提升为 current/prospective 资格；两种模式的 ID 不相同。 | 无模式字段，且任何 `analysis_allowed=false` 均拒绝，历史重建合同不可执行。 |
| F08 | 有效 calendar_ref 含 exchange/source/version/aware as_of/覆盖起止/open_dates/complete；独立从 anchor 后开市日算三个目标。节假日夹在目标间不得用自然日补；缺字段、错交易所、as_of 晚于生成、覆盖不足、重复/乱序/非法 open_dates 时三期 target null、resolution unconfirmed，但合法数值仍保留。 | 只检验 caller `calendar_confirmed` 是 bool、targets 三个日期及 calendar_ref 为非空 dict；没有独立日历推导或字段校验，任意日期可能标确认。 |
| F09 | schema/key/单位固定；每期独立含 horizon、target、resolution、point return/price、interval、pending；return 等于 price/anchor−1，未中途舍入；输入不变、结果严格 JSON；同 request+合同下改变 generated_at 不改变 ID/既存快照身份，改变输入/模型/目标合同产生新 ID。 | 期限数值未舍入、B0/B1 ID 绑定 input/model/target/request，generated_at 不在身份里；但 key 名/输出 schema 不符，未检验持久化首次快照语义（属 P3b）。 |
| F10 | B1 interval 明确 `method=legacy_uncalibrated_1sigma`、`nominal_coverage=null`、`calibration_n=0`、`interval_target=close_scenario_not_calibrated`，禁止概率化/路径覆盖话术；B0 不因零波动不可用；输入失败/未知模型不返回旧 forecast。 | 没有旧预测读取路径且 B0 独立于波动，符合不回退/基准性质；`interval=None` 缺少冻结的未校准结构；未知模型直接异常而非 unavailable 响应。 |

## 组长测试材料检查

- `tests/test_daily_forecast_service.py`：不存在，F01–F10 没有测试代码可审。
- `docs/implementation/P3_ACCEPTANCE_LEADER_20261027.md`：不存在，未见源码/测试冻结哈希或 runner 日志。
- `lab_tmp/p3_integration_20261027/`：不存在，未见 before/processed 隔离材料。
- 因此没有测试结果可评审，本报告不替代组长测试审查，也不表示任一 F 项通过。

## 供唯一写者/组长处理的阻塞项

1. 按任务卡签名与枚举改正 P3a 接口：必须注入 `generated_at`，只接收两种冻结模型 ID，返回完整 unavailable 合同；引入 `origin_mode` 与结构化原因。
2. 收紧输入：整数 record_count、显式 adjustment/source、exchange/anchor_date 对账、未来行拒绝、P1 日期/数值边界；明确历史 reconstruction 不晋升分析资格。
3. 把 B1 最小样本修正到卡片门槛 11 根；补齐 σrange/σband 与 interval 未校准结构，严格匹配冻结旧 B1 数学公式及有限数值失败路径。
4. 只用完整且可验证的 calendar_ref 推导 1/2/3 开市目标；缺证据应为 unconfirmed 但保留点估计，不信任外部 bool/date 组合。
5. 以上变更冻结服务源码后，组长再创建并冻结独立 oracle/测试 hash，提交 F01–F10 测试供本审查复核。此阶段不得开始 P3b 或 P4+。

审查边界：仅静态检查任务卡、既有规格材料与隔离服务源码；未修改源码/测试、未运行测试、未调用真实行情/模型/服务。P3a 仍未验收；P3b、P4–P9 仍未开始。

---

## P3b R01–R09 仓储候选复审（后续只读委派）

日期：2026-10-27。按最新委派，以 P3a 已验收为前提，只读审查隔离副本的 P3b 仓储候选及组长测试材料；不重新审 P3a，不改源码/测试，不运行测试。

### 结论

**仓储候选未达到 P3b 固定测试/验收前提；R01–R08 有实质缺口，R09 的 runner 证据缺失。** 候选 `data_store/daily_forecast_repo.py` SHA-256=`62384D09358084D07F4A10FF8992F40E2345E7C0A545102737F2FD3430AEA871`。组长的 `tests/test_daily_forecast_repo.py`、P3b frozen manifest 和 P3B acceptance report 均不存在；现有 `lab_tmp/p3_integration_20261027` 只有 P3a 相关材料。故没有 R01–R09 固定用例可供复核，也没有仓储测试运行结论。

候选来源也需厘清：当前 `P3_IMPLEMENTATION_WORKER1_20261027.md` 明确写着“P3b仓储及其他源码未改”，而仓储候选文件已经存在。源码所有权要求工人1是 P3b 唯一业务写者；应由工人1确认/冻结该文件来源和哈希，再交测试/审查，不能把既有文件存在当成合法实现或验收凭据。

### R01–R09 逐项静态判断

| ID | 静态检查与缺口 | 判断 |
|---|---|---|
| R01 创建/读取同一快照 | `create_snapshot` 写 `snapshot.jsonl`，`get_snapshot` 读唯一 JSON 行，基本 happy path 可往返；但任务卡接口名 `create_forecast/get_forecast/append_status/append_label/list_events/labels` 未实现，候选提供的是 `create_snapshot/get_snapshot/append_status_event/append_label_event/read_*`。读取不核验 snapshot hash/commit 状态，且读接口不返回 labels/events 组合视图。 | 部分；接口与完整读取合同缺失 |
| R02 稳定重试/新版本/同 ID 冲突 | 服务生成确定 ID 时，正常重试可能落同目录；仓储只比较已有 `idempotency_hash`。同 ID、同 identity hash 但其它预测字段被改时仍返回 `duplicate_identical`，未比较允许差异仅 `generated_at` 的完整规范内容，也不返回首份 snapshot。request_id 不同合同新 ID取决于外部服务；仓储没有请求索引/按 request_id 查询，不能证明同请求多版本关联。 | 不通过 |
| R03 安全 ID/路径 | `forecast_dir` 将 ID 限定为 `dfv1-` + 32 小写 hex，不接受 `..`、分隔符或绝对路径，直接路径穿越用例应被拒。root 本身由构造器调用方提供；未见仓储把 root 限制到 P3lab。 | ID 路径检查可用；测试隔离另待组长证明 |
| R04 线程并发幂等 | 同一 ID 竞争时没有创建锁；首线程 `mkdir` 后尚未写 snapshot，第二线程会看到目录并在 `get_snapshot` 得到 FileNotFound；若 snapshot 已写而 events/labels 未完成，第二线程可能把未完成目录当 duplicate。流锁只覆盖 append，不覆盖请求身份解析/快照创建。 | 不通过 |
| R05 中断/损坏/hash/commit | 创建直接 `mkdir` 后写正式 `snapshot.jsonl`，非临时文件替换；无 commit marker。`get_snapshot` 只解析 JSON/检查行数，不核验创建事件里的 `snapshot_sha256`，也不核验各行事件/标签 hash。崩溃后 snapshot 已存在即可被读取或 duplicate；坏 JSON 只抛解析异常，没有 fail-closed 的损坏状态接口。horizon 列表用过滤非 dict 的推导校验，畸形附加行可能通过前置检查后在正式写入中途触发异常。 | 不通过，原子可见性与损坏检测缺失 |
| R06 稳定事件去重/冲突 | `append_status_event` 和 label append 都有事件 ID；锁内同 ID 同 hash 去重、异内容拒绝，happy path 基本符合。初始创建事件没有 commit/状态完整性校验；label JSONL 与 status JSONL 分属两把锁，二者间崩溃可能留下 label 已写、status 未写的部分提交。 | 部分；独立事件流可去重，跨流一致性未保证 |
| R07 标签成熟证据 | 当前只要求 `source` 是非空 dict、actual_close 非空、target_at 与 source_complete_through 有值。没有校验 close 为有限正数；source/version/observed_at/complete=true；source_complete_through_date 为日期且不早于 target；证券、交易所、目标日、复权口径与冻结 forecast 匹配。target_at 原本为 null 时可由调用者任意提供日期后标 mature。也未在仓储中计算 `actual_close/anchor-1`。 | 不通过 |
| R08 标签修订/保留/查询 | 原标签追加保留；supersedes 只验证 ID 存在且 horizon 相同。未验证目标日一致、被替代标签是当前 head、版本递增、旧标签未被重复分叉替代；没有“当前标签”读取接口，也没有对账修订事件/label hash。 | 不通过 |
| R09 写入隔离 P3lab | 仓储接收任意 root，并可写 `root/daily-forecast-v1/...`；测试文件、冻结清单及运行日志未出现，无法证明测试只写 P3lab。显式 root 便于隔离，但不是隔离保证。 | 未证实/阻塞 |

### 组长材料与审查边界

- 存在 P3a 文件 `tests/test_daily_forecast_service.py` 和 P3a runner 记录；这不构成 P3b R01–R09 用例。
- `tests/test_daily_forecast_repo.py` 不存在；`P3_ACCEPTANCE_LEADER_20261027.md` 不存在；`FROZEN_TEST_MANIFEST_P3B.txt` 不存在。
- 未运行测试或任何仓储写操作；没有用临时目录创建预测快照。
- 本复审只读仓储候选、任务卡、P3 实施记录与 runner 文件清单；P3a 验收按最新委派视作已完成，不在此处重开。

### P3b 解阻顺序建议

1. 工人1先确认并接管候选仓储文件，按卡补 request/id 锁序、内容冲突比较、临时文件+原子提交/commit、hash 读取校验和 root 内路径策略；不得由测试作者改业务实现。
2. 补齐日线标签证据合同：精确 target/source/版本/观察时间/complete 水位/证券与复权对账；仅接受正有限 close；计算实际 close return；修订采用单一 head、严格递增版本和 supersedes 链。
3. 冻结上述源码后由组长独占写 R01–R09 测试及 P3lab guard/manifest，重点注入每个原子写阶段中断和同 ID 并发竞争。待固定测试文件出现后再复审测试 oracle/分母。

P3b 当前仍未验收；不因 P3a accepted 或仓储候选存在而开启 P4+。
