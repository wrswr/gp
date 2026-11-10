# P3 规格核对：旧三日漂移 B1 与后端迁移接口

日期：2026-10-27（Asia/Shanghai）  
阶段：只读规格核对；没有代码或测试改动。  
唯一写入文件：`docs/implementation/P3_BASELINE_FORMULA_WORKER1_20261027.md`  
依据方案：`docs/research/LUMO_REVIEW_PREDICTION_INTEGRATION_FEASIBILITY_20261027.md`（SHA-256 `5E5A9EFFE3AE1B50E5956F7EAE629662C5A75DC107491AED0277F5CC840D65B6`）。

## 1. 前端实现位置

`renderThreeDayScenario` 没有独立打包 JS 文件；它是未压缩、内嵌在 Jinja/HTML 模板里的原生 JavaScript：

- 主函数：`webui/templates/stock_analysis_home.html:3093-3353`。
- 高低价波动辅助函数：同文件 `:2903-2910`。
- 历史/预测六日行构建：`:3047-3058`。
- 历史范围解析：`:3060-3091`。
- `clamp` 与价格格式：`:3355-3363`；涨跌格式：`:2367-2370`。
- K线加载入口之一：`:612-621` 注册现有 `GET /api/stock-kline/:stock_code`；对应服务调用在 `webui/core.py:4311-4318`。

模板文件当前 SHA-256：`5D9FCBFCA14A6D0CFAC67791D87DC1A5AB36D8D1CC239AF917D233AF254827FC`。

## 2. 当前前端 B1 中线公式（逐字对应现有行为）

### 2.1 输入与时间切片

函数先要求当前 K 线周期为 daily（`stock_analysis_home.html:3093-3098`），再标准化记录、按 `date` 字符串升序、最多取最近 500 条（`:3101-3104`）。如果使用历史范围，按起止日期筛选；历史回放锚点取所选区间内前三根实际日线，非历史模式则取最新三根（`:3105-3119`）。模型输入 `modelRecords` 明确截止到第三根锚点日线，之后最多三根只用于事后核对（`:3120-3131`）。

实际计算收盘序列时，代码会过滤 `close` 非有限或 `<=0` 的记录，而不是保留缺口（`:3129-3130`）。因此 B1 的历史精确兼容版本会在坏收盘记录上压缩时间间隔；建议首个服务迁移版本保留该行为以做 parity，若改为拒绝缺口或按真实交易日索引，应登记为 B1.1/新目标版本，不能静默改变 B1。

### 2.2 中线中心值

对有效 close 序列 `C[0..n]` 定义 close-to-close 简单收益：

```text
r[i] = C[i+1] / C[i] - 1
r5 = 最近 5 个 r 的算术平均（不足时取现有全部）
r20 = 最近 20 个 r 的算术平均（不足时取现有全部）
mu = (r5 + r20) / 2
sigma_close = sqrt(最近最多 20 个 r 的样本方差，ddof=1)
drift = clamp(mu, -0.5*sigma_close, +0.5*sigma_close)
mid[h] = latest_close * exp(drift*h), h=1,2,3
```

代码位置：收益构造与至少 11 个有效 close 门槛 `:3129-3136`；均值、样本方差、波动 `:3179-3189`；漂移限幅和 `mid/upper/lower` 计算 `:3199-3205`。样本方差均值用同一最近最多 20 个收益，不做年化。

这条中线对数价格上的斜率固定；价格水平按指数形式递推，图上只给 1/2/3 日三个离散点连直线，不建模区间内的先跌后涨，也不会令三个期限独立转向。漂移只受收盘收益波动 `sigma_close` 的半倍限幅，不能用区间波动替代该限幅尺度。

## 3. 当前 B1 的情景带

辅助函数取最后最多 20 根记录，仅用 `high/low` 均有限、`high>=low`、`low>0` 的条目计算：

```text
variance_range[j] = log(high[j]/low[j])^2 / (4*ln(2))
sigma_range = sqrt(有效条目的 variance_range 算术平均)，有效条目少于 5 则为 null
sigma_band = max(sigma_close, sigma_range 或 0)
upper[h] = latest_close * exp(drift*h + sigma_band*sqrt(h))
lower[h] = latest_close * exp(drift*h - sigma_band*sqrt(h))
```

辅助公式/5条门槛在 `:2903-2910`；与收盘波动取较大值及区间在 `:3190-3205`。中心线漂移仍由 `sigma_close` 限幅，`sigma_range` 仅扩展边界。边界标注为约 ±1σ 情景；现有代码没有校准覆盖率，不能解释为概率区间或目标价（UI注释 `:3348-3351`）。若两种波动均为零或不可用，函数不画估算图（`:3195-3198`）。

## 4. 展示和舍入

计算阶段保留 JS Number 浮点值，没有中间固定小数舍入。页面格式化规则：价格 `toFixed(2)`（`:3359-3363`）；涨跌百分比带正号且 `toFixed(2)`（`:2367-2370`）；波动率换算成百分数后 `toFixed(2)`（`:3351`）。中线方向按第三日累计涨跌 `>+0.5%` / `<-0.5%` / 其他三个类别判断（`:3271-3272`）。表格的日收益和价格格式化同样复用 `formatChange/formatPrice`（`:3212-3218`）。

应由后端返回未舍入的浮点/十进制规范结果；前端只负责格式化，不能把两位小数值再次作为预测或复盘输入。

## 5. 与 B1 点预测分开的历史描述和回放

- “历史涨跌频率”使用不重叠三日收益窗口；从 `(有效 close 数量-1)%3` 起每次跨三根，窗口涨幅 `>0.5%` 计涨、`<-0.5%` 计跌，其余横盘；至少 20 个窗口才显示频率（`:3140-3157`）。这是同股历史频率，不是 B1 条件概率。
- 规则回放从 anchor 索引 10 起，每隔 3 根取样，使用当时前缀计算 B1 类漂移，预测 `exp(3*sampleDrift)-1`，方向信号阈值为 ±0.5%；命中分母只统计有方向预测（`:3158-3178`、`:3311-3312`）。它是被展示的简易历史方向回放，不是本次价格曲线的点误差评价。
- 回放中前缀 close 来自已经过滤无效 close 的压缩序列，而 `sampleRangeVol` 取未压缩 `modelRecords.slice(0, anchor+1)`（`:3169-3173`）；遇坏 close 时两者锚点可能错位。后端不能将这个回放数直接当作 B1 预测准确率验收；建议由正式审计按真实日期/锚点重建、固定分母，并单独报告。

## 6. P3 旧 B1 迁移规格建议

首版 `legacy-drift-b1` 只做确定性复现和冻结，不改漂移、波动、窗口、门槛或回放逻辑：

1. 建立唯一后端计算入口；前端 `renderThreeDayScenario` 保留区间选择、历史事实/趋势图和展示，但删除内联 B1 数值计算，改为渲染服务响应。
2. 输入必须是同一 K 线服务返回的日线记录快照，含 `input_contract`、数据来源、复权基准、`data_as_of/last_bar_at`、记录数/哈希、provisional 和数据质量状态。`StockKlineService.get_payload` 已在 `webui/services/kline_service.py:1351-1391` 生成合同；不要在预测服务里偷偷重取另一个数据源。
3. 在线起点取最新符合 P1 完成日线合同的收盘；如果是 provisional/未确认 K 线，拒绝作为收盘版 B1 锚点或显式生成另一个版本。历史回放按用户选择的前三根区间日线定锚，只传截至锚点的数据给公式；后续日线只作标签/图表，不进入输入摘要。
4. 记录三个独立期限槽位 `horizon_sessions=1,2,3`，每项包括累计收益估计、价格估计、可用/拒绝原因和 `target_at`。交易日目标日期只有交易日历已确认时才输出；否则保留 session offset，不能用自然日加法伪造目标日期。
5. 每个预测快照不可变。标签成熟/修订使用后续追加事件，不能覆盖原预测。幂等身份至少绑定代码、锚点、模型版本、输入哈希、目标规则版本；相同身份不同内容必须报冲突，不覆盖。
6. 把中线误差、方向、情景带覆盖分别验收；B1 的现有 ±1σ 带不是经过校准的概率区间。当前前端展示命中率不能替代同日期配对 B0 (zero return) 的独立研究结论。

## 7. 最小服务/存储接口（建议接口，不代表已实现）

```python
class DailyForecastService:
    def predict(self, input_snapshot: DailyInputSnapshot, model_ref: ModelRef) -> DailyForecastSnapshot: ...

class DailyForecastRepository:
    def save_immutable(self, snapshot: DailyForecastSnapshot) -> SaveResult: ...
    def get(self, forecast_id: str) -> DailyForecastSnapshot | None: ...
    def append_outcome(self, forecast_id: str, horizon: int, outcome_event: OutcomeEvent) -> None: ...
```

建议 `DailyInputSnapshot` 最小字段：`code, frequency="1d", adjustment_basis, records, input_contract, request_at, data_as_of, received_at, batch_id, input_hash`。`DailyForecastSnapshot`：`forecast_id, schema_version, code, anchor_date, anchor_price, model_ref={id/version/source_hash}, formula_version, input_ref, created_at, horizons=[{horizon_sessions,target_at,point_return,point_price,lower_scenario,upper_scenario,interval_method,availability,reason_codes}]`。预测值保持未舍入；比例单位统一为小数收益，并在字段名/合同中固定，前端格式化成百分比。

拟议服务的最小计算责任应是纯函数式 `predict(snapshot, model_ref)`：不自行联网、不读全局时钟、不自行选择股票池、不训练权重。入口复用现有 Robyn 应用；若 P3 任务卡决定加 HTTP 调用，可在 `webui/robyn_app.py` 同一应用加路由，但当前 `/api/stock-kline/:stock_code` 只是 K 线读取端点（`:612-621`），不应把预测与 K 线获取混在一个旧接口响应里。是否采用 `/api/daily-forecast` URL 留到 P3 实施卡确定。

存储可参考 `data_store/decision_snapshot_repo.py:1-30, 38-64, 72-174, 185-220` 的 JSONL 规范化、SHA256、跨线程/进程锁、fsync、不可变 run 和追加 outcome 模式；但它的 W4 schema/run/roster 是另一种领域合同，不应直接复用其 schema。现有 `webui/services/intraday_forecast_journal.py:50-160` 写入的是分钟预测，唯一键按分钟 `trade_date/code/anchor/model_version`，标签评价另有分钟语义；`data_store/schema.py:731-747` 的表也为 intraday 专用，不能把三日模型塞进其中。方案中的 `daily-forecast-v1` 应保持独立命名空间。

## 8. 实施前缺口/需冻结的裁决

- 当前 B1 位于前端模板；本核对未发现可直接调用的 Python 三日 B1 服务或不可变三日预测日志。P3 要新增后端实现和留档，但不是把一个已有后端函数简单搬线。
- 需要冻结两种模式输入合同：当前预测与历史窗口回放。前端历史模式用区间第一至第三条实际日线作为预测锚点，而不是区间最后日期；前端当前模式用最新三条日线的最后一条。
- 前端 `closes.filter()` 会压缩无效收盘的时间索引，P1 可能要求坏行显式处理。P3 应先做 B1 parity 的基线名称/哈希，再将更严格数据拒绝行为注册为另一个实现版本；在任务卡确认前不能同时“修公式”和声称复现。
- 中线跨期限同方向是旧漂移模型结构性质；若之后采用三独立回归，必须以新模型 ID/version 输出，不能沿用 B1 名称覆盖原值。
- B1 目前只是点值情景和未校准波动带；没有证据支持它具备已校准概率、买卖点或预测准确率保证。

只读复核对象 SHA-256：

| 文件 | SHA-256 |
|---|---|
| `webui/templates/stock_analysis_home.html` | `5D9FCBFCA14A6D0CFAC67791D87DC1A5AB36D8D1CC239AF917D233AF254827FC` |
| `webui/services/kline_service.py` | `6B2DB308E81BAB91944D4EA5AB50B694554346522E8DB156F45D7A033E85C17B` |
| `data_store/decision_snapshot_repo.py` | `D61214D3CCCA16F6EFDFE35B322DBCB37636C4EB4EBAD9DE31A67B01AAB2FD0C` |
| `webui/services/intraday_forecast_journal.py` | `80A5DF67D98D0376CC93ED809A724B0C76ABB00512F13EEF7A4FBF1FC9E3D54A` |

本阶段没有修改源码、没有运行测试、没有调用供应商/真实预测/服务，也没有触碰生产目录。此规格报告不等于 P3 实现或 B1 效果确认。
