# 统一主目录部署与分支规范

项目唯一主目录为 E:/lumo-trade；dev 用于测试验证，master 用于验收后的开发版本。服务器拉取整个仓库即可，不需要 customer_api/working 或外部隔离源码目录。

## 部署文件

在服务器一个 lumo 目录中保留完整仓库、私有 .env 和 runtime/。Dockerfile、compose.yaml、requirements.docker.txt、research/、analysis/、data_store/、webui/ 都属于构建上下文，不能只拷贝 research 子目录。runtime 包含用户数据库、行情档案、模型、研究快照和结果，Git 不上传这些数据，搬迁机器时需单独同步到同一主目录内。

复制 .env.example 为 .env，设置至少32字符随机 LUMO_RESEARCH_TOKEN。执行 docker compose up --build -d。知识网与主站共同运行于主项目Robyn进程，共用7070端口；访问主站侧栏“知识网研判”，由 /api/research/knowledge 进入。整个API在进程内调用实际知识网服务，不需要另开隔离服务、额外端口或反向代理路径。数据库落在 runtime/research/knowledge_graph/。浏览器用户名为 research，密码为上述token；API也支持Bearer token。这是项目内部访问凭证，与数据供应商账号、授权状态无关。

服务器仍按主站现有HTTPS部署方式接入。配置中的127.0.0.1绑定是服务端监听地址，浏览器链接使用主站相对路径。

## 离线模型

固定模型及download_receipt.json放到 runtime/models/fastembed/BAAI-bge-small-zh-v1.5-46fbe35/。来源、版本和每个模型文件的哈希继续由代码核验。需要语义检索时在.env设置 LUMO_RESEARCH_ENABLE_LOCAL_SEMANTIC_INDEX=1；Docker已包含fastembed、cryptography和固定版本pypdf依赖。服务不会自动下载模型。没有准备模型时语义通道明确不可用。

## 删除旧副本

仅删除已比对合并的重复源码。旧副本中的独有行情、原文、研究数据库、模型与测试证据必须先迁入主目录runtime或可验证归档；源码合并不等于这些数据已迁移。禁止直接删除整棵旧目录造成唯一档案丢失。

## 验收边界

工程回归通过与真实预测效果不同。没有成熟真实标签及统计审查时，效果维持not_confirmed。启动容器不会自动抓取数据、训练模型或把候选变为已验证推荐。
