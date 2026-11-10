# P6 任务卡修订 5：运行记录不可覆盖

日期：2026-10-27（Asia/Shanghai）  
状态：补充修订；与基卡及 Rev 2—4 一并适用，既有卡片保持冻结。  
基卡 SHA-256：`D992EDFCB89A4D8F33449F206DF14C2C84D8F29B56E8EDFEE5748309387223EC`。  
Rev 4 SHA-256：`0E58FB2F9BD2E8C1D616A3B9B21A96EF821CDC6906FC2EB8ABA6C81F819747C1`。

此项来自 Worker 4 对 Rev 4 runner 的只读审计。P6 run record 是追加式审计快照；不得改写或替换已存在记录。

## 强制规则

- `run_id` 必须唯一。run 目录或 `run_record.json` 已存在时，runner 返回稳定错误 `RUN_ID_ALREADY_EXISTS`，不得调用覆盖式 replace/overwrite，不得删除或改写旧记录。
- 写失败处置需区分重复 ID 与文件系统故障：重复 ID 不写失败记录到同一 run ID 目录；一般写故障继续按 Rev 2 仅尝试在固定 P6 lab 内写失败状态，lab 不可写时明确 `unable_to_persist`。
- `run_record.json` 创建必须是原子且仅新建语义；并发或重试不能覆盖既有文件。不得在其他路径“挽救”写入。
- 合成验收新增：同一 `run_id` 成功/阻塞记录写入后重复调用；验证第二次返回 `RUN_ID_ALREADY_EXISTS`，第一次文件字节及哈希完全不变，第二次不得生成预测/覆盖记录。

所有实现与 Worker 3/4 review 哈希需再次冻结后方可执行唯一验收。训练/推理及效果状态边界不变：本轮最多为隔离适配/预检脚手架验收，效果仍为 `not_confirmed`。
