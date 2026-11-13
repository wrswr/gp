# 平安证券金融终端本地批次采集与日线源接入

## 目的与边界

先用本机已有的平安证券金融终端做收盘后研究数据留档，再决定是否购买额外行情平台。影子采集脚本只读 Windows UI Automation 暴露的终端前台公开页面文字；定时任务的 OHLCV 接入使用终端自身的官方导出文件。不访问隐藏接口、不解密网络流量、不做抓包、不自动登录，也不执行交易、下单或自动页面点击。

终端官方导出的表格可按批次放入后台采集器的收件目录。工作日定时任务会在收盘后检查当日批次，通过 W0 权限门禁后做字段映射、单位校验和日期校验，将合格日线转换成项目统一 OHLCV 格式，再作为低优先级本地来源加入该任务的来源链。它只覆盖导出批次中实际出现且在任务股票名单内的股票；其他股票仍按现有来源顺序获取。任务快照逐行保留实际来源，不会把 Ping An 行伪装成其他供应商数据。

这个集成负责“发现导出文件、适配并加入定时任务来源链”，不负责自动操作终端导出页面。金融终端仍需由用户登录并通过官方导出功能保存批次；容器中的 Linux worker 无法启动或点击 Windows 桌面程序。不能把 UIA 当前不可读的网格、网络抓包或未公开接口当作可靠替代。

## 宿主机与容器边界

当前 Lumo Trade 容器是 Linux 容器，平安终端是 Windows 桌面程序。Linux 容器不能直接启动 Windows 桌面窗口。因此使用 Windows 启动器统一完成三步：启动已存在的 lumo-trade 容器、启动或复用终端、启动宿主机 UIA 采集器。

直接点击 Docker 的启动按钮或执行 docker start lumo-trade，只会启动容器，不会启动 Windows 软件。请从项目页面显示的命令或项目根目录运行启动器。

## 使用步骤

1. 在 Windows 登录自己的桌面会话。不要把券商登录密码写入脚本或配置。
2. 在 PowerShell 项目目录 E:\lumo-trade 运行：

       powershell -ExecutionPolicy Bypass -File .\scripts\start_lumo_with_pingan_shadow_capture.ps1

   若终端不在默认安装位置，可传入实际程序路径：

       powershell -ExecutionPolicy Bypass -File .\scripts\start_lumo_with_pingan_shadow_capture.ps1 -TerminalPath "实际路径\hexin.exe"

3. 启动器复用已存在的 lumo-trade 容器；容器不存在时会停止并提示先按项目现有方式创建，不会自动重建 Compose 服务。
4. 在金融终端中由用户本人登录，打开公开的沪深主板行情页面，并用终端“导出当前数据”保存一批数据。导出的 `.xls` 文件是制表文本，适配器不接收二进制 `.xlsx` 工作簿。
5. 将一批中同一页面/同一采集时点的导出文件放入以下目录；一批多页时，所有文件放在同一个批次子目录：

       E:\lumo-trade\runtime\research\pingan_terminal_inbox\YYYYMMDD\batch-001\*.xls

   也可以直接放在 `YYYYMMDD` 目录中，此时该目录中的所有导出文件会作为一个批次处理。Compose 中宿主机 runtime 已挂载到 `/data/user`，后台容器会读取同一收件目录。
6. 工作日定时任务默认在 16:30 运行。每个交易日只导入一个逻辑批次；同一批次的多张页面导出放在同一个子目录。它只看当日目录，要求导出文件修改时间属于该交易日且晚于 15:05；收件目录没有文件、同日放了多个批次、字段不全或单位无法校验时，Ping An 这一路返回空/失败状态，任务继续尝试其他已配置来源。
7. 成功导入的批次会存成不可覆盖的本地标准化批次：

       runtime/research/pingan_terminal_batches/eod/YYYYMMDD/<batch-id>/

   规范字段为 `ts_code/trade_date/timestamps/open/high/low/close/volume/amount`，成交量统一为股、成交额统一为人民币元，复权口径标记为 `raw`。只接受沪深主板且名称非 ST 的股票；重复冲突或不合理 OHLC、无法验证的量额单位会被拒绝。

8. 现有 EOD roster 仍决定定时任务要覆盖的股票；终端这一批只为批次内匹配的股票提供数据，不扩展成全市场下载。默认作为 EOD 任务的低优先级本地来源；`EOD_COLLECTION_SOURCES` 显式配置时以该列表为准。`EOD_PINGAN_TERMINAL_ENABLED=0` 可关闭此来源。

调试影子采集器时可传入 `-TestNow` 允许盘中采集，并必须输出到单独测试目录；此模式只验证 UIA 可读性，不能混入收盘后前瞻样本。用于定时任务的官方导出批次不能使用此盘中测试标志。

## 输出与容器可见路径

宿主机默认输出：

    E:\lumo-trade\runtime\research\pingan_terminal_snapshots\YYYY-MM-DD.jsonl

现有 Compose 将项目 runtime 目录挂到容器 /data/user，因此同一文件在容器内对应：

    /data/user/research/pingan_terminal_snapshots/YYYY-MM-DD.jsonl

原始 UI 影子快照仍写入 `runtime/research/pingan_terminal_snapshots/`，保持研究隔离。用于 EOD 批次的数据另写入 `runtime/research/pingan_terminal_batches/eod/`，并由定时任务的统一快照记录实际来源、字段覆盖和请求结果。

## 安全与数据限制

- 采集器只有在金融终端进程本身是前台窗口时才读取它，并按页面文本过滤账户、密码、持仓、委托和成交记录等敏感内容。
- EOD 批次导入和日线读取均受 W0 来源授权闸门控制。当前权利登记若仍为 `pending_written_evidence`，定时任务会记录 `blocked_source_rights`，不会读取收件文件或使用 Ping An 行；取得适用的书面授权后再更新登记。
- 当前终端网格的 UIA 表格不可读；批次接入依赖终端自身的官方导出功能。不要为了提高覆盖率去开启 TLS 中间人抓包或调用未公开接口。
- 仅用于本机研究验证。终端显示的数据可能受账户权限、页面更新频率、授权条款和导出限制约束；不要把原始快照分发给他人或用于商业服务，除非先确认许可允许。
- 内容去重和白名单只能降低误采风险，不能代替人工复核。文件内可能包含大量无关字段；不要直接当成因子。
- 容器启动与 Windows 桌面程序启动由同一个 Windows 启动器串联，不能反向让 Linux 容器直接拉起桌面程序。

## 影子验证周期建议

可先按 12 个月作为预算与观察计划；若资源有限，至少连续观察 6 个月，并尽量覆盖不同市场状态。日历长度本身不能证明策略盈利，也不能用同一批数据反复调参后再称为独立验证。

每次研判/预测应在结果发生前保存不可覆盖的时间戳、标的、预测期限、方向/区间、逻辑版本和当时可用的数据；到期后再按交易日分块评估，记录覆盖率、缺失率、方向基线、收益/回撤、交易成本和置信区间。若策略或参数有变化，切分新版本，不回写旧信号。是否购买平台应由字段覆盖、稳定性、授权、人工维护成本和前瞻样本质量共同决定，不以某一段命中率或 UI 快照数量决定。
