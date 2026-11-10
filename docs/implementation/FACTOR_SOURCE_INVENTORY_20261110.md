# 因子与来源盘点（dev 主目录）

本次先把方案阶段 A 落成主目录代码：

- 纯函数：`analysis/factor_inventory.py`
- 只读 CLI：`scripts/build_factor_inventory.py`
- 输出不是评分输入，不会修改 B1、5 分钟模型或 70/20/10 权重。

## 当前代码入口

| 盘点项 | 实际入口 | 当前状态 |
|---|---|---|
| 日线 P0 六因子 | `analysis.factors.daily.compute_daily_factors` | `unknown`：代码有定义，但来源权限、逐行可得时间和完整历史未由本地证据闭合 |
| 三日 B1 基线 | `analysis.daily_forecast_service` | `unknown`：保留现有公式，成熟标签、复权和日历点时证据另审 |
| 五分钟输入 | `analysis.intraday_calibrated_model` | `unknown`：保留现有链路，需同日资格、收据截止和成熟分钟标签 |
| 资金 v25 | `analysis.factor_history.load_moneyflow_factors` | `unknown`：本地 SQLite 路径存在代码，但供应商首次可见时间和历史权限未闭合 |
| 期指 v25 | `analysis.factor_history.load_futures_regime` | `unknown`：品种/发布时钟/覆盖和权限未闭合 |
| 70% 信息与情绪 | `analysis.decision_framework.build_decision_assessment` | `unknown`：依赖事件、情绪、板块、基本面证据的来源和首次可用时点 |
| 20% 技术 | `analysis.decision_framework.build_decision_assessment` | `unknown`：依赖 OHLCV、特征版本和复权口径 |
| 10% 市场周期 | `analysis.decision_framework.build_decision_assessment` | `unknown`：指数、交易日历和同月历史的点时证据 |
| H05 行业广度候选 | 仅登记，未接入正式链路 | `not_started`：必须先有点时行业成员、同锚点行情、日历和成熟标签 |

## 使用方式

```powershell
python scripts/build_factor_inventory.py --output reports/factor_inventory_20261110.json
```

开发版页面/接口也提供只读入口：`GET /api/diagnostics/factor-inventory`。
可选 `as_of=2026-11-10T00:00:00+08:00` 只用于固定报告元数据；浏览器不能注入来源、数据库路径或权限证据。

首屏合同的第一步也已进入 `dev`：`GET /api/stock-analysis-suite/{code}?contract=2&mode=auto|historical|realtime`。
旧请求不带 `contract=2` 时保持原语义；新合同不会把实时失败伪装为历史收盘。历史模式要求
`as_of=YYYY-MM-DD`（或精确 `start`/`end`），只读取已持久化的单一区间；缺区间返回
`historical_local_range_missing`，来源契约未验证则返回 `not_confirmed`，不进入正式预测输入。

如果另有经过审计的证据，可用 `--evidence` 传入按 `factor_id` 分组的 JSON；未提供或字段不完整时，CLI 保留 `unknown`，不填默认值、不假设供应商授权。

## 本轮边界

这一步只完成“代码实际读取什么”的可复核盘点，不宣称真实数据齐全，也不把 H05 行业广度或任何新候选加入研判/预测。下一步在同一 `dev` 主目录继续补 P1 的来源/日历证据适配，以及 P0.2 的任务租约与崩溃恢复验收；在门禁完成前不把盘点项提升为正式评分输入。
