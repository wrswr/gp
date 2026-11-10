# 知识网运行数据边界（dev 主目录）

## 变更

主站 `/api/research/knowledge` 的应用装配现在把研究存储根固定为
`<USER_ROOT>/research/knowledge_graph/`；`research/knowledge_graph/`
仅保留源码、契约和适配器，不再作为运行时 SQLite/不可变账本/索引写入目录。
`USER_ROOT` 由 `KRONOS_USER_DIR`/平台应用数据目录解析；Compose 中是容器
`/data/user`，对应宿主机 `E:\lumo-trade\runtime` 挂载，而不是
`/data/user/runtime`。

调用链：`webui.robyn_app` → `knowledge_graph_application_service.dispatch()` →
`create_research_http_app()` → `KnowledgeGraphStore(runtime/research/knowledge_graph)`。

`GET /api/research/knowledge/status` 保留兼容字段 `status=research_isolated`（含义是
research-only 授权边界），并新增 `integration_scope=main_directory`、
`source_code_scope=main_repository` 和 `data_persistence_scope=runtime_research_volume`；
这只是部署/边界状态，不表示候选因子、方向效果或正式推荐已通过验收。

## 边界与迁移

- 运行目录仍受 `allowed_root=USER_ROOT/research` 限制，拒绝越界路径和符号链接组件。
- 研究 API 继续使用 `LUMO_RESEARCH_TOKEN` 鉴权，正式评分、推荐、交易和量化链路不变。
- Docker/服务器部署需持久化整个 `runtime/`，代码更新不覆盖其中的研究数据。
- 既有旧目录若存在数据，需先逐文件核对 hash 后再人工迁移；本次不自动复制、删除或覆盖历史数据。
- 本轮仅做 AST 与纯配置边界核验，未启动服务、未写真实数据库、未调用外部供应商/模型。
