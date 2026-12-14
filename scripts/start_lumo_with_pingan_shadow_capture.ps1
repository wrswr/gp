[CmdletBinding()]
param(
    [string]$TerminalPath = "E:\平安证券金融终端2.0\hexin.exe",
    [switch]$SkipContainer
)
$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $PSScriptRoot
$collectorScript = Join-Path $PSScriptRoot "pingan_terminal_uia_collector.ps1"
$autoExportScript = Join-Path $PSScriptRoot "pingan_terminal_auto_export.ps1"
$outputRoot = Join-Path $repoRoot "runtime\research\pingan_terminal_snapshots"
if (-not (Test-Path -LiteralPath $collectorScript)) { throw "找不到采集脚本：$collectorScript" }
if (-not (Test-Path -LiteralPath $autoExportScript)) { throw "找不到平安自动导出桥接脚本：$autoExportScript" }
New-Item -ItemType Directory -Force -Path $outputRoot | Out-Null

if (-not $SkipContainer) {
    if (-not (Get-Command "docker" -ErrorAction SilentlyContinue)) {
        throw "未找到 Docker CLI。请先启动 Docker Desktop；本脚本不会安装或重建容器。"
    }
    $containerState = & docker inspect --format "{{.State.Running}}" "lumo-trade" 2>$null
    if ($LASTEXITCODE -ne 0) {
        throw "找不到已创建的 lumo-trade 容器。请先在项目目录执行 docker compose up -d lumo-trade；本脚本不会改动或重建 Compose 服务。"
    }
    if ([string]$containerState -ne "true") {
        & docker start "lumo-trade"
        if ($LASTEXITCODE -ne 0) { throw "启动 lumo-trade 容器失败，请检查 Docker Desktop 和容器日志。" }
        Write-Host "已启动已有 lumo-trade 容器。"
    } else { Write-Host "lumo-trade 容器已在运行。" }
}
if (-not (Test-Path -LiteralPath $TerminalPath)) {
    throw "找不到平安证券金融终端：$TerminalPath。可用 -TerminalPath 指定 hexin.exe 的实际路径。"
}
$processName = [IO.Path]::GetFileNameWithoutExtension($TerminalPath)
$terminalProcess = Get-Process -Name $processName -ErrorAction SilentlyContinue | Select-Object -First 1
if ($null -eq $terminalProcess) {
    Start-Process -FilePath $TerminalPath -WorkingDirectory (Split-Path -Parent $TerminalPath)
    Write-Host "已启动终端。请在软件内由你本人登录，并打开公开行情/资讯页面。"
} else { Write-Host "终端已运行；沿用当前会话，不触碰登录状态。" }

function Quote-Argument([string]$Value) {
    return '"' + $Value.Replace('"', '\"') + '"'
}
$requestRoot = Join-Path $repoRoot "runtime\research\pingan_terminal_requests"
$statusPath = Join-Path $requestRoot "bridge_status.json"
$bridgeRunning = $false
if (Test-Path -LiteralPath $statusPath -PathType Leaf) {
    try {
        $bridgeStatus = Get-Content -Raw -LiteralPath $statusPath | ConvertFrom-Json
        $bridgePid = [int]$bridgeStatus.bridge_pid
        $beat = [DateTimeOffset]::Parse([string]$bridgeStatus.heartbeat_at)
        $bridgeProcess = Get-Process -Id $bridgePid -ErrorAction SilentlyContinue
        $bridgeRunning = ($null -ne $bridgeProcess -and
            $bridgeProcess.StartTime.ToUniversalTime() -le $beat.UtcDateTime.AddSeconds(3))
    } catch { $bridgeRunning = $false }
}
if (-not $bridgeRunning) {
    $bridgeArguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $autoExportScript,
        "-Watch", "-ProjectRoot", $repoRoot, "-TerminalRoot", (Split-Path -Parent $TerminalPath))
    $bridgeArgumentLine = ($bridgeArguments | ForEach-Object { Quote-Argument ([string]$_) }) -join " "
    Start-Process -FilePath "powershell.exe" -ArgumentList $bridgeArgumentLine -WindowStyle Hidden
    Write-Host "已启动平安自动导出桥；页面会显示客户端是否打开。"
} else { Write-Host "平安自动导出桥已在运行。" }

$arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $collectorScript, "-OutputRoot", $outputRoot, "-TerminalPath", $TerminalPath)
$argumentLine = ($arguments | ForEach-Object { Quote-Argument ([string]$_) }) -join " "
Start-Process -FilePath "powershell.exe" -ArgumentList $argumentLine -WindowStyle Normal
Write-Host "已启动可见页面采集器。目录：$outputRoot"
Write-Host "平安自动导出桥在后台监听适配器请求；客户端进程状态可在页面查看。"
Write-Host "工作日 15:05 后，在终端前台打开白名单页面时采集；按采集器窗口 Ctrl+C 可停止。"
Write-Host "直接 docker start 不会启动 Windows 桌面软件，请使用本启动器统一启动。"
