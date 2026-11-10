# P6 任务卡修订 4：按预期请求清单固定分母

日期：2026-10-27（Asia/Shanghai）  
状态：补充修订；与基卡、Rev 2、Rev 3 一并适用，三份既有文件保持冻结。  
基卡 SHA-256：`D992EDFCB89A4D8F33449F206DF14C2C84D8F29B56E8EDFEE5748309387223EC`。  
Rev 2 SHA-256：`A7143CB3ABD39913DCF63E0CDD48CB1B7E0DFD3703DA59722D922F63C8B137BC`。  
Rev 3 SHA-256：`CE0770D5FD11E62AE76C363CF4221C737B81565B54D9A9ED97A27753755FBFA3`。

此项为 Worker 4 在 Rev 3 复核中发现的分母缩小问题；不得改动前述冻结文件或 P5。所有 P6 责任人在继续前 ACK 本修订。

## 强制合同

每个输入批次新增必填 `requested_dates`：一组唯一、合法、升序的 ISO 交易日，表示本批实际请求覆盖的所有预测/排序起点。必须同时验证行日期均属于此清单，且行不能重复。对于 `daily_return` 和 `cross_section_rank`，预期请求槽位均按 `len(universe_members) × len(requested_dates)` 计算，不得用实际行数替代。90 个日收益样本为 10 股票 × 3 起点 × 3 期限；每 horizon 30。30 个排序样本为 10 股票 × 3 起点。

横截面输入若任一请求日期缺成员、成员出现重复、`status` 非 `available` 或关键行情缺失，整个受影响日期不得输出排名。每个受影响日期的 `requested` 仍按完整冻结池大小计，且该日期全池槽位分类为 `rejected`（或明确的 `missing`，二者互斥）。即使输入完全漏掉某个请求日期，也要依据 `requested_dates` 将其股票池全体成员记为缺失/拒绝。有效日期可独立保留；不能因为同批其他日期拒绝就删除有效日期的数据。

`denominator_summary` 的各互斥状态计数之和必须精确等于 `requested`；`sample_dispositions` 必须包含每一个“证券×requested_date”预期槽位，缺行也要生成带证券代码、日期和原因的 disposition。单 horizon 批次 `requested=len(universe_members)*len(requested_dates)`；批次汇总不得丢弃失败或阻塞槽。非法/缺失 `requested_dates` 或冻结池清单时，不伪造一个精确分母，返回 `denominator_status=unknown_manifest_invalid` 并记录拒绝原因；协调者仍按预先冻结的合成 fixture manifest 报告总请求数及失败数。

工程验收新增：移除一只成员行、把一只成员设为 `missing`、设为 `suspended`、删掉完整请求日期四例；每例检查受影响日期无 rank 输出、缺槽 disposition 补齐、分母保持完整且状态计数求和等于请求数。三个日收益期限缺行的分母也按预期证券×日期数固定。

Worker 3/4 需基于最新 adapter、runner、基卡和 Rev 2—4 更新 review；所有 P0/P1 清零并再次冻结全部哈希后，才允许唯一一次隔离验收。当前训练/推理仍未实现或不可运行，此修订不改变 P6 仅能验收隔离适配/预检脚手架且 `effect_status=not_confirmed` 的边界。
