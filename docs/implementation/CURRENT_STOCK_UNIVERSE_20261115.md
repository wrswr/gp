# 当前版本股票范围说明（2026-11-15）

## 结论

当前版本所有**个股研判、个股预测、批量选股、机会候选评分和日线采集**统一限定为沪深主板 A 股。代码规则集中在 `data_store/stock_universe.py`，运行代码不得再各自维护一份板块前缀。

当前允许的证券代码前缀：

- 深市主板：`000`、`001`、`002`、`003`
- 沪市主板：`600`、`601`、`603`、`605`

当前排除：创业板（`300`）、科创板（`688`、`689`）、北交所（`4`、`8`、`92`）、B 股、指数及其他不在上述代码范围内的标的。来源同时提供证券名称时，`ST`、`*ST`、`S*ST`、`SST` 也会被排除。

> 证券代码本身不能判断 ST 状态。因此，只收到六位代码而没有名称/证券主数据的入口，可以确定拦截非沪深主板代码，但不能仅凭代码确定它是否为 ST。拿到名称的行情列表、候选池和单股在线报价入口会继续执行 ST 名称过滤。要让未来的代码-only 批量下载也严格排除 ST，应先给请求名单关联可信证券主数据；不得把“未识别 ST”写成“确认非 ST”。

## 已落地的运行边界

| 流程 | 统一范围的落点 | 越界处理 |
|---|---|---|
| 单股研判、AI 解读、个股资金排名 | `webui/services/stock_suite_service.py`；`webui/core.py` 在线行情入口；`webui/robyn_app.py` 个股接口 | 返回范围错误，不继续分析；行情返回 ST 名称时停止 |
| 日线预测 | `webui/robyn_app.py` 的预览/正式预测接口；`webui/core.py` 的预测编排入口 | 创建预测前拒绝 |
| 研判专用日 K | `webui/core.py` 的个股上下文、交易计划和日线预测编排；`/api/data/ensure` 的研判数据补齐任务 | 研判入口或研判补数请求拒绝范围外代码。通用 `/api/stock-kline`、底层 OHLCV 下载库仍保持通用，供量化/历史研究调用 |
| 手动批量研判 | `webui/services/analysis_jobs.py` 请求解析；`analysis/batch_processor.py` 共享采集/评分边界 | 请求含越界代码时拒绝，避免被静默混入批次 |
| 自动批量研判、机会挖掘 | `webui/core.py` worker 入口；`scripts/run_opportunity_discovery.py` 候选清洗 | 候选在个股评分和个股补数前过滤；指定池全部越界时任务失败，不回退成全市场扫描 |
| 自动研判推荐扫描 | `webui/core.py::start_stock_push_scan` 将全市场行情行过滤后再交给候选评分，`webui/services/stock_push_service.py` 再校验推荐准入 | 只有当前范围个股可进入自动研判推荐池 |
| 通用条件选股、行情云图 | 本次不变更；条件选股/量化雷达/行情云图仍按原全市场逻辑工作 | 不受当前研判股票范围限制 |
| 盘后定时采集 | `webui/services/eod_collection_control.py` 名单写入；`data_store/eod_control_state.py` 名单读取；`data_store/eod_market_data_adapter.py` 请求边界；`scripts/eod_collector_scheduler.py` 落库边界 | 名单、数据请求和标准行情表写入都设防；不在范围内的数据不进入当期研判快照/标准行情表 |
| 平台评级、海外敞口、财报、关联资讯等个股接口 | `webui/robyn_app.py` 个股 API 边界；`webui/core.py` 财报/个股上下文；相关共享服务 | 个股接口拒绝非当前范围代码；批量榜单由当前股票池基座控制 |

统一实现：

```python
from data_store.stock_universe import (
    current_stock_universe_rejection,
    is_current_stock_universe_member,
    require_current_stock_universe,
)

# 单股入口：不符合范围则在任何行情下载/研判前拒绝
code = require_current_stock_universe(requested_code)

# 有名称的候选列表：代码、ST 名称都检查后再加入评分池
eligible = [row for row in rows if is_current_stock_universe_member(
    row.get("code") or row.get("ts_code"),
    row.get("name") or row.get("stock_name"),
)]
```

## 数据和兼容边界

1. 这次只限制**个股研判/日线预测、自动研判推荐扫描、研判专用数据补齐、盘后定时采集和相应当前接口**的股票范围。
2. 不删除、不搬迁数据库、历史快照、研究归档或旧报告中的其他板块记录；旧数据保留，当前业务入口不再把它们当作当前版本的研判标的。
3. 沪深指数、市场宽度和行业/板块整体数据属于市场背景，不是个股候选；只要它们未被当作范围外个股评分对象，仍可供市场周期判断使用。
4. 市场行情供应商可能在网络响应里返回多个板块。接入层会在归一后的行进入候选、缓存或标准库前过滤；供应商接口本身不支持按主板查询时，无法保证网络响应包中从未出现其他板块，但这些记录不会进入本版本研判股票池。
5. 采集和研判结果仍需按现有缓存和来源契约处理；板块范围限制不代表数据质量、复权口径或来源授权已得到额外认证。
6. 按要求，本次不改变量化雷达、量化交易、条件选股、形态检索/形态回测、通用行情云图、通用 `/api/stock-kline`、底层 OHLCV 下载函数及 5 分钟研判等量化/日内模块的扫描范围、下载、数据表或历史结果。量化回测仍可按原逻辑读取其他板块历史行情；只有进入本项目当前研判专用入口、研判推荐池或盘后采集名单时，才应用沪深主板限制。

## 以后扩展规则

需要新增板块时，只改 `data_store/stock_universe.py` 的统一规则，并同时更新本说明中的允许前缀、排除项和对应的验收记录；不得只在某个页面或供应商适配器里单独放开。新入口必须在请求源数据前调用 `require_current_stock_universe()` 或 `is_current_stock_universe_member()`，批量接口必须返回或记录排除数量；下载、缓存、标准库写入和研判候选池至少各留一道边界校验。
