# P4 页面与统一编排任务卡

2026-10-27。依据整合方案P4/§8。P1/P2/P3已本地工程验收。当前仅P4，P5—P9不提前开。唯一隔离working可写，生产只读、不部署、不真实供应商/模型请求。先P4a编排/API验收，再P4b页面接入验收，不并行未完成子项。

## 目标

让客户点击快速研判和三日图时消费P1来源截止/P2共用因子/P3服务原预测及留档，低分/看跌也显示有效事实和研究结果；正式推荐资格独立。数据获取失败清空本次旧结论并显示具体原因，不能以任务完成但分析0掩盖错误。旧前端不得继续自行计算另一套B1中线/情景带。

## 所有权与顺序

工人1唯一业务写者：P4a新增webui/services/review_orchestration_service.py，webui/core.py仅薄接线，webui/robyn_app.py仅新路由；P4b批准后webui/templates/stock_analysis_home.html，必要panel/__init__.py仅暴露已计算因子证据（先报具体diff）。不得改P1/P2/P3已验收源码、旧评分阈值/来源顺序/授权/日历门。
组长独占tests/test_review_orchestration_service.py、tests/test_daily_forecast_api_contract.py与P4lab/runner，P4b前端用例待批准才写。测试唯一单runner，mock获取/临时repo，无服务常驻。工人2只读数据截止/资格审查；工人3只读调用接线/快照兼容审查；工人4只读测试与页面状态审查。各自独占报告，主管独占卡和台账。
先只读核目标文件是否已存在，真实before/hash冻结（core/robyn/template和P1-P3保护）→baseline_ready→P4a实现冻结→review→串行配对→主管验收→P4b。已有候选保留审查不回滚、不假造缺席。

## P4a冻结合同

服务注入Kline fetcher、DailyForecastService、DailyForecastRepository、clock和可选可信calendar supplier；默认组装使用现有StockKlineService与配置results目录下daily-forecast-v1，不选生产默认路径。具体构造器/函数名在首次开写前由组长/工人1依据现有模式一次性登记。

新增POST /api/daily-forecast：body code、request_id、mode=current或historical、可选anchor_date/历史区间、model_id（仅P3支持B0/B1白名单）。非法请求400；线上取数失败返回明确data_status=unavailable、reason_codes及空结果，不退回旧分析；有效请求但收盘模型不适用返回结构化unavailable，不冒充网络401。GET /api/daily-forecast/:forecast_id读取原快照及追加标签/事件，只读操作不重算/不联网。路由注册在现Robyn应用，认证等沿用既有机制，不创建另一服务。精确返回success/data/error边界须在测试冻结前跟现有_json_response约定对齐。

当前请求每次调用现有fetcher force_refresh=true、purpose=current_review；模型/缓存命中不能绕当次线上检查。只有获取成功且P1当前资格满足才进行当前分析。研判时间截止/来源/数据状态展示与预测完成日线要求分开：日线provisional/复权/目标日历未知可令daily_forecast不可用，但成功取得的有效行情事实不能被推荐门隐藏。不可把缺provisional的P1输入偷偷改false或把unknown复权补成qfq。
历史请求明确mode=historical，取display_history/对应范围，不冒称当前实时；锚点显式anchor_date或历史区间前三根第三日，传P3前严格切片<=anchor，不把未来真实K线入模型/hash。P1对子集的input_hash/record_count/last_bar必须按P1纯builder重建且保留来源/复权/原观测引用、origin=reconstruction；不能复制全量hash改行数凑匹配。后续实际K线另字段actuals，不进入预测身份。首次实现可要求显式anchor_date，区间前三根映射放P4b明确处理。

共用因子compute_daily_factors用同一快照/合同，不再自己写公式。返回review.quant_evidence、daily_forecast、input_ref、data_status、reason_codes、generated_at和validation_status；保留旧legacy_assessment为旁路（如上层已有），评分/风险/正式资格不变，不根据分数删除研究结果。身份/来源无法确认按unknown，并具体定位供应商失败、结构不符或完成日线门，而非泛称未授权。

成功预测保存P3repo并返回首次原快照，重试同request_id/合同不覆盖生成时间；repo失败必须明确persistence_failed，不把未留档说已保存，不掩盖数据计算状态。数据/模型不可用也可留存其P3不可用快照（如果服务已生成合法身份），不伪造mature。GET仅查原预测/标签，不重算历史。可信日历缺失返回target_date null与offset，不查询日历表布尔值推造版本。

## P4b页面（P4a验收后再实施）

三个真实renderThreeDayScenario调用点统一走新API读取三期限结果；函数改渲染后端point_price/未校准情景带，删除内联drift推理与伪预测概率。原历史频率/回放若保留，明确历史描述和独立分母，不能以它代替本次预测成功率。展示request_id/forecast_id/生成时间/数据截止/来源/锚点/是否重建/原快照或新生成/目标确认状态。
低分/下跌预测不隐藏；正式推荐0不等于股票无数据。no-data/error/模型不适用/分析成功但不推荐四态明确。请求开始清除或标旧内容；迟到响应需请求token校验，不能把A股结果渲到B股；加载/重试/失败按钮状态恢复。目标日未知用未来第1/2/3交易日，不编日期；真实标签未成熟显示pending，不当0误差。输入/网络失败不继续展示旧涨跌预测。无生产部署。

## 验收

P4a O01当前线上检查每次发生（缓存重试也检查）；O02源全失败不调用因子/预测/不返回旧结论；O03P1失败原因原样且不猜401；O04同一输入因子/P3引用一致；O05历史切片未来不入输入hash/预测；O06当前和历史模式分离/unknown不被补猜；O07成功保存/重试原生成时间/写失败明确；O08GET只读不联网不重算并返回标签历史；O09API非法参数/模型/模式/ID400，未找到404，结构化失败不伪成功；O10真实core默认组装和Robyn路由调用已测（mock可注入，不以孤立helper通过替代接线）；O11原评分/推荐及旧K线API回归无变化。P4b U01低分/看跌可见；U02失败清旧结果；U03三入口实际请求并渲后端值；U04历史/当前截止/快照标识正确；U05迟到响应及加载恢复；U06无前端二次推理；U07未知日期/未成熟区分。浏览器现场若因依赖不可启动需说明，不能仅字符串搜索声称交互通过。

先冻结确切样本/节点/命令，独立mock与P4lab临时库/文件，guard禁网/生产写/子进程并实际计数，组长串行配对同命令。失败仅原范围最小修正，同文件单一写者。报告源码diff/hash/命令/时间/分母/结果与局限。无成熟真实预测N时不报告准确率进步。各检查点主管实读证据验收后自动开下一项，不再等用户催办。
