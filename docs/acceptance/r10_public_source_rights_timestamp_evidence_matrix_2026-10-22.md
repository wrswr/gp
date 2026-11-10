# R10 公开数据源条款、5 分钟时间语义与完整性证据矩阵

日期：2026-10-22（Asia/Shanghai）  
范围：仅核对隔离实验室既有材料、现有适配代码和可公开访问的来源文档。未登录供应商账户，未请求或下载行情数据，未联系供应商，未读取生产数据库/WAL，未运行模型、预测评分、回测或效果测试；未更改生产代码、模型、采集器、冻结协议或既有结果。

## 裁定

**数据使用权：仍 BLOCKED / 未证实。** 在本轮公开来源中，Tushare Pro 的分钟数据页明确写明须单独开权限、用途限于策略研究和学习且不得用于商业目的。没有本项目账户、licensee、书面授权范围或产品版本的证据，因此不能据此放行项目用途。BaoStock API 文档、efinance 客户端及 Eastmoney EMQuant 产品文档都不能替代项目具体数据服务/账户条款；尤其不能把 EMQuant 的账户权限转移到项目代码使用的 Eastmoney push2his 公共 K 线 URL。

**5 分钟 bar 边界：对主要代码路径仍未知。** BaoStock 文档把 time 定义为交易所行情时间并给出格式，但没有在原 API 文档中声明每根 bar 的闭开边界；另一个第三方 .NET binding 文档将例值解释为 bar 结束时间，但不是 BaoStock 产品保证，故只作为需向来源方核验的线索。Tushare 示例展示 trade_time，但没有说明该时间是 bar 起点、终点或可用时间。efinance 展示日期字段和 klt=5 参数；其源代码实际请求 Eastmoney endpoint，但没有提供正式的 bar-boundary SLA。Sina 的具体历史 K 线端点未找到可验证的官方分钟线时间语义文档；现有应用代码对 Sina/efinance 5m 响应硬编码 bar_timestamp_convention=end，这只是代码映射，不是供应商证据。

**修订与 completeness watermark：所有候选均未证实。** 检查到的公开产品/API文档没有为本项目样本提供逐行 revision/supersedes 链、first_available_at、真实本地 received_at，或精确绑定证券池、交易日历、频率、复权口径的 completeness watermark。接口调用成功、返回 48 条日内记录或文件 SHA-256 一致，都不能证明历史决策时点可得、源已最终化或不存在缺槽。

## 来源级证据矩阵

状态定义：**已公开核验**只表示列出的公开文档明确写了该事实；**未找到**不是供应商拒绝，也不是法律结论；**项目未知**表示没有本项目账户/书面文件/行级证据。

| 来源/产品 | 公开条款与软件许可边界 | 5m字段和时间语义 | 修订、可得时间、完整水位 | 本项目状态与结论 |
|---|---|---|---|---|
| BaoStock 历史 K 线 API | 本轮可访问的 BaoStock Python API 项目文档说明 API 能返回历史 A 股 5 分钟数据，允许 frequency="5"；本地 probe manifest 另记客户端包 BSD。API 文档或客户端许可证均未构成本项目数据服务许可、缓存/留存/训练/展示/再分发授权。BaoStock 产品的、适用于本项目主体和用途的完整现行书面条款未定位。 | API 文档列分钟字段 date,time,code,open,high,low,close,volume,amount,adjustflag，称 time 为交易所行情时间、格式 YYYYMMDDHHMMSSsss。未说明 bar 起点/终点及闭开区间。第三方 .NET binding 文档把某格式例值称为 bar 结束时间，但不作为权威产品保证。项目 probe 中样例时刻与 end-label 假设相容，不能由此证明边界。 | 本地 probe 576 行/4只证券/3日；没有逐行 first-available、received、revision、supersedes、row hash 或水位。API 文档没有被核验到对上述字段的产品承诺。 | **接口/格式局部可读；rights、实际分钟来源条款、时间边界、PIT、修订和完整性均未确认。** 仅限既有隔离审计材料，不能进入训练、生产或评分。 |
| Tushare Pro 历史分钟（pro_bar）与实时分钟（rt_min） | 官方分钟获取说明：分钟接口要单独开权限；数据只供策略研究和学习，不允许商业目的；服务端收盘后处理，约 17–21 点完成。实时分钟页也说明“A股分钟RT”需单独开权限。页面明确商业用途限制，但本项目账户/主体是否获准做研究、留存和具体派生用途仍无证据。 | 官方文档列 1/5/15/30/60 分钟频率；历史分钟返回字段含 trade_time，实时分钟返回 time。文档示例展示时间字符串；未声明 5m 标签代表 bar start/end、区间闭开语义或某一历史版本首次可得时间。 | “17–21点处理完成”是日常处理时段说明，不是逐证券、逐交易日、逐版本的 final watermark 或历史时点可得证据；未核验到行级 revision/supersedes、回补/撤回状态或完整性回执。 | **公开条款存在明确非商业限制；项目许可和数据审计链未知。** 不能把有 token、试用权限或积分当成权利；未获本项目用途书面确认前不请求/留存/训练。 |
| efinance Python 客户端（底层 Eastmoney） | GitHub 仓库是客户端代码/文档，不是行情服务授权合同。软件 license 与 Eastmoney 数据服务权利、缓存/留存、研究训练、展示/再分发分开审查。 | 客户端文档支持单股票历史 K 线、klt=5 和复权参数；其实现请求 push2his.eastmoney.com/api/qt/stock/kline/get，输出字段由客户端映射。软件接口说明未给出可审计的 bar start/end 保证。项目将 efinance 作为 fallback，不能因此形成独立的第二数据源。 | 开源实现展示接口参数和解析流程，不提供产品级行首次可得/修订/撤回/complete watermark 保证。 | **客户端代码可核；底层服务的项目授权、历史 PIT 和完整水位未知。** 仅确认它与 Eastmoney endpoint 的代码关系，不确认 Eastmoney 对该用途的授权。 |
| Eastmoney EMQuant API（对照产品，不等同 push2his 公共端点） | Eastmoney 发布的 EMQuant API 手册是单独的账户/权限型产品资料。即使有 EMQuant 账户/权限，也不能据此推定项目匿名调用的 push2his HTTP endpoint 拥有相同许可或 SLA。该手册未被用于证明本项目授权。 | EMQuant 文档展示产品/API 概念，但本轮没有找到足以映射到项目 push2his 数据字段及 5m bar boundary 的精确契约。 | 未确认对项目当前 endpoint 的 revision、水位及历史 available_at 保证。 | **产品不匹配，不能外推。** 需明确具体产品、账户及用途后，重新核对对应版本条款。 |
| Sina Finance K 线 endpoint（现有 5m 主要代码路径） | 本轮未找到 Sina 官方公开页面为当前 money.finance.sina.com.cn/.../CN_MarketData.getKLineData endpoint 提供可验证的历史数据权利、研究训练、持久缓存、衍生展示或再分发条款。非官方博客/客户端示例不能代替条款。 | 现有应用请求 scale、datalen 等参数并解析 day/open/high/low/close/volume；对于 5m，应用输出硬编码 end convention。供应商文档并未被找到来支持该约定。 | 响应/缓存结构未留存经验证的行级 first-available、revision chain、finalization watermark；缓存更新时间不等于源事件时间或历史可得时间。 | **项目代码路径已知，来源方权利与 bar 语义均未知。** 在拿到 exact endpoint/product 条款及语义证据前不能用作确认性 PIT 标签/特征。 |
| 同花顺/Xueqiu 抓取、旧混源 OHLCV 缓存 | 本地 R7/R9 记录未能识别实际产品、账户、licensee、具体授权条款；抓取代码或可访问网页不构成数据权利。 | 旧存储 schema 不足以逐行识别来源/版本/时间戳规则，不能把跨源字段名视为统一语义。 | 未保留足以恢复每行 provider/version/first-available/received/revision/watermark 的材料；同码时间重叠也不能自动证明源独立或可拼接。 | **责任、权利、来源映射和数据质量全未证实。** 在行级 provenance 证据出现前继续将混源旧行标为不可审计。 |

## 可引用的一手/来源文档及其边界

- Tushare 官方分钟数据说明（单独权限、研究/学习用途、非商业限制、约 17–21 点完成处理、分钟频率和接口示例）：[如何获取分钟数据](https://tushare.pro/document/1?doc_id=234)。
- Tushare 官方实时 A 股分钟接口说明（rt_min 频率/字段及“A股分钟RT”单独权限）：[A股实时分钟](https://tushare.pro/document/2?doc_id=374)。
- BaoStock Python API 项目文档（历史 5m 查询、分钟字段和 time 格式/交易所行情时间描述）：[BaoStock Python API 文档](https://github.com/zxygithub/baostock/blob/master/docs/pythonAPI.md)。这是接口文档，不等于具体数据用途授权合同。
- efinance 上游实现直接展示对 Eastmoney push2his endpoint 的请求、klt/fqt 参数和客户端字段映射：[efinance common getter](https://github.com/Micro-sheep/efinance/blob/main/efinance/common/getter.py)。这是开源客户端实现，不是 Eastmoney 产品权利说明。
- Eastmoney EMQuant 产品手册可证明另有账户/权限型数据产品，但不应与项目使用的 public push2his endpoint 混为一谈：[EMQuant API 文档](https://quantapi.eastmoney.com/Upload/EMQuantAPI_Python.pdf)。
- 关于 Sina endpoint、BaoStock 项目数据条款及具体 timestamp boundary，本轮未找到足以证明本项目用途/边界/修订水位的官方来源。不得用搜索摘要、论坛帖子、第三方库许可证或其他市场的数据语义补齐。

## 项目侧责任与待交付材料

R9/R10 责任矩阵中建议了岗位，但项目内尚无正式人名任命；下列“责任人”均指需要项目负责人指派的角色，不能视为已任命或授权批准。

| 缺失证据 / 文件归属 | 责任角色（待项目方正式命名） | 必须提供 | 重审触发点 |
|---|---|---|---|
| 产品、账户、主体、用途授权；docs/acceptance/r7_intraday_source_rights_and_manifest_2026-10-22.md | 项目数据权利审批人 / 实际 licensee | 与精确 provider、产品/API、账户及主体对应的书面现行条款；逐项注明访问、缓存/备份、留存/删除、离线研究、训练、内部衍生使用、展示/转发、原始再分发和适用日期/地域/环境。 | 任何新数据请求、长期留存、训练、展示/转发前；供应商、产品、账户、主体或用途变更后。 |
| 5m 时间边界/时区/延迟/修订/水位；docs/acceptance/data_intake_manifest_spec_2026-10-22.md | 数据源/适配器负责人 | 对精确产品版本的正式文档或可审计书面答复：bar start/end 与闭开语义、时区、首次发布和历史可得、延迟、修订/撤回、最终化和完整水位；存档来源版本/hash。 | provider/API/schema/频率/复权方式变更后；每个新数据包准入前。 |
| 每行来源台账与接收时钟；未来来源包的 lab_tmp/data/<source-specific-package>/manifest.json | 采集/数据台账负责人 | 获准后按真实事件留存请求参数、provider/product/version、raw response/file hash、first_available_at、首次完整收到的 received_at、revision/supersedes、row hash、重试/缺失原因及水位原始证据；不得回填旧 received_at。 | 新来源首次采集；采集器/缓存逻辑/schema 改变；每次批次哈希不一致时。 |
| PIT 股票池/日历/交易规则；docs/acceptance/current_data_readiness_matrix_2026-10-22.md | PIT 证券主数据与日历负责人 | 含退市证券的历史 security master；逐日上市/退市、板块、ST、停复牌、交易资格、交易日/时段和限价规则版本及其 effective/published/available timestamps 和来源。 | 任何全市场覆盖、选股分母、交易可行性或标签目标日计算前；市场规则或名册版本更新后。 |
| 每期限成熟标签账本；样本包 manifest 与标签验收文件 | 研究/标签负责人 | 固定 target definition/version、observation key、预测/cutoff、target_at、label maturity_at/status/missing_reason、目标行 hash、目标 source/version 和 completeness evidence；将 eligibility、label maturity、model abstain 分列。 | 新数据包首次评分前；目标/来源/成熟规则变更时。 |
| 独立准入记录；docs/acceptance/r10_public_source_rights_timestamp_evidence_matrix_2026-10-22.md | 独立数据准入复核人 | 按每种“数据用途”分别复核书面 rights + manifest + 文件/行 hash + PIT 时钟 + 股票池 + 成熟分母，并签署 allowed/denied/unknown 的边界及依据。 | 每个新供应商/产品/账户/用途/版本或新冻结包进入任何实验之前。 |

**补证责任说明：**以上交付是项目侧缺失证据；本轮没有把责任虚构为供应商拒绝，也没有推断用户、公司或任一分支成员为 licensee/审批人。当前成熟标签分母仍为 0，故任何预测率、Brier/LogLoss、成本后收益都不可评估。先补足权利与真实来源/时钟/水位，再独立审查数据门；通过数据门也不等于预测方法有效。

## 本轮变更与审计留痕

- 新建本矩阵；学习索引追加 R10 结论。
- 只读核对既有 R9/R7 文档、孤立 BaoStock manifest/sample 结论、现有 Sina/efinance 代码映射，并浏览公开产品/接口文档。
- 未执行供应商登录、API/行情请求、下载、生产数据库读取、模型/评分/回测/测试、采集或修改生产流程。
- 当前来源权利和效果数据门保持 **BLOCKED / NOT EVALUABLE**。

