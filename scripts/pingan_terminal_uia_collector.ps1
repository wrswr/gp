param(
  [int]$PollSeconds = 30,
  [string]$OutputRoot = "",
  [string]$TerminalPath = "E:\平安证券金融终端2.0\hexin.exe",
  [switch]$TestNow
)
$ErrorActionPreference = "Continue"
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class PinganShadowNative {
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
}
"@
if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
  $OutputRoot = Join-Path (Split-Path -Parent $PSScriptRoot) "runtime\research\pingan_terminal_snapshots"
}
New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
$seen = New-Object "System.Collections.Generic.HashSet[string]"
$lastStatus = ""
$allowed = [ordered]@{
  "公告速递" = "公告速递|上市公司公告"
  "大宗交易" = "大宗交易"
  "限售解禁" = "限售解禁|解禁日期"
  "业绩预告" = "业绩预告|预告类型"
  "财经日历" = "财经日历|投资日历"
  "资金流向" = "资金流向|主力净流入"
  "市场资金" = "市场资金|市场概况"
  "宏观数据" = "宏观数据|宏观指标"
  "产品价格" = "产品价格|价格数据"
  "特色数据" = "特色数据"
  "龙虎榜" = "龙虎榜|营业部名称"
}
function Status([string]$text) {
  if ($script:lastStatus -ne $text) {
    Write-Host ("[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $text)
    $script:lastStatus = $text
  }
}
function HashText([string]$text) {
  $sha = [Security.Cryptography.SHA256]::Create()
  try { $bytes = [Text.Encoding]::UTF8.GetBytes($text); return ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace("-", "").ToLowerInvariant() }
  finally { $sha.Dispose() }
}
Write-Host "可见页面采集器运行中：工作日 15:05 后、终端在前台、命中研究页白名单时才保存。Ctrl+C 停止。"
Write-Host ("输出目录：{0}" -f $OutputRoot)
while ($true) {
  try {
    $now = Get-Date
    if ($now.DayOfWeek -in @([System.DayOfWeek]::Saturday, [System.DayOfWeek]::Sunday) -or (-not $TestNow -and $now.TimeOfDay -lt [TimeSpan]::Parse("15:05"))) {
      Status "等待工作日收盘后采集窗口（15:05 起）。"; Start-Sleep $PollSeconds; continue
    }
    $pname = [IO.Path]::GetFileNameWithoutExtension($TerminalPath)
    $proc = Get-Process -Name $pname -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
    if ($null -eq $proc) { Status "等待平安终端进程…"; Start-Sleep $PollSeconds; continue }
    $fg = [PinganShadowNative]::GetForegroundWindow()
    [uint32]$fgpid = 0
    [void][PinganShadowNative]::GetWindowThreadProcessId($fg, [ref]$fgpid)
    if ($fgpid -ne [uint32]$proc.Id) { Status "等待切换到平安终端公开行情/资讯页；只读取前台窗口。"; Start-Sleep $PollSeconds; continue }

    $root = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
    $cond = [System.Windows.Automation.PropertyCondition]::new([System.Windows.Automation.AutomationElement]::ControlTypeProperty, [System.Windows.Automation.ControlType]::Document)
    $docs = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
    if ($docs.Count -eq 0) { Status "当前页面无可访问文档节点，跳过。"; Start-Sleep $PollSeconds; continue }

    foreach ($doc in $docs) {
      $nodes = New-Object "System.Collections.Generic.List[object]"
      $all = $doc.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
      for ($i = 0; $i -lt [Math]::Min($all.Count, 12000); $i++) {
        try {
          $el = $all.Item($i)
          if ($el.Current.IsOffscreen) { continue }
          $name = [string]$el.Current.Name
          $val = ""
          try { $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern); if ($null -ne $vp) { $val = [string]$vp.Current.Value } } catch {}
          if ([string]::IsNullOrWhiteSpace($name)) { $name = $val } elseif ($val -and $val -ne $name) { $name += " | " + $val }
          if ($name) { $nodes.Add([pscustomobject]@{control_type=[string]$el.Current.ControlType.ProgrammaticName; text=$name.Trim()}) }
        } catch {}
      }
      if ($nodes.Count -lt 8) { continue }
      $pageText = ($nodes | ForEach-Object { $_.text }) -join [Environment]::NewLine
      if ($pageText -match "账户登录|登录密码|交易密码|资金密码|证券账户|资金账号|资金帐号|持仓明细|我的持仓|委托记录|成交记录|交割单|银行账号|银行卡号|身份证号|融资融券账户") {
        Status "页面含账户或交易敏感字段，按保护规则跳过。"; continue
      }
      $label = $null
      foreach ($item in $allowed.GetEnumerator()) { if ($pageText -match $item.Value) { $label = [string]$item.Key; break } }
      if (-not $label -or -not (@($nodes | Where-Object { $_.control_type -match "Table|Header|DataItem|Row|Cell" }).Count)) { continue }
      $hash = HashText ($label + [Environment]::NewLine + $pageText)
      if (-not $seen.Add($hash)) { continue }

      $urls = @([regex]::Matches($pageText, "(?i)\bhttps?://[^\s|<>]+") | ForEach-Object { $_.Value } | Select-Object -Unique)
      $codeCandidates = @([regex]::Matches($pageText, "(?<!\d)(?:000|001|002|003|300|301|600|601|603|605|688|689)\d{3}(?!\d)") | ForEach-Object { $_.Value } | Select-Object -Unique)
      $documentUrl = ""
      try { $documentValue = $doc.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern); if ($null -ne $documentValue) { $documentUrl = [string]$documentValue.Current.Value } } catch {}
      $entry = [ordered]@{
        schema_version="pingan_visible_ui_snapshot_v1"
        source="pingan_financial_terminal_2"
        capture_method="windows_uia_visible_page"
        page_category=$label
        capture_mode=$(if ($TestNow) { "manual_intraday_test_only" } else { "after_close_shadow" })
        observed_stock_code_candidates=$codeCandidates
        observed_stock_code_candidate_count=$codeCandidates.Count
        document_url=$documentUrl
        captured_at=(Get-Date).ToString("o")
        host_timezone=[TimeZoneInfo]::Local.Id
        source_asof_status="unknown"
        source_url_candidates=$urls
        content_sha256=$hash
        document_name=[string]$doc.Current.Name
        elements=@($nodes | Select-Object -First 4000)
        usage_status="local_shadow_research_only_not_scoring_input"
      }
      $file=Join-Path $OutputRoot ((Get-Date).ToString("yyyy-MM-dd") + ".jsonl")
      $writer=[IO.StreamWriter]::new($file,$true,[Text.UTF8Encoding]::new($false))
      try { $writer.WriteLine(($entry | ConvertTo-Json -Depth 8 -Compress)) } finally { $writer.Dispose() }
      Status ("已保存 {0} 页面快照：{1}" -f $label,$file)
    }
    if ($lastStatus -notlike "已保存*") { Status "前台页面不是可采集的白名单研究页，或无可访问表格；未采集。" }
  } catch { Status ("可恢复错误：{0}" -f $_.Exception.Message) }
  Start-Sleep $PollSeconds
}