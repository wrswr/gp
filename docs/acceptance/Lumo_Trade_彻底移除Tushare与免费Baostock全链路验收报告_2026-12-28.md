# Lumo Trade 物理彻底移除 Tushare 与 100% 免费 Baostock 全链路验收报告（2026-12-28）

- **验收日期**：`2026-12-28`（上海时区）
- **最终运行镜像**：`lumo-trade:local`（镜像 ID：`f4598c5c1a01` — 不含 `tushare` pip 包的纯净镜像）
- **改造目标**：物理删除全部 Tushare 代码文件与依赖包，全面切换至免费 Baostock（沪深指数成交额 + 个股 `PE_TTM / PB_MRQ`）+ 新浪/巨潮/东财全链路。

---

## 一、物理清理与替代清单

| # | 操作 | 涉及文件 |
|---|---|---|
| 1 | **物理删除 6 个 Tushare 文件** | `data_store/tushare_client.py`、`data_store/tushare_corporate_action_adapter.py`、`data_store/tushare_daily_basic_adapter.py`、`scripts/setup_tushare.py`、`tests/test_tushare_client.py`、`config/tushare_config.json` |
| 2 | **移除 Python 依赖包** | `requirements.txt`、`requirements.docker.txt` 均移除 `tushare` 依赖，重建纯净 Docker 镜像 |
| 3 | **解耦全部运行期调用** | `analysis/financial_statements_provider.py`、`analysis/fundamental_data_collector.py`、`analysis/institutional/{cyq,dragon_tiger_list,holders,lhb,survey}_provider.py`、`data_store/{pledge_stat_repo,market_daily_fetch,data_acquisition_adapter}.py`、`webui/services/{capital_rankings,configuration,futures,quant_radar,star_orbit}_service.py`、`compose.yaml`（`EOD_COLLECTION_SOURCES=sina,baostock`） |
| 4 | **免费 Baostock 接管大盘 1.5 万亿正式核验轨** | [market_turnover_gate.py](file:///e:/lumo-trade/analysis/market_turnover_gate.py) 新增 `_fetch_baostock_index_turnover()`（`sh.000001 + sz.399001`，原生单位 `CNY`，`unit_verified=True`，10 分钟缓存） |
| 5 | **免费 Baostock 接管个股 `PE_TTM / PB_MRQ`** | 新增 [baostock_daily_basic_adapter.py](file:///e:/lumo-trade/data_store/baostock_daily_basic_adapter.py)（带 `received_at` 入库 `daily_basic`） |

---

## 二、三轮不同视角深度自测与独立回测（镜像 `f4598c5c1a01`）

### 第 1 轮：物理移除验证 + 全套单测
- **容器内物理缺失实测**：`import tushare`、`import data_store.tushare_client`、`import data_store.tushare_daily_basic_adapter`、`import data_store.tushare_corporate_action_adapter` 全部抛出 **`ModuleNotFoundError`** — **PASS**
- **全套单测**（含 [test_free_pipeline_no_tushare.py](file:///e:/lumo-trade/tests/test_free_pipeline_no_tushare.py)）：**16/16 PASS**（0.21s）。
- **Baostock 实盘同步**：36/36 只自选 `PE_TTM / PB_MRQ` 同步成功（`updated=36, failed=0`）；大盘量能核验 `baostock_sh_sz_index_daily` = `1.135 万亿`（`data_status="complete"`，`formal_shadow="fail"`） — **PASS**

### 第 2 轮：巡检全绿、并发、安全与内存验证
- `POST /api/system/research-health/run`：**`counts = {ok: 6, pending: 2, warn: 0, error: 0}`**（`turnover_gate` 绿灯 `ok`） — **PASS**
- `GET /api/watchlist/samples`：`HTTP 200`；10 路并发 `forecast-track`：全部 `HTTP 200` — **PASS**
- Caddy 伪造 `Host` / 跨源 `Origin` / 跨站 `Sec-Fetch-Site`：全部 `HTTP 403` — **PASS**
- 容器内存：`lumo-trade` 稳定在 **`427.7 MiB / 1.861 GiB (22.45%)`** — **PASS**

### 第 3 轮：全页面浏览器点击回归（会话 `02085076-0795-4996-93aa-a6f3dbacb297`）
- Console 报错 **0**、HTTP `>= 400` **0**（50 个请求）、`NaN`/`undefined` **0**、页面 `tushare` 文案残留 **0**、缺陷 **0**；
- 巡检 `warn=0, error=0`，第 5 项 `大盘 1.5 万亿量能闸门` 绿灯显示 `2026-12-28 1.14 万亿`；
- `研判个股`（`000538` 484 根 `baostock` 前复权日线 截止 `2026-12-28`）、`预测历史`、`数据检查`、`触发记录`、`我的自选股`（36 只）全部实点通过。
