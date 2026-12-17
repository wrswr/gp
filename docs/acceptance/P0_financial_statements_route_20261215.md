# 财报路由与离线回归验收（2026-12-15）

## 结论

财报 GET 路由已接到本地缓存读取服务。显式刷新改用鉴权 POST，限制在已完成交易日、15:05 后及来源用途授权通过时执行。旧 GET 的 force=1 返回 405，客户端已同步调整。没有调用真实数据源或外部 AI，没有写生产库、启动调度、重启或部署。

## 核对与改动

- 原 GET 路由调用不存在的 webui.core.stock_financial_statements。现由 core 薄适配到 webui/services/financial_statements_service.py。
- 默认请求只读 financial_statement，按来源检查 display_history 权限。页面收到三类表、来源、报告期及缓存状态。来源权限不足单列阻断原因，缓存不宣称 PIT。
- 显式刷新检查 current_review 权限及官方最近完成交易日，仅使用东方财富现有适配器。按表补齐，核对实际写入行数和读回内容。部分成功、零写入、读回失败和来源受限均不得报告三表完整刷新。旧缓存可保留供展示。
- 现有 analysis/financial_statements_provider.py 未提供 pit_evidence。仓库仅在适配器显式传入时写 PIT 证据，因此本次缓存不能作为历史可得性或正式样本证据。
- tests/test_issue_002617_runtime_cause_fixes.py 的旧新闻缓存及旧证据字段断言已迁至当前适配器和证据接口。发现 async_data_collector 对校验返回元组直接判真，已修复解包。未知风险基线继续为空。修复新闻诊断输出在非 UTF-8 控制台报错。
- 不恢复旧研判分、旧 decision_framework 或降低准入门槛。

## 验收证据

使用 .venv-intraday Python，临时 KRONOS_USER_DIR 与 KRONOS_SQLITE_PATH，禁用 Python 字节码和 pytest 缓存，测试进程阻断非回环 socket 连接。

- 9 个定向 pytest 文件共 72 passed，包含 test_financial_statements.py、test_financial_statements_route.py、test_issue_002617_runtime_cause_fixes.py、test_financial_pit_atomic.py、test_event_score_news_pit.py、test_fundamental_daily_basic.py、test_stock_related_news_repo.py、test_daily_valuation_repo.py、test_financial_report_key_indicator_fallback.py。
- 真实 Robyn 路由通过 TestClient，覆盖 600460、600576、空代码、300750 越界、缓存命中/缺失、GET 刷新拒绝、POST 授权阻断和模拟源刷新。
- 隔离库测试覆盖三表完整、仅一表、旧缓存、零写入、写入异常、读回受限/失败、来源异常、盘中阻断及回退。测试数据仅为夹具。
- node tests/financial_statements_ui_regression.cjs 和 node --check webui/static/lumo_desktop_app.js 通过。前端测试执行实际财报渲染函数，验证普通请求、显式 POST、局部刷新提示及表格数据消费。
- git diff --check 通过。Windows Git 提示后续可能转换行尾。

## 尚未验收

未对真实供应商发起请求，未核验真实生产缓存内容与当前来源授权结果，未通过部署后的浏览器验收。真实来源权利未批准时刷新或展示会被阻断。完整财报 PIT 需要来源提供可核验的披露时间、首次接收时间与合同证据。未运行全项目测试或部署。
