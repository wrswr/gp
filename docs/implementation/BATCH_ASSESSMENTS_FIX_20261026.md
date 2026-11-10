# 批量研判 assessments 未定义修复
日期：2026-10-26
客户复现：600460快速研判显示 name assessments is not defined。
根因：webui/core.py _run_batch_analysis_job评分汇总分支直接向assessments赋值/读取，但本函数没有初始化，首次存在有效评分结果即NameError。
修复：在非PIT结果汇总入口建立每任务独立空字典，不修改评分、资格或阈值，不跨任务共享状态。
回归：tests/test_batch_assessments_regression.py四条路径（通过/未通过/空结果/跳过评分）执行真实任务编排、mock采集及外部服务，断言任务finished、保存结果、正确调用评分。相关守护回归84通过、1个修复前基线用例跳过，9.35秒；外部网络/子进程/SQLite越界均0。日志lab_tmp/latest_observation_validation_20261026/batch_regression.log。
运行：重启隔离7071服务，desktop/quick_review返回200。尚未以真实完整批量重新证明所有股票研判成功；本次结论限NameError及相关编排回归。预测效果评估N=0。生产未触及。
