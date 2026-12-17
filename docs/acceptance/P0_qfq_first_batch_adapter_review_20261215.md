# 12 月 15 日首批 QFQ 适配器核查

## 范围与证据

只读查看 `runtime/config/eod_collector_status.json` 的 `last_result_detail.auxiliary_datasets.review_qfq_fallback`、本地 SQLite 的对应批次和运行中采集容器的文件。SQLite 使用 `mode=ro` 和 `query_only`。状态文件可被后续运行更新，以下数字属于本次读到的该份回执。16:37 首批 RAW manifest 与后续 QFQ 回执不属于同一冻结时点。

- QFQ 回执覆盖 51 股，10 股写入 4,850 行，19 股历史价格差异，3 股原价锚不匹配，19 股来源不可用。19 个历史差异的最大单股差值范围约 0.01164 至 0.50347 元。600171 的最大差约 0.16956 元。
- 19 股来源不可用中，17 股腾讯回执为 `tencent_request_error` 且异常类型为 `TypeError`，另外 2 股为 `qfq_range_raw_turnover_invalid_payload`。回执只保留异常类型，没有堆栈或具体参数。
- 容器 `lumo-trade-eod-collector` 的镜像 ID 为 `sha256:b50acd2b87d0420e560ddc183a28b726a9b4dc90ab16e8add0d0a6170b16096f`。容器内腾讯适配器 SHA256 为 `fa564387f1ddf6070440110a6d34c4dba2c81b70f8df025dd2e8dbfdc93a673b`，其 `_empty(reason)` 不接受附加关键字。工作区已改为 `_empty(reason, **details)`。
- 旧版在原始成交量回退失败、缺失交易日或身份请求失败等诊断分支会调用 `_empty(..., raw_turnover_attempts=...)`、`missing_session_count=...` 或 `identity_error_type=...`。这些调用对旧签名会抛 `TypeError`，被外层归为 `tencent_request_error`。没有首批堆栈，不能认定 17 次均由其中某一分支触发。工作区签名已修，运行容器尚未包含该修改。

## 身份与冲突

首批原始行情 51 行不等于身份通过 51 股。首轮身份记录虽标为 `verified_non_st`，但缺接收时间、来源合同和响应摘要。新代码要求明确代码、交易所、目标日、状态、合同、摘要和带时区的截止前接收时间，并检查别名冲突。身份记录本身不证明正常交易。候选行情还需单独提供目标日交易状态，缺失时不默认正常。

本地库回读 10 个 `written` 批次均为腾讯 QFQ、`raw_only`，每股 485 行。其 `provider_payload_json.identity_reference` 均缺合同、接收时间和摘要。代码分别为 000812、002163、002466、600105、600576、600703、600744、600963、601012、601375。600576 批次 `b5d54a2a-6288-4fba-aa7d-db83abdf35d3` 的历史价格比较为 matched，独立原价引用存在。它是可追溯观测，当前缺陷使其身份不能直接作为已核验消费证据。没有改写旧批次。

旧路径在选定来源后遇到历史差异或原价不匹配直接返回。工作区改为记录拒绝原因，继续检查其他允许来源，每个候选仍须独立满足交易状态、窗口、原价和复权合同要求。不同来源保持独立批次。原有 BaoStock 冲突保留为独立观测的规则未改，不能据此认定冲突已消除。

## 修复和验收

- `data_store/review_qfq_fallback.py` 增加身份证据检查、别名冲突检查、目标日交易状态检查、候选失败后重试其他来源和异常隔离。
- `data_store/tencent_qfq_source.py` 的工作区已有诊断参数签名修复，保留该修改。
- `tests/test_review_qfq_fallback.py` 覆盖身份缺项、错股、交易所冲突、迟到、未核身份禁止取数，以及历史冲突或交易状态缺失时独立来源接替。
- `tests/test_tencent_qfq_source.py` 覆盖空结果诊断参数保留。测试使用合成数据，禁用 socket 连接。

## 待验证

本次未运行采集、未写生产库、未修改调度或部署。晚到 QFQ 自动接线仍搁置。需要经过授权的版本发布后，才能验证新运行批次的实际来源覆盖。首批 17 次异常的具体触发分支需要带调用栈的隔离复现或后续诊断记录。旧批次不得补填身份时点或被视为已通过正式准入。
