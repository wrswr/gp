# W0 数据源访问配置修复

## 原因和选择

原调用链：股票分析入口 → `source_is_allowed` → `check_source_rights` → 项目内书面登记簿。登记簿的主体为空，首先返回 `SOURCE_RIGHTS_LICENSEE_UNSET`；来源和用途均 pending，继续填一个主体也无法放行。这个模块不访问网站，不能作出“官网拒绝授权”的判断。API 原先把此类本地阻断统一包装成 `online_data_unavailable`，缺少真实原因码；设置页没有管理入口。

采用可保存的访问配置，保留两种模式；没有在源码中写死“全部已授权”。

- `documented`：保留现有书面登记逐项校验。缺少访问配置的新环境默认使用此模式。
- `owner_confirmed`：记录项目负责人已在线下确认的来源，允许这些来源**已登记**的 `display_history/current_review` 用途及对应取数、缓存、结果展示。当前用户已明确告知所有数据源官方授权已取得，因此当前隔离运行配置已保存此模式。该记录的类型是负责人确认，不构造公司名称、合同、条款哈希或供应商验证结论。

来源列表来自现有登记簿与已知平台 ID。当前运行确认的网络来源：东方财富、腾讯、新浪、BaoStock、TuShare Pro、金十、同花顺。数据包导入仍按原登记校验。来源优先级仅决定尝试顺序，与访问确认分别保存；TuShare 凭证/套餐仍由客户端和供应商验证。

## 生效规则

1. 先校验请求用途、频率、注册表结构。
2. 负责人模式只作用于明确选中的已登记来源和用途，必须匹配运行环境；显式拒绝和畸形状态仍会阻断。
3. `model_training/raw_redistribution/external_sharing` 等操作不由此确认开放；`historical_research/prospective_validation` 继续使用原书面登记流程。已有书面批准条目继续完整检查条款、有效期和证据，不用负责人模式覆盖过期记录。
4. 缺失或坏配置不会放行，切回 `documented` 后下一次检查立即恢复原 gate。
5. 项目准入通过后，仍执行交易日历、实时行情日期/数值、历史覆盖和模型状态校验。取数失败仍停止分析，不返回旧结论。

负责人确认文件位于用户配置目录 `source_access_settings.json`，使用原子替换，保留确认人角色/账号、UTC 确认时间、唯一记录 ID、来源、用途、运行环境和可选的实际授权主体记录。账号作用域使用独立配置路径，不继承共享用户的确认。原 `config/source_rights_registry.json` 保持原样（SHA-256：`2CDA0A08A876DD095EC6183FD0F9F44045AC863CCC4256BC48EF3CFAFC8F99C0`）。

## 前端/API

- 页面：`/desktop/settings#sourceAccessPanel`，卡片“数据源访问配置”，位于“日线行情来源优先级”上方。
- `GET /api/settings/source-access`：返回当前模式、确认来源/时间和当前环境等，不返回密钥。
- `POST /api/settings/source-access`：负责人模式须明确提交 `confirmed=true` 和已登记的来源；无效输入返回400，保存失败返回503。可切回书面模式；保存成功立即生效。
- 原 `/api/settings` 和实施状态接口也反映当前配置，配置确认不等于供应商连接成功。
- 报价阻断现在通过可读错误保留 `state/error_code/source_access`：本地准入失败为 `source_access_blocked/SOURCE_ACCESS_BLOCKED`，逐来源附 gate 原因码；交易日历问题为 `market_calendar_unavailable/TRADE_CALENDAR_UNCONFIRMED`。继续返回 `analysis=null`。实际供应商401尚需真正请求的响应证据，不以本地配置推断。

## 修改范围

- `data_store/source_access_settings.py`：读写确认配置；`source_rights_gate.py`：集成模式和范围边界。
- `webui/services/configuration_service.py`、`webui/robyn_app.py`：配置 API、诊断字段。
- `webui/core.py`：保留具体 gate 结果和日历错误。
- `webui/templates/desktop.html`、`webui/static/lumo_source_access_settings.js`：设置入口。
- `webui/services/implementation_status.py`：去掉 W0 一律 blocked 的陈旧状态。
- 新增针对性测试，调整原实时行情 fixture 以注入新的诊断裁决接口；不改变业务通过门槛。

## 验证及边界

- 最终定向回归57项通过（5.39秒），单 Python runner PID 33328，退出码0。隔离 guard 记录 `network_attempts=0, sqlite_escape_attempts=0, child_process_attempts=0`。范围覆盖配置保存/读取/撤销、坏配置、来源/用途/操作/环境和账号边界、原权限拒绝边界、API状态和当前报价合同。冻结测试选择和环境在 `lab_tmp/source_access_validation_20261026/run_checks.py`；命令：`lab_tmp/ui-venv/Scripts/python.exe lab_tmp/source_access_validation_20261026/run_checks.py`。日志：`lab_tmp/source_access_validation_20261026/final-guarded-pytest.log`。
- Python语法检查和新增前端脚本 `node --check` 通过。真实运行页面及脚本GET均200，配置POST/GET回读一致；最终重启后确认ID保持一致，保存配置持续生效。快照：`lab_tmp/source_access_validation_20261026/live_snapshot.json`。页面HTML/接口和脚本语法已核验；浏览器自动化工具不可用，没有把这些检查冒称浏览器点击验收。
- 同一10股样本（600000、000001、600519、300750、000858、601318、600036、000333、601899、002594），修改前10/10被W0阻断，保存确认后10/10通过W0并在交易日历检查停止。当前隔离 SQLite 的 `trade_calendar` 为0行；后测全部返回 `market_calendar_unavailable/TRADE_CALENDAR_UNCONFIRMED`，`analysis=null`。逐股结果：`lab_tmp/source_access_validation_20261026/live_after.json`。
- 本地准入问题已闭环；股票行情和分析成功数仍为0/10，成熟预测N=0。隔离自动回归和10股分析路由复测未向供应商发出取数请求，未测10股网站401/可用率。模型仍在lite模式，未加载；交易日历/数据补齐属于下一项实际运行缺口，不在本补丁里伪造数据绕过。
- 另行说明运行中服务日志的观察：开启确认模式后，服务还记录了金十32次、新浪50次及4个官方政策域名各2次HTTP 200，按域名/状态的脱敏汇总在 `runtime_http_status_summary.json`。这些是当前服务接收页面请求时的日志观察，不能计入隔离runner、10股行情可用率或研判成功率，也不能据此证明数据内容准确、长期稳定或所有平台可达。启动调度器关闭不等于页面API禁止访问网络。
- 当前后端仅绑定 `127.0.0.1:7071`，运行文件位于隔离副本 `lab_tmp/ui_runtime_20261026`；后台采集关闭，生产目录未修改。启动器：`lab_tmp/start_isolated_webui_20261026.py`。
