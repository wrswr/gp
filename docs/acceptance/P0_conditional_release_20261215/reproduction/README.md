# 回放复现

使用当前已发布的本地镜像。先核对镜像 ID 为 `sha256:a838303e18df2365a4530bf5bd46d0415bbdbe42e7f3f8776757a218bccaaa47`。此流程只读原库，写入本目录的 replay_output，容器禁网。需要 Docker、Python 3 和 Node.js。历史结果文件及数据库必须仍在原位置。

在本目录运行 PowerShell。

```powershell
$root = 'E:/lumo-trade'
$here = (Get-Location).Path.Replace('\','/')
$expected = 'sha256:a838303e18df2365a4530bf5bd46d0415bbdbe42e7f3f8776757a218bccaaa47'
$actual = (docker image inspect lumo-trade:local --format '{{.Id}}').Trim()
if ($actual -ne $expected) { throw '镜像版本不一致' }
New-Item -ItemType Directory -Force './replay_output' | Out-Null
docker run --rm --network none --read-only --tmpfs /tmp -e PYTHONPATH=/app -e KRONOS_CONFIG_DIR=/policy `
  --mount "type=bind,source=$root/runtime/config/source_access_settings.json,target=/policy/source_access_settings.json,readonly" `
  --mount "type=bind,source=$root/runtime/data/lumo_data.sqlite,target=/evidence.sqlite,readonly" `
  --mount "type=bind,source=$root/runtime/results/batch_details_20261214_223951.json,target=/batch.json,readonly" `
  --mount "type=bind,source=$here/replay.py,target=/replay.py,readonly" `
  --mount "type=bind,source=$here/replay_output,target=/out" `
  --entrypoint python $expected -B /replay.py
if ($LASTEXITCODE -ne 0) { throw '回放失败' }
$env:LUMO_REPLAY_DIR = $here
$env:LUMO_DATA_DB = "$root/runtime/data/lumo_data.sqlite"
$env:LUMO_JOBS_DB = "$root/runtime/data/webui_jobs.sqlite"
python -B ./report.py
if ($LASTEXITCODE -ne 0) { throw '汇总失败' }
```

输出 `replay_output/P0_conditional_replay_20261215.csv` 和 `replay_summary.json`。数据库后续新增、修订或权限变更可能影响可用性，不能保证与原始报告逐字节一致。原报告记录了当次截止与摘要。

`test_legacy_ledger_no_migration.py` 为隔离 SQLite 回归。完整 51 项使用发布镜像的代码和测试夹具运行，覆盖 chart rank、路由、forward ledger、mine sweeper、短线证据门禁与旧账本不迁移。测试夹具不代表真实行情。
