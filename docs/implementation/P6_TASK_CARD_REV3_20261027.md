# P6 任务卡修订 3：完整截面缺失处理

日期：2026-10-27（Asia/Shanghai）  
状态：补充修订；与基卡及 Rev 2 一并适用。基卡和 Rev 2 保持冻结、不改写。  
基卡 SHA-256：`D992EDFCB89A4D8F33449F206DF14C2C84D8F29B56E8EDFEE5748309387223EC`。  
Rev 2 SHA-256：`A7143CB3ABD39913DCF63E0CDD48CB1B7E0DFD3703DA59722D922F63C8B137BC`。

此项为 Worker 4 在 Rev 2 实现复核中发现的 P1 截面完整性问题。所有 P6 责任人必须 ACK 本补充后继续；不得改动 P5、基卡或 Rev 2。

## 强制规则

对于 `cross_section_rank`，每个 `trading_date` 必须且只允许出现冻结股票池的全部成员，且每个成员该日 `status` 必须是 `available`。任一成员缺行、重复、标记 `missing` 或 `suspended`、关键行情缺失或单位/复权不一致时，整日排名必须拒绝，错误码固定为 `INCOMPLETE_UNIVERSE_FOR_RANKING` 或更具体的稳定错误码；绝不为当日其余成员生成部分排名。

该日请求数仍按股票池成员数计入 `denominator_summary`，并将这一整日槽位计为 rejected/missing（状态互斥）；不得只用可用成员数作为排名分母。`daily_return` 可将 missing/suspended 样本留在各期限请求分母并分类记录，但不得将其作为有效模型样本。

合成验收必须分别覆盖缺少一只成员、status=`missing`、status=`suspended` 的 rank 日期，并验证无任何部分 `rank_score` / `rank_position` 输出且分母不缩小。Worker 3/4 需对最新 adapter 和 Rev 3 复核，指出该 P1 是否关闭。所有 Review/P6 实现/测试哈希重新冻结之前不得执行唯一验收轮。
