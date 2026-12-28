# Windows Docker 部署（本机使用）

本部署运行 Lumo Trade 的 Robyn Web 后端，浏览器访问 `http://localhost:7070`。Tauri 桌面壳不在容器中运行。

## 前置条件

- Windows 上已安装并启动 Docker Desktop，容器模式为 Linux containers。
- Docker Desktop 至少分配 8 GB 内存；首次构建会安装 lite 运行依赖，镜像和下载量仍可能较大。
- 可访问 Python 包源及项目所配置的数据服务。

镜像基于 Debian 13（Python 3.13，满足项目 Python 3.11+ 要求）。如果某个第三方依赖尚未提供 Python 3.13 兼容包，构建会在 pip 安装阶段明确报错；此时应切换到 Python 3.11 基础镜像再构建。

默认使用仓库的 lite 依赖集：行情、选股、资讯、分析和 Web 界面可用；容器内 Kronos/PyTorch 预测模型推理被关闭，避免安装庞大的 CUDA 运行库。模型依赖可在需要时另行扩展。

主目录知识网能力也随同 Robyn 服务在线部署：`/api/research/knowledge` 由主站进程挂载，源码来自
`research/knowledge_graph/`，运行时 SQLite/索引/快照写入 `runtime\research\knowledge_graph`，不写源码目录。
默认 `LUMO_RESEARCH_RUNTIME_MODE=online_advisory`，页面可以在使用中读取当前运行时数据；缺失、来源未核实或标签未成熟的结果继续标记
`unknown/not_confirmed`，不会被静默当成校准概率或正式评分依据。知识网 API 必须配置至少 32 字符的
`LUMO_RESEARCH_TOKEN`；Compose 会在缺失时拒绝启动。`LUMO_RESEARCH_ENABLE_LOCAL_SEMANTIC_INDEX=0`
时仍可使用结构化研究能力，只有明确设置为 `1` 才启用已经安装的本地语义索引，不会联网下载模型。

## 启动

在 PowerShell 执行：

```powershell
Set-Location E:\lumo-trade
$env:LUMO_RESEARCH_TOKEN = Read-Host '输入至少32字符的研究API token'
docker compose up -d --build
docker compose ps
docker compose logs -f lumo-trade
```

浏览器打开 `http://localhost:7070`。端口仅绑定本机回环地址，不会直接暴露给局域网。

## 同时启动 Natapp 免费隧道

项目已提供 Natapp Docker 服务。先在 Natapp 控制台创建免费隧道，将隧道的本机地址设为 `lumo-trade`、本机端口设为 `7070`（协议选择 HTTP）。两个容器在同一个 Compose 网络中，Natapp 可直接通过服务名访问 Web 容器，无需配置 Windows 的 `hosts` 文件或 `host.docker.internal`。然后从隧道列表复制 authtoken，在项目目录创建本地 `.env` 文件（已被 `.gitignore` 忽略），内容为：

```dotenv
NATAPP_AUTHTOKEN=替换成你的隧道authtoken
```

按 Natapp 官方方式拉取镜像，并通过项目 Compose 同时启动 Web 服务和隧道：

```powershell
Set-Location E:\lumo-trade
docker pull natapp/natapp
docker compose --profile natapp up -d --build lumo-trade natapp
```

Natapp 官方文档中的 `docker run` 是独立启动容器的方式；项目已将相同的官方镜像和 `authtoken` 环境变量放进 `compose.yaml`，所以用 Compose 命令可以和 Web 服务一起管理。密钥只保存在本地 `.env` 并注入 Natapp 容器环境；Docker 容器运行期间仍能通过容器环境读取它。公网隧道会将本机服务暴露到 Natapp 分配的公网地址，请只分享给需要访问的人。

检查状态和 Natapp 日志：

```powershell
docker compose ps
docker compose logs -f natapp
```

仅停止 Natapp：

```powershell
docker compose stop natapp
```

常规 `docker compose up -d --build` 不启用 Natapp；需要公网隧道时使用带 `--profile natapp` 的命令。不要把 authtoken 粘贴到聊天、提交到 Git，或写进 `compose.yaml`。

### 反向代理与远程写入鉴权

如果 Natapp 客户端、反向代理或其它隧道在本机回环地址前接收手机请求，请在启动 Compose 前设置：

```powershell
$env:LUMO_TRUST_PROXY_MODE = '1'
$env:LUMO_CORS_ALLOW_ORIGINS = 'https://你的公开访问域名'
$env:LUMO_REMOTE_WRITE_TOKEN = Read-Host '输入独立的远程写入 token'
```

项目本机版采用单用户本地数据目录，默认无需应用登录。公网或其它非本机访问的 API 读写必须携带 Bearer token。优先配置 `LUMO_REMOTE_WRITE_TOKEN`，兼容旧部署变量 `LUMO_API_TOKEN`。设置 `LUMO_AUTH_REQUIRED=1` 后，本机回环请求也必须携带 token。`LUMO_TRUST_PROXY_MODE=1` 会把经本机回环代理的请求按远程来源处理。组合研究使用本机共享数据根，不支持通过请求切换到旧账户目录。研究知识图谱接口仍保留其独立 `LUMO_RESEARCH_TOKEN` 校验。精确公开 Origin 必须列入 `LUMO_CORS_ALLOW_ORIGINS`，尤其是代理改写 Host 时。

服务端不读取 `X-Forwarded-For` 或 `X-Forwarded-Proto` 来识别来源或 HTTPS。远程 API 写请求必须通过 Bearer token 校验，并执行浏览器 Origin 校验。不要把远程写 token 放进页面脚本、查询参数或截图。

免费 HTTP 隧道无法加密远程请求，token 与私有数据可能被窃听。手机远程操作应使用 HTTPS 隧道/反向代理或 VPN，并保留 API token 与 Origin 校验；不要通过关闭 HTTPS 校验来绕过传输安全要求。

## 数据和配置

所有可变数据挂载到 `E:\lumo-trade\runtime`，包括 SQLite 数据库、研究知识网快照/索引、报告、模型缓存、TuShare Token 和 LLM 配置。不要把 Token 放进 Dockerfile、Compose 文件或 Git。

研究接口状态可用带同一 token 的 Basic Auth（用户名 `research`）或 Bearer Auth 访问，例如：

```powershell
$basic = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("research:$env:LUMO_RESEARCH_TOKEN"))
Invoke-RestMethod -Uri http://localhost:7070/api/research/knowledge/status -Headers @{ Authorization = "Basic $basic" }
```

首次启动后，可在界面配置数据源；TuShare 等服务是否可用取决于账号权限和接口额度。即使 Web 服务启动成功，也不表示已获得实时行情权限。

## 常用命令

```powershell
docker compose ps
docker compose logs -f lumo-trade
docker compose restart lumo-trade
docker compose down
```

`docker compose down` 不会删除 `runtime` 数据。不要使用 `docker compose down -v`；本项目使用宿主机目录挂载，备份前请先停止容器或从应用中执行数据库备份。

## 故障排查

- 容器 `unhealthy`：查看 `docker compose logs --tail 200 lumo-trade`。
- 首次构建时间较长或占用磁盘较多：镜像包含 lite Python 运行依赖；当前 Docker 镜像不安装 PyTorch/Kronos，模型 profile 需另行扩展；模型权重在启用模型后才下载到 `runtime\models`。
- TuShare / LLM 不可用：检查应用配置中的 Token、权限和网络；这些凭据保存在 `runtime\config`。
- 浏览器无法打开：确认 `docker compose ps` 状态为 `healthy`，并检查本机 7070 端口是否被占用。
