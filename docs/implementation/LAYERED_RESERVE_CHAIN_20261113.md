# 逐层兜底取数与业务读取

用户明确授权：免费公开源没有取到则继续token源。实现顺序：东财/Sina/平安本地导出 → BaoStock → TuShare daily原始日线 → jvQuant。来源没有token、预算耗尽、供应商拒绝、网络超时、空区间、停牌分别记录。保留本地用途确认与供应商登记的区别，没有伪造书面许可。供应商许可状态仍pending，当前用途按用户本轮明确确认登记。

TuShare当前全球扫描开关仍关闭，只有明确的reserve路径读取已保存token，每天默认20次请求预算，失败也计入。daily接口用原始价，成交量手转股、成交额千元转元；不再通过pro_bar额外取复权因子。BaoStock登录查询在独立子进程内，20秒可终止。jvQuant复用账号本地配额和端点校验，未配置token时明确返回未配置。

EOD适配器保留每层尝试记录；满足字段需求后停止。字段补齐仅使用同日、同已知复权基准、OHLCV可核对一致的候选行，保留field_sources。原始未复权数据优先于不可核对的前复权主源；冲突不平均，不强行覆盖。market_daily与研究缓存均已支持合规reserve来源。

## 真实验证

2026-11-13运行 `scripts/verify_layered_eod.py`，目标日2026-11-12，名单600036、000725、002129。隔离control/roster/快照文件，生产缓存真实幂等入库，常驻开关仍关闭。

任务耗时44.51秒；600036和000725：Sina返回，BaoStock返回正常交易状态1，TuShare token daily实际成功返回1行，jvQuant因已有足够数据而not_needed。两行合格数据写market_daily，旧canonical基准冲突单独记录，不混接；随后统一业务服务get_daily只读均hit、各1行。

002129：Sina最新历史止2026-10-30；BaoStock返回11月12日tradestatus=0（停牌），不把9.38的平价占位行当正常交易日K线、不填造成交量0；交易状态单独写security_daily_status。TuShare实际查询目标日为空；jvQuant未配置token/关闭。统一业务读取现在抛出SecuritySuspendedError，而不是笼统missing。停牌证据来源为BaoStock，并非交易所停牌公告。

原始完整证据：`runtime/research/layered_eod_20261113/104016/verification.json`，包含源尝试、字段来源、写库回执与业务读结果。测试名单状态unknown，故批次总状态blocked_data未伪装ready；这与合格两行已写库并不矛盾。

## 验证边界

72项定向回归通过，覆盖token未配置不耗额度、raw daily单位、层级继续与足够数据停止、同基准字段补齐、停牌状态独立存储。扩展既有权限/UI测试有5项失败：2项fixture环境isolated-lab与登记development不一致，另3项旧测试要求无日历读取/旧个股路径，目前未统一；没有宣称全测试通过。jvQuant没有实际账号token，因此只完成离线链路与配置缺失路径验证，不能声称真实供应商已连通。
