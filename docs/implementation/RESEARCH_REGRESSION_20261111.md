# 研判与预测代码全面回归记录（2026-11-11）

## 范围与边界

- 分支：`dev`，目录：`E:\lumo-trade`。
- 本轮只回归研判、三日预测合同、个股分析服务、知识网/多因素与来源权限边界。
- 不改定时任务、不请求真实供应商/模型、不启动采集服务、不部署、不触碰生产目录。
- 使用 `E:\lumo-trade\.venv-intraday\Scripts\python.exe`、本地夹具和 monkeypatch；pytest 临时目录均在 `D:\电子书\服务器\lab_tmp\regression_*`。

## 本轮修复

1. `webui/robyn_app.py`
   - `date`/`as_of` 在进入实时行情前完成日历格式与冲突校验。
   - 未显式使用 `contract=2&mode=historical` 时，合法历史选择器返回 `422/not_evaluable/historical_snapshot_unsupported`，不落入实时行情与研判缓存。
   - `date` 可作为 v2 历史锚点别名传给本地历史读取器。
2. `analysis/stock_analysis_suite.py`
   - 增加独立的“数据覆盖/时效”信号；`partial/stale/unavailable` 不因其它派生指标被提升为高覆盖。
3. `analysis/event_analyzer.py`
   - 公司名查询和新闻事件分析接入来源权限门控；权限未知时不发请求、不对注入新闻评分，返回 `blocked/NEWS_PROVENANCE_OR_RIGHTS_UNVERIFIED`。
4. `analysis/professional_stock_analyzer.py`
   - 财务数据权限未知时不访问东财、不回退行业估算值；专业研判返回 `不可分析`、`confidence=null`。
5. `analysis/optimized_opportunity_discovery.py`
   - 多源机会发现增加预检；权限未知时零请求返回 blocked。
   - 会话代理对直接 provider 调用失败关闭并抛出权限原因。

## 回归结果

### A：EOD/日线/三日预测合同与因子链

命令：对 `test_eod_snapshot.py`、`test_market_daily_fetch.py`、`test_daily_forecast_*`、`test_c6_*`、`test_daily_factor_contract.py`、`test_industry_breadth_pit.py` 运行单进程 pytest。

结果：**234 passed，2 skipped，94.92s**。

### B：知识网、多因素配对、个股研判服务

命令：对知识网 T3/T4/T7、`test_paired_*`、个股研判 service/coverage/historical-input/outcome/limit-up 运行单进程 pytest。

结果：**227 passed，60.22s**。

### C：资金排名、因子历史、来源权限边界

命令：

```text
pytest -q tests/test_capital_rankings_no_quant_api.py tests/test_factor_history.py tests/test_research_collectors_source_rights_boundary.py
```

结果：**13 passed，4.01s**；来源权限边界单独复跑：**6 passed，1.83s**。

### 修复后的定向验证

- 数据覆盖/个股研判服务：**14 passed，29.55s**。
- 历史选择器与剩余个股套件：**32 passed，3.95s**。
- 历史日期选择器输入校验：`invalid_date`、`conflicting_date_parameters` 均在 quote/service 调用前返回 400。
- 手工 Robyn TestClient 验证：
  - `?date=2026-10-22` → 422，quote 调用 0 次；
  - `?as_of=2026-10-22` → 422，quote 调用 0 次；
  - 无日期参数 → 200，保留实时 quote 路径。

合并去重后，本轮已执行的研判/预测回归分母为 **476 个测试用例：474 passed、2 skipped**。另有一个历史契约测试文件未计入通过分母，原因是测试夹具路径本身在 Windows 上使用 `Path.parents[3]` 越界，且仓库及 E 盘未找到 `api_stock_suite_with_date_query.json`；接口行为已用等价的本地 TestClient 手工验证通过。

## 未闭环与限制

- 真实供应商授权、真实行情/公告可用性、PIT 历史资料完整性、成熟预测标签与预测效果仍保持 `pending/unknown`，本轮没有把工程通过当成效果提升。
- 历史契约测试夹具需要补入受控本地 fixtures 或修正路径后再纳入自动化分母；不能用未来数据补造。
- 当前工作树仍有用户此前的 EOD/页面/compose 变更和隔离保留清单未提交；本轮不覆盖、不清理、不改定时任务。

## SHA-256（回归相关源码当前工作树）

```text
1FCD0AF04A5CB61CF4ABF163B3D3F94AFE4CD1191FE272D824FE2B50209CAC36  analysis/event_analyzer.py
9600D8938D4E89A10354A7263304EE180F7879B61AA3CC08AE214FF9774EE17F  analysis/optimized_opportunity_discovery.py
16C0AFF856398861778000A82463DD49F3504C5FDEB086058263DC77922E99AD  analysis/professional_stock_analyzer.py
EB581BAA43BF13CF276F051F70DBD9D5951F72559C203FA2722163E84E9F4F7B  analysis/stock_analysis_suite.py
549BE50BB1B7E495F2BC5EFD4EF69FCB7D009A8D82472BA289699A2705B2C0AE  webui/robyn_app.py
```

