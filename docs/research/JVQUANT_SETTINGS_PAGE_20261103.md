# jvQuant设置页增量

后续更新：已新增个股日线兜底适配器和用量台账，以下“仅配置”段落保留为此前阶段记录，当前状态见 `JVQUANT_FALLBACK_IMPLEMENTATION_20261103.md`。浏览器现在仅在sessionStorage保存本软件会话（不是供应商Token），用来在同标签页的个股请求中传递授权；退出配置账户会清除。日线适配的真实响应、字段单位及供应商HTTPS仍待实测；5分钟完整K线未接通。

后台配置 `/desktop/settings` 在TuShare下方新增jvQuant面板。APP Token密码输入、账户备注、个股使用意向、每日股票数/查询数上限、留空保留和清空Token均已实现。

使用现有 `/api/c6/auth/login` 的本软件账户登录，再访问新GET/POST `/api/settings/jvquant`。服务端根据验证后的会话解析账户目录，保存至用户根/accounts/账户ID/config/jvquant_config.json，不继承其他账户或项目配置。未登录拒绝读写。Token不回传、不嵌入HTML、不进浏览器持久存储；配置以原子替换写入本地JSON（没有声称加密存储）。截图中的真实Token未写入源码、fixture或测试配置，需要在所属本软件账户登录后粘贴保存。

保存仅配置，不请求供应商、不检查余额、不订阅行情，也不生成预测。批量与Level2固定false且不允许提交覆盖。个股开关和限额为待接线配置；API带configuration_only、limits_enforced=false和pending_ohlcv_validation，页面明确提示，不能误认为运行时预算已生效。后续取数适配必须消费并强制执行这些配置。

代码：独立jvquant_settings_service.py、jvquant_settings_panel.html、lumo_jvquant_settings.js；robyn_app.py仅新增本功能路由，desktop.html仅新增面板include与独立脚本，不修改另一窗口正在测试的打包JS或C6评估链。

验证：13个Python测试通过（配置12项+实际Robyn GET/POST双账户隔离与模板渲染1项）；独立Node UI模拟4场景通过（登录读取、保存清空输入、失败提示、退出）。初轮路由测试中的模板渲染因fixture缺pages上下文失败，补齐后定向重跑13项全部通过。未运行真实浏览器视觉验收或真实供应商测试。需要运行中的开发后端重载后显示新路由/模板；没有重启其他窗口的服务或重打包已安装客户端。
