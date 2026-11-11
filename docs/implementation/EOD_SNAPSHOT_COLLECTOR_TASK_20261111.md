# EOD 收盘后数据采集与快照任务（dev）

## 本轮目标

把《Lumo_Trade收盘后数据获取及六窗口讨论结论_2026-11-11.md》里可在本地落地的 P0/P1 边界放进 `dev` 主目录：

- 按点时股票池和交易日做完整性核验，不再用“每天至少 N 行”推断全市场完整；
- 将供应商请求、参数摘要、响应哈希、原始响应路径写入追加式 request ledger；
- 将每次 EOD 原始数据写入 `runtime/research/eod_snapshots/<trade_date>/<snapshot_id>/raw/`，manifest 不可覆盖；
- 将权限、必需字段、停牌/退市/未上市和缺失活动股票分开计数，缺证据时输出 `blocked_permission`/`blocked_data`/`partial`；
- 采集任务与页面请求解耦，正式研判仍只读本地输入，不在页面线程补网；
- 通过 Compose 的 `eod-collector` profile 与主容器并列运行，但默认关闭，避免未授权时误发真实请求。

## 已实现文件

- `data_store/eod_snapshot.py`：股票池完整性、请求台账、manifest、哈希和不可变写入合同。
- `data_store/eod_collector.py`：注入 fetcher 的后台收盘批次编排；不接正式评分链路。
- `scripts/eod_collector_scheduler.py`：显式启用的工作日定时任务；缺 token/股票池/授权时 fail-closed。
- `compose.yaml`：新增 `eod-collector` profile，独立挂载 `./runtime:/data/user`。
- `tests/test_eod_snapshot.py`：7 个合成用例，覆盖完整股票池、缺失活动股、未知状态、重复/意外行、请求台账幂等/冲突、manifest 不可变和采集落盘。

## 启动方式

默认不会启动采集。准备好 `runtime/research/eod_roster/expected.json`、Tushare token、来源合同和权限证据后，在项目根目录执行：

```powershell
docker compose --profile eod-collector up -d
```

建议先单次合成/授权验收，再开启长期任务：

```powershell
docker compose --profile eod-collector run --rm eod-collector python scripts/eod_collector_scheduler.py --once --trade-date 20261110
```

`EOD_COLLECTOR_ENABLED`、`EOD_TUSHARE_ENABLED`、`EOD_PERMISSION_STATUS` 默认关闭/unknown；未设置时任务只记录 disabled，不会访问供应商。`EOD_PERSIST_NORMALIZED=1` 仅在 manifest 已为 `ready` 时才回写现有 `market_daily`，不创建第二套行情数据库。

Compose 中 `LUMO_PAGE_AUTO_FETCH` 默认值为 `0`：页面个股研判在容器内不主动补网，
只使用本地缓存/EOD 快照；要临时保留旧的页面补偿行为可在本地 `.env` 显式设为 `1`，
但正式部署建议保持 `0` 并启用独立 `eod-collector` profile。

## 本地验证

```text
.venv-intraday/Scripts/python.exe -m pytest -q tests/test_eod_snapshot.py
7 passed in 2.06s
py_compile: passed
compose.yaml: parsed by PyYAML
```

本轮未联网、未调用真实 Tushare、未启动服务。真实供应商授权、点时股票池、交易日历覆盖、历史 PIT 新闻可得性、完整真实数据和预测效果仍为 `pending/unknown`，不作为本地测试通过的替代。

## SHA-256（2026-11-11）

- `data_store/eod_snapshot.py`: `DAB222D87325E567A94F1490F728F6BACE97E0167BCAA6E7C6E872ED9E13EA60`
- `data_store/eod_collector.py`: `5E9E2A27CE7BF77DC94282DD7547D9DF94F0AB18985F270B9F2F21454802646B`
- `scripts/eod_collector_scheduler.py`: `5395F0519A9AE741FABC4AA66CF8A27A3F5961530901005DBF3BE64A4ED2CEB7`
- `tests/test_eod_snapshot.py`: `3CD404006A17F5806F51BDD9A9321D50E61CD49B2E04E733E7814239CAE26A9B`
- `webui/services/stock_suite_service.py`: `D0C01355C31713597D72EBC92BBA4F1EC718F2FB48B972C7D9CF02F3FB500E98`
- `tests/test_stock_suite_service.py`: `8FEBF0813AFF4DD46FEF1D66C230CBECE5C832D9F79590BB57AA732F083AC96D`
- `.env.example`: `6716F6E134AE9E2E792E922864ECC211D52781676D22B41F442DFD8A9F3D7CBF`
- `compose.yaml`: `D352A185AB431516B9F3F4433859FAF366F73C5064D6994A9C4F70B451C294A4`

