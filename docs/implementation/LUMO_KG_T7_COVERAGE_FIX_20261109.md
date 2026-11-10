# T7 覆盖状态显示修复与回归

隔离研究页面原映射缺少 complete、partial，两个可信覆盖状态均显示覆盖范围未知。现分别显示覆盖完整、覆盖不完整；unknown 仍显示数据未知。未变更覆盖计算或正式链路。

- view.py SHA-256: F55FC4C8E37089C8A2306F620E7426FD6882159CF7D5CB30E99A3BDBCE0AE9E0
- tests/test_knowledge_graph_t7_coverage_labels.py SHA-256: 061A27498881A5CC1D13A0B53A56D8CC35D135A55DD45BB57EFB6DB172ED5B2C
- 定向运行：ui-venv Python -m pytest -q -p no:cacheprovider，覆盖新增测试和 test_knowledge_graph_t7_research_ui.py；6 passed、1 warning，1.24 秒。
- 全量运行：同一 Python、单进程 pytest -q -p no:cacheprovider，tests/test_knowledge_graph_*.py 全部 24 文件；424 passed、1 warning，26.57 秒。
- 输出为工具会话中观察到的结果，本次未保存完整独立日志及运行前后全量哈希清单；不可将其视为新的完整冻结验收证据。此前 423 项冻结报告不覆盖本补丁。
- 真实样本、来源时点与统计方法审查仍 pending；预测效果 not_confirmed。