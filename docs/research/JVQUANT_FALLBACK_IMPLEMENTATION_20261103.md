# jvQuant按需兜底接线记录（2026-11-03）

## 当前交付状态

个股日线最后兜底的开发代码已接入，完成离线mock/路由测试。没有配置真实Token、连接真实账户、订阅、充值、下载数据包或运行真实供应商查询。没有重启服务或重打包已安装客户端。真实响应字段、成交量/额单位、数据质量及供应商服务器HTTPS能力尚未通过实测，因此不能宣称“官方端到端接通”。

**五分钟尚不支持jvQuant兜底。** 官方证券K线接口只列日/周/月；分时回放的时间/最新价/均价/成交量不是OHLCV。代码对分钟兜底返回 `unsupported_complete_minute_ohlcv`，不发付费请求，也不生成假K线。仍使用既有完整5m数据来源，不改预测门槛。充值不会自动解决这个字段缺口，须先确认供应商原生分钟OHLCV接口或另行验收逐笔采集/补数。

## 调用链和作用域

1. 设置页按软件账户保存供应商Token，勾选个股缺数兜底并保存。本软件Bearer会话存在当前浏览器标签页sessionStorage（供应商Token不会写入），只对同源的三个个股GET接口追加 `jvquant_fallback=1` 和Authorization：stock-kline、stock-analysis-suite、intraday-review。POST、批量任务和其他域不追加。会话过期401时清理可选兜底登录并重试原始现有来源请求。
2. 三个后端个股路由都校验Bearer身份，绑定账号独立的JvQuantFallbackService上下文。无标记或无授权不进入收费上下文。批量后台入口从未绑定该上下文，不往共享fetch_daily列表插入供应商。
3. 图表先调用原StockKlineService。结果不可用、陈旧或少于所需最小行数时才尝试日线jvQuant。个股研判的_load_ohlcv也是现有取数补偿后才考虑jvQuant，整段替换原始不复权序列，不拼接其他复权序列。日线返回日期不等于可证实的首次可得时间。
4. 开启兜底的研判请求使用一次性StockSuiteService，避免私有取数结果进入共享研判缓存。供应商记录保存在独立provider缓存，不写覆盖原ohlcv表。研判返回来源能力未核验提示。现有在线实时报价校验保持原规则：jvQuant日线不会冒充实时报价，实时报价失败仍可能拒绝研判。这一轮没有接WebSocket报价。

## 供应商请求与预算

- 按官方market=ab、type=sql动态发现服务器，再用mode=kline、cate=stock、type=day、fq=不复权查询。每次新查询重新发现服务器；不使用交易接口。
- 供应商Token仅在服务端组装认证参数。使用urllib无URL日志输出、禁用代理继承/重定向、限制响应4MiB和请求超时；异常返回固定错误码，不带URL或上游消息。
- 仅HTTPS发送凭据。动态地址须可解析到公网且没有userinfo、query或非预期路径。官方HTTP示例会升级HTTPS；若供应商不支持TLS会失败，不自动回退明文。尚未验证真实分配地址的TLS能力。
- 每账户SQLite独立维护用量，BEGIN IMMEDIATE原子预留同一上海日期的不同证券数与请求数。一次兜底保守预留2请求（发现＋SQL），失败不退额度。该计数是本地保守上限，不冒充供应商账单；实际免费额度/扣费以后核对。
- 成功缓存300秒，失败或正在请求的键冷却60秒，按证券/日期/复权/长度/Token哈希区分。关闭供应商或清空Token后不再调用。没有自动重试、LV2升级、无限订阅和历史包下载。

## 响应与限制

解析器只接受明确date/open/high/low/close/volume/amount字段的字典行或带fields/list的矩阵，支持有限中文字段别名；检查数值、OHLC关系、重复日期、未来日期和长度。未知结构拒绝，不猜位置。由于公开K线页没有给出完整响应样例，该解析是严格兼容候选，必须在用户账户小额实测后按真实合同适配。返回标记supplier_response_unverified，不绕过C6输入准入，不证明来源许可、单位或预测效果。

当日未收盘日线可能是临时条；日期早于当前上海日期的结果保守标陈旧，未把工作日推算冒充权威交易日历。当前代码不解决跨来源真实性、完整PIT股票池或财务等资料缺失。

## 验证

定向Python测试覆盖：发现/SQL参数、成功复用、失败冷却、异常脱敏、并发预算、分钟零请求、无上下文零请求、新鲜已有来源零请求、非法字段、日期和OHLC、动态地址、账户隔离、原生Robyn路由、一次性研判实例、套件缺数回退但不写共享ohlcv。Node模拟验证配置保存与自动附加授权的白名单，不给批量POST/AI请求/第三方域加授权。既有K线测试单独通过18项。

代码文件：webui/services/jvquant_fallback_service.py、webui/services/jvquant_settings_service.py、webui/core.py、analysis/stock_analysis_suite.py、webui/robyn_app.py、webui/static/lumo_jvquant_settings.js、两个页面模板。新测试test_jvquant_fallback.py及配置/路由/UI测试。此记录不包含真实股票效果或供应商扣费验收。
