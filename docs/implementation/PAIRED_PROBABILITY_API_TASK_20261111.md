# W5 配对概率研究 API 合同（2026-11-11）

## 目标与边界

将 W5 `paired_probability_evaluator` 以认证的研究专用 API 暴露，供本地研究运行清单调用；路由只读计算并返回不可变 evaluation envelope，不写 SQLite、不触碰正式 `evaluate` 路由、评分、推荐、五分钟或交易链路。

## 合同

- 路由：`POST /api/research/knowledge/evaluate/paired-probability`，沿用研究 API 的 Bearer/Basic 授权。
- 必填 `paired_experiment_id`、`trial_version_id`、`target_version`、`rows`、`sampling_seed`、`created_at`；可选 method/manifest/trial/roster hashes 必须为 64 位十六进制。
- malformed 请求返回 400；输入行可为空，结果保持 evaluator 的 `not_evaluable` 与完整分母，不把空结果改成成功。
- 响应固定 `formal_chain_touched=false`、`persisted=false`；evaluation metadata 保留配对实验、方法版本、rowset/manifest/trial/roster hash、denominator 和 `production_status=research_only`。
- 不自动把 `p_eval` 变成正式 probability/direction，也不调用真实供应商/模型。

## 验收

- `tests/test_paired_probability_api.py`：1 passed / 0 failed。
- 覆盖未授权 401、malformed 400、授权空 rows 返回 `not_evaluable`、metadata hash 透传和无 SQLite 持久化。

## 文件所有权

- API：`research/knowledge_graph/api.py`
- evaluator metadata：`analysis/research/paired_probability_evaluator.py`
- 测试：`tests/test_paired_probability_api.py`、`tests/test_paired_probability_evaluator.py`
- 不修改正式 `POST /api/research/knowledge/evaluate` 的行为。

## 文件 SHA-256

- `research/knowledge_graph/api.py`: `DDAA6C0716DD1909A29465A25703AA4E05FE1F7619F650018115024C34D79528`
- `analysis/research/paired_probability_evaluator.py`: `598F93B952C9C3D60B4C3554DCC5D1ABB4C35D4ED260CD2C54D314B595FEB02D`
- `tests/test_paired_probability_api.py`: `6542F143054F3B544F27444ADEBCDDB5EAE5A260F8137968EC3EFE86FFADD5C7`
- `tests/test_paired_probability_evaluator.py`: `B453327907301346B6C125EED22C72F4527E1628BDC27F7A7AF440621DB2814F`
