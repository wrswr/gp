# 当前研判被旧缓存复权口径阻断与空结果误提示修复
日期：2026-10-26

## 原因
任务690f4d1fb67d：采集1成功，评分1异常；日志明确blocked_basis_unknown。本地旧canonical日线没有复权血缘，新观测写入/合并保护抛错。UI把评分全失败显示为任务完成、暂无正式推荐，混淆数据异常与筛选结论。

## 修改
current_review先确认本次线上批次复权contract为known，再按merge_canonical=False保存完整不可变批次并以本批次计算；不合并/覆盖旧canonical，不迁移或补猜旧复权口径。display_history原复权合并保护不变。本次新批次自身口径不明仍拒绝，写入失败仍停止分析。
评分器保存每代码错误，batch详情与API透传processing_errors。页面评分/采集全失败显示“本次研判未完成”和具体原因及日志，禁止显示无推荐成功卡片；未通过筛选的有效评分行照常展示。概率仍需成熟历史样本，不以规则分伪造。

## 验证
守护离线回归85通过、1个修复前基线用例跳过，11.90秒，external网络/子进程/SQLite越界0。新增用例证明旧缓存99.5原样保留，新批次10.5独立分析且有批次ID。Node quick_review_processing_error.cjs通过；实际HTTP页面内联JS语法、修改Python语法通过。
实际600460完整批量任务02820e4309cf：finished，rows1，scoring_errors0，评分1成功但原筛选未通过；研判分44.9，门槛70，支持1/5，市场指数4/4。原始响应lab_tmp/latest_observation_validation_20261026/live_batch_fixed.json。此次update_recommendations=false，不更新推荐榜。5日概率成熟样本N=0，保持null，不宣称预测改善。
隔离7071服务已重启；生产未修改。旧失败任务不可变，须启动新研判才有新结果。
