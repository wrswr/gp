# T7 时间窗口链路工程验收

隔离研究页面覆盖状态映射已补全 complete/partial，unknown 保持未知。合成有效日线从隔离账本经过窗口计算、预测快照与研究页面，测试来源及日期；空输入保持 unknown 并展示原因。HTML 中特殊字符转义单独验证。

冻结回归：lab_tmp/kg_t7_window_pipeline_frozen_20261109/REPORT.md，427 passed、0 failed、0 skipped；29个源码及26个测试文件前后清单一致。view.py SHA-256 f55fc4c8e37089c8a2306f620e7426fd6882159cf7d5cb30e99a3bdbce0ae9e0；test_knowledge_graph_t7_window_pipeline.py SHA-256 507348ca470b30d8ff51a423d8b9e4062a1ddc0f5ffd175795e1111249e0496e。

此项仅为合成工程验收，不代表真实历史数据 PIT、来源权利、完整覆盖、统计审查、真实预测效果或正式产品接入通过。数据准备当前未见本轮新缺口矩阵交付；R18 的逐行采集时间无法仅由包级 hash 补证。成熟标签及统计方法独立审查保持 pending，预测效果 not_confirmed。