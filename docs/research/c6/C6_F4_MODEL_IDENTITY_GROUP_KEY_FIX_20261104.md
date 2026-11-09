# F4 模型分组身份键修复 — 2026-11-04

## 改动

只读归档评估器先前用 `model_id@version` 字符串作为内部组键。若两字段本身含 `@`，不同模型身份可能映射到同一字符串，造成请求分母、已归档预测和指标被错误合并。

内部键现改为规范 JSON 二元组 `[model_id, model_version]`。评估报告同时输出独立 `model_id`、`model_version` 和 `model_label`；日预测页面优先显示 label，并兼容没有新字段的旧响应。预测归档内容和预测生成路径没有改动。

## 针对性验收

新增回归用例构造 `("A@B", "C")` 与 `("A", "B@C")` 两个模型身份，二者旧字符串形式相同。验证要求两个身份分别保留独立请求分母和归档预测数，结果为 2 个模型组、各 1 条。

本机结果：

- `& 'E:\lumo-trade\.venv-intraday\Scripts\python.exe' -m pytest -q -p no:cacheprovider 'E:\lumo-trade\tests\test_c6_f5_archive_evaluator.py'`：**15 passed，5 subtests passed**。
- `node --test 'E:\lumo-trade\tests\test_c6_daily_forecast_ui.cjs'`：**1 suite passed**，`C6_DAILY_FORECAST_UI_OK scenarios=10`。
- `$env:PYTHONPATH = 'E:\lumo-trade;E:\lumo-trade\.venv-webui\Lib\site-packages;' + $env:PYTHONPATH; & 'E:\lumo-trade\.venv-intraday\Scripts\python.exe' -m pytest -q -p no:cacheprovider 'E:\lumo-trade\tests\test_robyn_app.py' -k c6_daily_forecast_evaluation_is_authenticated_and_account_scoped`：**1 passed，35 deselected**。该命令用有 pytest 的 intraday Python，并通过 `PYTHONPATH` 加入 WebUI 虚拟环境中的 Robyn 依赖。
- `& 'E:\lumo-trade\.venv-intraday\Scripts\python.exe' -m py_compile 'E:\lumo-trade\research\c6_f5_archive_evaluator.py'`：通过。

首次路由复测的三次环境尝试均保留：intraday 虚拟环境单独运行缺少 Robyn；WebUI 虚拟环境单独运行缺少 pytest；系统 Python 加上 WebUI `site-packages` 后仍缺少 pytest。改为 intraday Python 执行 pytest，并把 WebUI `site-packages` 加入 `PYTHONPATH` 后路由测试通过；这些失败没有改动源码。

## 当前源码 SHA-256

| 文件 | SHA-256 |
|---|---|
| `research/c6_f5_archive_evaluator.py` | `5A5945CB27081697168F579D6CEE5EDC2557383738DC21B59E9D8B1BCFAAC59D` |
| `tests/test_c6_f5_archive_evaluator.py` | `CA1EFB0A70A1C9F8F476CE5A0C30DA6711220C81C52D94FD45FC9E008065311E` |
| `webui/static/lumo_c6_daily_forecast.js` | `973B7270BBB35A6105B7A52C89DCE0995AE6E9EE20B9C0C6E710B235DD4410B8` |

## 限制

这项修复只保证不同模型身份不会在评估分组时混合。它没有验证市场数据来源、点时股票池、同期预测真实性或标签成熟证据。报告仍保持 `effect_status=not_confirmed`、`acceptance_status=not_accepted`；真实预测效果结论仍未成立。
