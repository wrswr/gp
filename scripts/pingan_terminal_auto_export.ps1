#Requires -Version 5.1
<##
.SYNOPSIS
    由 EOD 适配器触发的平安前复权文本核验与交接桥接。

.DESCRIPTION
    1. 从平安终端 export 目录查找指定交易日的逐股前复权 .txt。
    2. 校验沪深主板非 ST 范围、字段、行情有效性、来源尾注和最后交易日。
    3. 原子复制到 runtime\research\pingan_terminal_inbox\<日期>\qfq，供现有适配器导入。
    4. 原始导出保留；冲突或不符合前复权契约时拒绝交接。

    服务器端通过共享 runtime\research\pingan_terminal_requests 写入请求 JSON。
    本脚本以 -Watch 运行时自动处理请求并把结果写入同目录的 results 子目录。

    原生 .盘后 导出没有前复权口径，不能作为本适配器输入。
#>
[CmdletBinding()]
param(
    [ValidatePattern('^\d{8}$')]
    [string]$TradeDate,
    [string[]]$StockCodes = @(),
    [string]$TerminalRoot = 'E:\平安证券金融终端2.0',
    [string]$ProjectRoot = 'E:\lumo-trade',
    [string]$RequestRoot = '',
    [string]$QfqExportRoot = '',
    [string]$QfqInboxRoot = '',
    [int]$TimeoutSeconds = 180,
    [switch]$Watch,
    [switch]$PrepareOnly,
    [switch]$DryRun,
    [switch]$Once
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$script:PingAnProcessId = 0
$script:PingAnMainWindowHandle = [IntPtr]::Zero
$script:PingAnStartCalendarMonth = [datetime]::MinValue
$script:PingAnEndCalendarMonth = [datetime]::MinValue

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms
Add-Type @'
using System;
using System.Text;
using System.Collections.Generic;
using System.Runtime.InteropServices;
public static class PingAnWindowActivation {
    [StructLayout(LayoutKind.Sequential)]
    public struct KeyboardInput {
        public ushort VirtualKey;
        public ushort ScanCode;
        public uint Flags;
        public uint Time;
        public UIntPtr ExtraInfo;
    }
    [StructLayout(LayoutKind.Explicit, Size = 32)]
    public struct InputUnion {
        [FieldOffset(0)] public KeyboardInput Keyboard;
    }
    [StructLayout(LayoutKind.Sequential)]
    public struct Input {
        public uint Type;
        public InputUnion Data;
    }
    public delegate bool EnumWindowsCallback(IntPtr hWnd, IntPtr lParam);
    public delegate bool EnumChildWindowsCallback(IntPtr hWnd, IntPtr lParam);
    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsCallback callback, IntPtr lParam);
    [DllImport("user32.dll")]
    public static extern bool EnumChildWindows(IntPtr parent, EnumChildWindowsCallback callback, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetClassName(IntPtr hWnd, StringBuilder text, int maxCount);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
    public static string[] DescribeChildWindows(IntPtr parent) {
        var found = new List<string>();
        EnumChildWindows(parent, (h, l) => {
            var cls = new StringBuilder(256);
            GetClassName(h, cls, cls.Capacity);
            RECT r;
            GetWindowRect(h, out r);
            found.Add(String.Format("{0}|{1}|{2},{3},{4},{5}", h, cls, r.Left, r.Top, r.Right, r.Bottom));
            return true;
        }, IntPtr.Zero);
        return found.ToArray();
    }
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowText(IntPtr hWnd, StringBuilder text, int maxCount);
    public static string GetWindowTitle(IntPtr hWnd) {
        var text = new StringBuilder(512);
        GetWindowText(hWnd, text, text.Capacity);
        return text.ToString();
    }
    public static IntPtr[] FindWindows(uint processId) {
        var found = new List<IntPtr>();
        EnumWindows((h, l) => {
            uint currentPid = 0;
            GetWindowThreadProcessId(h, out currentPid);
            if (currentPid == processId) found.Add(h);
            return true;
        }, IntPtr.Zero);
        return found.ToArray();
    }
    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern IntPtr SetActiveWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern IntPtr SetFocus(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool attach);
    [DllImport("kernel32.dll")]
    public static extern uint GetCurrentThreadId();
    public static void ActivateWindow(IntPtr hWnd) {
        uint ignored = 0;
        uint targetThread = GetWindowThreadProcessId(hWnd, out ignored);
        IntPtr foreground = GetForegroundWindow();
        uint foregroundPid = 0;
        uint foregroundThread = foreground == IntPtr.Zero ? 0 : GetWindowThreadProcessId(foreground, out foregroundPid);
        uint currentThread = GetCurrentThreadId();
        bool attachedForeground = foregroundThread != 0 && foregroundThread != currentThread && AttachThreadInput(currentThread, foregroundThread, true);
        bool attachedTarget = targetThread != 0 && targetThread != currentThread && targetThread != foregroundThread && AttachThreadInput(currentThread, targetThread, true);
        try {
            // Keep a maximized terminal maximized; restoring it makes the
            // custom K-line export menu's final row fall outside the window.
            if (!IsZoomed(hWnd)) ShowWindowAsync(hWnd, 9);
            BringWindowToTop(hWnd);
            SetForegroundWindow(hWnd);
            SetActiveWindow(hWnd);
            SetFocus(hWnd);
        } finally {
            if (attachedTarget) AttachThreadInput(currentThread, targetThread, false);
            if (attachedForeground) AttachThreadInput(currentThread, foregroundThread, false);
        }
    }
    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")]
    public static extern bool ShowWindowAsync(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")]
    public static extern bool IsZoomed(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr window, out uint processId);
    [DllImport("user32.dll")]
    public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")]
    public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extraInfo);
    [DllImport("user32.dll")]
    public static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr extraInfo);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern uint SendInput(uint count, Input[] inputs, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    public static extern IntPtr SendMessage(IntPtr hWnd, uint message, IntPtr wParam, IntPtr lParam);
    public static void SendKeyToWindow(IntPtr hWnd, int key) {
        SendMessage(hWnd, 0x0100, (IntPtr)key, IntPtr.Zero);
        SendMessage(hWnd, 0x0101, (IntPtr)key, IntPtr.Zero);
    }
    public static void SendTextToWindow(IntPtr hWnd, string text) {
        foreach (char c in text) SendMessage(hWnd, 0x0102, (IntPtr)c, IntPtr.Zero);
    }
    public static void SendUnicode(string text) {
        var inputs = new Input[text.Length * 2];
        for (int i = 0; i < text.Length; i++) {
            inputs[i * 2] = new Input { Type = 1, Data = new InputUnion { Keyboard = new KeyboardInput { ScanCode = text[i], Flags = 0x0004 } } };
            inputs[i * 2 + 1] = new Input { Type = 1, Data = new InputUnion { Keyboard = new KeyboardInput { ScanCode = text[i], Flags = 0x0006 } } };
        }
        uint sent = SendInput((uint)inputs.Length, inputs, Marshal.SizeOf(typeof(Input)));
        if (sent != inputs.Length) throw new InvalidOperationException("SendInput did not accept all Unicode keystrokes");
    }
}
'@
$null = [PingAnWindowActivation]::SetProcessDPIAware()

function Invoke-ClientClick([int]$X, [int]$Y) {
    [uint32]$foregroundProcessId = 0
    [void][PingAnWindowActivation]::GetWindowThreadProcessId(
        [PingAnWindowActivation]::GetForegroundWindow(), [ref]$foregroundProcessId)
    if ($foregroundProcessId -ne [uint32]$script:PingAnProcessId) {
        throw "平安终端不是前台窗口，拒绝点击：($X, $Y)"
    }
    [PingAnWindowActivation]::SetCursorPos($X, $Y) | Out-Null
    [PingAnWindowActivation]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [PingAnWindowActivation]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 350
}

function Invoke-ClientDoubleClick([int]$X, [int]$Y) {
    [uint32]$foregroundProcessId = 0
    [void][PingAnWindowActivation]::GetWindowThreadProcessId(
        [PingAnWindowActivation]::GetForegroundWindow(), [ref]$foregroundProcessId)
    if ($foregroundProcessId -ne [uint32]$script:PingAnProcessId) {
        throw "平安终端不是前台窗口，拒绝双击：($X, $Y)"
    }
    [PingAnWindowActivation]::SetCursorPos($X, $Y) | Out-Null
    [PingAnWindowActivation]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [PingAnWindowActivation]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 80
    [PingAnWindowActivation]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [PingAnWindowActivation]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 350
}

function Send-Key([byte]$Key) {
    [PingAnWindowActivation]::keybd_event($Key, 0, 0, [UIntPtr]::Zero)
    [PingAnWindowActivation]::keybd_event($Key, 0, 2, [UIntPtr]::Zero)
}

function Send-ClientText([string]$Text) {
    if ($Text -notmatch '^\d{6}$') { throw '股票代码必须是 6 位数字' }
    # The terminal's quote canvas listens to digit key events for fast code
    # entry. Unicode WM_CHAR input can leave the current stock selected while
    # the export dialog later receives the requested code as its filename.
    Start-Sleep -Milliseconds 350
    foreach ($character in $Text.ToCharArray()) {
        Send-Key ([byte](0x30 + [int]::Parse([string]$character)))
        Start-Sleep -Milliseconds 220
    }
    Start-Sleep -Milliseconds 300
    Send-Key 0x0D
}

function Invoke-ClientControlClick([int]$X, [int]$Y) {
    [PingAnWindowActivation]::keybd_event(0x11, 0, 0, [UIntPtr]::Zero)
    try { Invoke-ClientClick $X $Y }
    finally { [PingAnWindowActivation]::keybd_event(0x11, 0, 2, [UIntPtr]::Zero) }
}

function Select-ClientText {
    [PingAnWindowActivation]::keybd_event(0x11, 0, 0, [UIntPtr]::Zero)
    Send-Key 0x41
    [PingAnWindowActivation]::keybd_event(0x11, 0, 2, [UIntPtr]::Zero)
}

function Get-RequestRoot {
    if ($RequestRoot) { return [IO.DirectoryInfo]$RequestRoot }
    return [IO.DirectoryInfo](Join-Path $ProjectRoot 'runtime\research\pingan_terminal_requests')
}

function Get-PinganClientWindows {
    Get-Process -Name 'hexin' -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle -like '平安金融终端*' }
}

function Write-BridgeStatus([IO.DirectoryInfo]$Root, [string]$BridgeState = 'idle',
    [string]$TradeDate = '', [string]$LastError = '') {
    New-Item -ItemType Directory -Force -Path $Root.FullName | Out-Null
    $clients = @(Get-PinganClientWindows)
    $payload = [ordered]@{
        schema_version = 'pingan-terminal-bridge-status-v1'
        bridge_state = $BridgeState
        terminal_state = if ($clients.Count -eq 1) { 'opened' } elseif ($clients.Count -gt 1) { 'ambiguous' } else { 'not_open' }
        bridge_pid = $PID
        terminal_pid = if ($clients.Count -eq 1) { $clients[0].Id } else { $null }
        heartbeat_at = [DateTimeOffset]::UtcNow.ToString('o')
        trade_date = $TradeDate
        last_error = $LastError
    }
    $target = Join-Path $Root.FullName 'bridge_status.json'
    $temporary = $target + ".$PID.tmp"
    $encoding = [Text.UTF8Encoding]::new($false)
    [IO.File]::WriteAllText($temporary, ($payload | ConvertTo-Json -Depth 5), $encoding)
    Move-Item -LiteralPath $temporary -Destination $target -Force
}

function Get-WindowRoot {
    $processes = @(Get-PinganClientWindows)
    if ($processes.Count -ne 1) {
        $exception = [InvalidOperationException]::new("平安终端窗口数量不是 1，无法安全自动导出：$($processes.Count)")
        $exception.Data['PinganWindowCount'] = $processes.Count
        throw $exception
    }
    $process = $processes[0]
    $script:PingAnProcessId = $process.Id
    $script:PingAnMainWindowHandle = $process.MainWindowHandle
    [PingAnWindowActivation]::ShowWindowAsync($process.MainWindowHandle, 3) | Out-Null
    Start-Sleep -Milliseconds 150
    [PingAnWindowActivation]::ActivateWindow($process.MainWindowHandle)
    Start-Sleep -Milliseconds 250
    [uint32]$foregroundProcessId = 0
    [void][PingAnWindowActivation]::GetWindowThreadProcessId(
        [PingAnWindowActivation]::GetForegroundWindow(), [ref]$foregroundProcessId)
    if ($foregroundProcessId -ne [uint32]$process.Id) {
        throw "无法将平安终端切到前台，foreground_pid=$foregroundProcessId target_pid=$($process.Id)"
    }
    $root = [System.Windows.Automation.AutomationElement]::FromHandle($process.MainWindowHandle)
    if ($null -eq $root) { throw '无法取得平安终端 UI Automation 根节点' }
    return $root
}

function Find-Element([System.Windows.Automation.AutomationElement]$Root, [string]$Name, [int]$Timeout = 12) {
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::NameProperty, $Name)
    $deadline = [datetime]::UtcNow.AddSeconds($Timeout)
    do {
        $element = $Root.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $condition)
        if ($null -ne $element) { return $element }
        Start-Sleep -Milliseconds 250
    } while ([datetime]::UtcNow -lt $deadline)
    return $null
}

function Find-TopWindow([string[]]$Names, [int]$Timeout = 12) {
    $deadline = [datetime]::UtcNow.AddSeconds($Timeout)
    do {
        foreach ($handle in [PingAnWindowActivation]::FindWindows([uint32]$script:PingAnProcessId)) {
            $name = [PingAnWindowActivation]::GetWindowTitle($handle)
            if ($Names -contains $name) {
                # The export form is a separate top-level PingAn window. Bring
                # that HWND itself forward before sending date/edit keystrokes;
                # activating only the main chart sends them to its quote search.
                [PingAnWindowActivation]::ActivateWindow($handle)
                Start-Sleep -Milliseconds 150
                $window = [System.Windows.Automation.AutomationElement]::FromHandle($handle)
                if ($null -ne $window) { return $window }
            }
        }
        Start-Sleep -Milliseconds 250
    } while ([datetime]::UtcNow -lt $deadline)
    return $null
}

function Invoke-Element([System.Windows.Automation.AutomationElement]$Element) {
    if (-not $Element.Current.IsEnabled -or $Element.Current.IsOffscreen -or
        $Element.Current.ProcessId -ne $script:PingAnProcessId) {
        throw "平安终端控件不可用：$($Element.Current.Name)"
    }
    $pattern = $null
    if ($Element.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        $pattern.Invoke()
        return
    }
    $bounds = $Element.Current.BoundingRectangle
    if ($bounds.IsEmpty -or $bounds.Width -le 0 -or $bounds.Height -le 0) {
        throw "控件没有可用的屏幕位置：$($Element.Current.Name)"
    }
    Invoke-ClientClick ([int]($bounds.X + $bounds.Width / 2)) ([int]($bounds.Y + $bounds.Height / 2))
}

function Set-ToggleOn([System.Windows.Automation.AutomationElement]$Element) {
    $pattern = $null
    if (-not $Element.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) {
        throw "复选框没有 TogglePattern：$($Element.Current.Name)"
    }
    if ($pattern.Current.ToggleState -ne [System.Windows.Automation.ToggleState]::On) { $pattern.Toggle() }
}

function Select-Item([System.Windows.Automation.AutomationElement]$Element, [bool]$Add = $false) {
    $pattern = $null
    if (-not $Element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        throw "列表项没有 SelectionItemPattern：$($Element.Current.Name)"
    }
    if ($Add) { $pattern.AddToSelection() } else { $pattern.Select() }
    Start-Sleep -Milliseconds 150
    if (-not $pattern.Current.IsSelected) { throw "列表项选择未生效：$($Element.Current.Name)" }
}

function Set-DateEditors([System.Windows.Automation.AutomationElement]$Dialog, [string]$DateText) {
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Edit)
    $edits = $Dialog.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
    $matched = 0
    foreach ($edit in $edits) {
        $valuePattern = $null
        if (-not $edit.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$valuePattern)) { continue }
        $value = [string]$valuePattern.Current.Value
        if ($value -match '^\d{4}([/年-])\d{1,2}([/月-])\d{1,2}') {
            $valuePattern.SetValue($DateText)
            $matched++
        }
    }
    if ($matched -ge 2) { return }
    # 日期框在部分版本是自绘控件，不提供 ValuePattern。
    # 导出窗口固定布局中两个日期框位于开始日期和终止日期标签右侧。
    Invoke-ClientClick 950 594
    Select-ClientText
    Send-ClientText $DateText
    Invoke-ClientClick 1190 594
    Select-ClientText
    Send-ClientText $DateText
    Start-Sleep -Milliseconds 300
}

function Get-ExportFiles([string]$Date, [datetime]$StartedAt) {
    $output = Join-Path $TerminalRoot 'output'
    if (-not (Test-Path -LiteralPath $output -PathType Container)) { return @() }
    return @(Get-ChildItem -LiteralPath $output -File -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match "^$Date-$Date#(上证|深证)#日线\.盘后$" -and $_.LastWriteTime -ge $StartedAt } |
        Sort-Object Name)
}

function Get-FileSha256([IO.FileInfo]$Path) {
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path.FullName).Hash.ToLowerInvariant()
}

function Get-PinganQfqExportRoot {
    if ($QfqExportRoot) { return $QfqExportRoot }
    return (Join-Path $TerminalRoot 'export')
}

function Get-PinganQfqInboxRoot {
    if ($QfqInboxRoot) { return $QfqInboxRoot }
    if ($env:PINGAN_TERMINAL_INBOX_ROOT) { return $env:PINGAN_TERMINAL_INBOX_ROOT }
    return (Join-Path $ProjectRoot 'runtime\research\pingan_terminal_inbox')
}

function Test-PinganQfqExport([IO.FileInfo]$File, [string]$Date, [string]$StartDate = '') {
    try {
        $bytes = [IO.File]::ReadAllBytes($File.FullName)
        $text = [Text.Encoding]::UTF8.GetString($bytes).TrimStart([char]0xFEFF)
        if ($text -match [char]0xFFFD) { $text = [Text.Encoding]::GetEncoding(936).GetString($bytes) }
        $lines = @($text -split '\r\n|\n|\r' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        if ($lines.Count -lt 4) { return $null }
        $header = [regex]::Match($lines[0], '^([0-9]{6})\s+(.+?)\s+日线\s+前复权$')
        if (-not $header.Success -or
            $lines[1] -ne '日期 开盘 最高 最低 收盘 成交量 成交额' -or
            $lines[-1] -notmatch '^数据来源[：:]金融终端2\.0[（(]平安金融终端[）)]$') { return $null }
        $code = $header.Groups[1].Value
        $name = $header.Groups[2].Value.Trim()
        if ($code -notmatch '^(000|001|002|003|600|601|603|605)\d{3}$' -or
            ($name -replace '\s+', '') -match '^(\*?ST|S\*ST|SST)') { return $null }
        $previous = [datetime]::MinValue
        $firstBarDate = [datetime]::MinValue
        $rowCount = 0
        for ($i = 2; $i -lt $lines.Count - 1; $i++) {
            $cells = @($lines[$i] -split '\s+')
            if ($cells.Count -ne 7) { return $null }
            $barDate = [datetime]::MinValue
            if (-not [datetime]::TryParseExact($cells[0], 'MM/dd/yyyy',
                [Globalization.CultureInfo]::InvariantCulture,
                [Globalization.DateTimeStyles]::None, [ref]$barDate)) { return $null }
            if ($barDate -le $previous) { return $null }
            if ($rowCount -eq 0) { $firstBarDate = $barDate }
            $previous = $barDate
            $rowCount++
            $values = @()
            for ($j = 1; $j -lt 7; $j++) {
                $value = [double]0
                if (-not [double]::TryParse($cells[$j], [Globalization.NumberStyles]::Float,
                    [Globalization.CultureInfo]::InvariantCulture, [ref]$value) -or
                    [double]::IsNaN($value) -or [double]::IsInfinity($value)) { return $null }
                $values += $value
            }
            $open = $values[0]; $high = $values[1]; $low = $values[2]
            $close = $values[3]; $volume = $values[4]; $amount = $values[5]
            if ($low -le 0 -or $high -lt [math]::Max($open, $close) -or
                $low -gt [math]::Min($open, $close) -or $volume -lt 0 -or $amount -lt 0) { return $null }
        }
        if ($previous.ToString('yyyyMMdd') -ne $Date) { return $null }
        if ($StartDate) {
            $expectedStart = [datetime]::ParseExact($StartDate, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
            # PingAn's date controls are custom panes in some client builds and
            # expose no UIA ValuePattern. Validate the exported payload instead.
            # The terminal occasionally leaves its date range open-ended when a
            # custom calendar click lands in the wrong month. Bound both ends of
            # the first bar date so an oversized history export cannot pass.
            if ($firstBarDate -lt $expectedStart.AddDays(-7) -or
                $firstBarDate -gt $expectedStart.AddDays(14) -or $rowCount -lt 450) { return $null }
        }
        return [pscustomobject]@{
            code = $code; name = $name; path = $File.FullName
            bytes = $bytes.Length
            first_trade_date = $firstBarDate.ToString('yyyy-MM-dd'); rows = $rowCount
            last_write_time_utc = $File.LastWriteTimeUtc
            sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $File.FullName).Hash.ToLowerInvariant()
        }
    } catch { return $null }
}

function Stage-PinganQfqExports([string]$Date, [bool]$NoWrite) {
    $sourceRoot = Get-PinganQfqExportRoot
    $inboxRoot = Get-PinganQfqInboxRoot
    if (-not (Test-Path -LiteralPath $sourceRoot -PathType Container)) {
        return [pscustomobject]@{ status = 'missing_qfq_export'; trade_date = $Date; source_root = $sourceRoot; files = @(); reason = 'terminal_qfq_export_directory_missing' }
    }
    $anchorDate = [datetime]::ParseExact($Date, 'yyyyMMdd', [Globalization.CultureInfo]::InvariantCulture)
    $expectedStart = $anchorDate.AddYears(-2)
    if ($expectedStart -lt [datetime]'2024-01-01') { $expectedStart = [datetime]'2024-01-01' }
    $startText = $expectedStart.ToString('yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
    $candidates = @(Get-ChildItem -LiteralPath $sourceRoot -Filter '*.txt' -File -ErrorAction SilentlyContinue |
        ForEach-Object { Test-PinganQfqExport $_ $Date $startText } | Where-Object { $null -ne $_ })
    if ($candidates.Count -eq 0) {
        return [pscustomobject]@{ status = 'missing_qfq_export'; trade_date = $Date; source_root = $sourceRoot; files = @(); reason = 'no_verified_front_adjusted_text_for_trade_date' }
    }
    $groups = @($candidates | Group-Object code)
    $targetDir = Join-Path (Join-Path $inboxRoot $Date) 'qfq'
    if (-not $NoWrite) { New-Item -ItemType Directory -Force -Path $targetDir | Out-Null }
    $staged = @()
    $already = @()
    $superseded = @()
    foreach ($group in $groups) {
        # Repeated UI exports can legitimately differ after a prior interrupted
        # attempt. Every candidate has already passed the same QFQ/date checks;
        # keep the newest verified terminal export and retain older files for
        # audit instead of blocking the entire roster on stale duplicates.
        $ordered = @($group.Group | Sort-Object last_write_time_utc -Descending)
        $source = $ordered[0]
        foreach ($older in @($ordered | Select-Object -Skip 1)) {
            $superseded += [pscustomobject]@{
                code = $older.code; path = $older.path; sha256 = $older.sha256
                superseded_by = $source.path
            }
        }
        $target = Join-Path $targetDir ("{0}_QFQ_{1}.txt" -f $source.code, $Date)
        if (Test-Path -LiteralPath $target -PathType Leaf) {
            $existingHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $target).Hash.ToLowerInvariant()
            if ($existingHash -ne $source.sha256) {
                return [pscustomobject]@{ status = 'conflict'; trade_date = $Date; code = $source.code; target = $target; reason = 'staged_payload_hash_mismatch'; files = @($staged + $already) }
            }
            $already += [pscustomobject]@{ code = $source.code; source = $source.path; target = $target; sha256 = $source.sha256; status = 'already_staged' }
            continue
        }
        if ($NoWrite) {
            $staged += [pscustomobject]@{ code = $source.code; source = $source.path; target = $target; sha256 = $source.sha256; status = 'would_stage' }
            continue
        }
        $temporary = Join-Path $targetDir (".{0}.{1}.tmp" -f ([IO.Path]::GetFileName($target)), $PID)
        try {
            Copy-Item -LiteralPath $source.path -Destination $temporary -ErrorAction Stop
            $moveComplete = $false
            $moveDeadline = [DateTimeOffset]::UtcNow.AddSeconds(8)
            do {
                try {
                    [IO.File]::Move($temporary, $target)
                    $staged += [pscustomobject]@{ code = $source.code; source = $source.path; target = $target; sha256 = $source.sha256; status = 'staged' }
                    $moveComplete = $true
                    break
                } catch [IO.IOException] {
                    # The collector can consume a just-staged file while this
                    # bridge is committing the same target. Treat a matching
                    # concurrent target as success; retry if it was consumed
                    # between the collision and hash check.
                    if (Test-Path -LiteralPath $target -PathType Leaf) {
                        try {
                            $concurrentHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $target).Hash.ToLowerInvariant()
                            if ($concurrentHash -eq $source.sha256) {
                                $already += [pscustomobject]@{ code = $source.code; source = $source.path; target = $target; sha256 = $source.sha256; status = 'already_staged_concurrently' }
                                $moveComplete = $true
                                break
                            }
                            return [pscustomobject]@{ status = 'conflict'; trade_date = $Date; code = $source.code; target = $target; reason = 'concurrent_staged_payload_hash_mismatch'; files = @($staged + $already) }
                        } catch {
                            # A collector may move the file before this read;
                            # retry the atomic commit while the temporary copy exists.
                        }
                    }
                    if ([DateTimeOffset]::UtcNow -ge $moveDeadline) { throw }
                    Start-Sleep -Milliseconds 200
                }
            } while ([DateTimeOffset]::UtcNow -lt $moveDeadline)
            if (-not $moveComplete) { throw "无法提交已验证行情文件：$target" }
        } finally {
            if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary -Force }
        }
    }
    $status = if ($staged.Count -gt 0 -and -not $NoWrite) { 'staged' }
        elseif ($staged.Count -gt 0) { 'dry_run' }
        else { 'already_staged' }
    return [pscustomobject]@{
        status = $status; trade_date = $Date; source_root = $sourceRoot
        inbox = $targetDir; files_staged = $staged.Count; files_already_staged = $already.Count
        files = @($staged + $already); superseded_files = $superseded; source_files_retained = $true
        note = 'Only verified per-stock QFQ text is staged; native .盘后 files are never treated as front-adjusted data.'
    }
}

function Invoke-PinganExport([string]$Date, [bool]$NoUi) {
    $startedAt = (Get-Date).AddSeconds(-2)
    $dateText = "{0}/{1}/{2}" -f $Date.Substring(0,4), $Date.Substring(4,2), $Date.Substring(6,2)
    if ($NoUi) {
        $files = @(Get-ExportFiles $Date $startedAt)
        return [pscustomobject]@{ status = 'dry_run'; trade_date = $Date; export_files = @($files | ForEach-Object { $_.FullName }) }
    }
    $window = Get-WindowRoot
    # 平安终端主菜单为自绘控件，统一使用已核验的三步菜单路径。
    Invoke-ClientClick 1145 265
    Invoke-ClientClick 1243 457
    Invoke-ClientClick 1477 559
    Start-Sleep -Milliseconds 800
    $window = Get-WindowRoot
    $dialog = Find-TopWindow @('数据导出', '导出个股数据:<上证日线>', '导出个股数据:<深证日线>') -Timeout 30
    if ($null -eq $dialog) {
        # 部分版本把导出窗作为主窗口的子树暴露，标题不会出现在顶层窗口列表。
        $dialog = $window
        if ($null -eq (Find-Element $dialog '开始' 30)) { throw '数据导出窗口没有出现' }
    }
    Set-DateEditors $dialog $dateText
    # 自绘控件不在完整的 UI Automation 子树中，使用终端坐标。
    Invoke-ClientClick 862 682
    Invoke-ClientClick 1009 641
    Invoke-ClientControlClick 1009 659
    Invoke-ClientClick 1229 677
    if ($PrepareOnly) {
        return [pscustomobject]@{ status = 'prepared'; trade_date = $Date; note = '日期和行情范围已填写，尚未启动导出' }
    }
    $startedAt = Get-Date
    Invoke-ClientClick 1145 972
    $deadline = [datetime]::UtcNow.AddSeconds($TimeoutSeconds)
    do {
        $files = @(Get-ExportFiles $Date $startedAt)
        $child = Find-TopWindow @('导出个股数据:<上证日线>', '导出个股数据:<深证日线>') -Timeout 1
        if ($files.Count -ge 1 -and $null -eq $child) { break }
        Start-Sleep -Milliseconds 500
    } while ([datetime]::UtcNow -lt $deadline)
    $files = @(Get-ExportFiles $Date $startedAt)
    if ($files.Count -eq 0) { return [pscustomobject]@{ status = 'missing_export'; trade_date = $Date; export_files = @(); output_root = (Join-Path $TerminalRoot 'output') } }
    return [pscustomobject]@{ status = if ($files.Count -ge 2) { 'ready' } else { 'partial' }; trade_date = $Date; export_files = @($files | ForEach-Object { [pscustomobject]@{ path = $_.FullName; bytes = $_.Length; sha256 = Get-FileSha256 $_; last_write_time = $_.LastWriteTime.ToString('o') } }); output_root = (Join-Path $TerminalRoot 'output') }
}

function Invoke-ClientRightClick([int]$X, [int]$Y) {
    [uint32]$foregroundProcessId = 0
    [void][PingAnWindowActivation]::GetWindowThreadProcessId(
        [PingAnWindowActivation]::GetForegroundWindow(), [ref]$foregroundProcessId)
    if ($foregroundProcessId -ne [uint32]$script:PingAnProcessId) {
        throw "平安终端不是前台窗口，拒绝右键：($X, $Y)"
    }
    [PingAnWindowActivation]::SetCursorPos($X, $Y) | Out-Null
    [PingAnWindowActivation]::mouse_event(0x0008, 0, 0, 0, [UIntPtr]::Zero)
    [PingAnWindowActivation]::mouse_event(0x0010, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 350
}

function Set-DialogTextAt([System.Windows.Automation.AutomationElement]$Dialog, [int]$OffsetX,
    [int]$OffsetY, [string]$Value) {
    $dialogHandle = [IntPtr]$Dialog.Current.NativeWindowHandle
    if ($dialogHandle -ne [IntPtr]::Zero) {
        [PingAnWindowActivation]::ActivateWindow($dialogHandle)
        Start-Sleep -Milliseconds 100
    }
    $bounds = $Dialog.Current.BoundingRectangle
    Invoke-ClientClick ([int]($bounds.X + $OffsetX)) ([int]($bounds.Y + $OffsetY))
    Select-ClientText
    [PingAnWindowActivation]::SendUnicode($Value)
    Send-Key 0x09
    Start-Sleep -Milliseconds 200
}

function Get-DialogDateValues([System.Windows.Automation.AutomationElement]$Dialog) {
    $condition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Edit)
    $edits = $Dialog.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
    $values = @()
    foreach ($edit in $edits) {
        $pattern = $null
        if (-not $edit.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) { continue }
        if ([string]$pattern.Current.Value -match '^\d{4}([/-])\d{1,2}([/-])\d{1,2}') {
            $values += [pscustomobject]@{ Element = $edit; Pattern = $pattern }
        }
    }
    return $values
}

function Set-DialogDateRange([System.Windows.Automation.AutomationElement]$Dialog,
    [string]$StartText, [string]$EndText) {
    $bounds = $Dialog.Current.BoundingRectangle
    $dialogHandle = [IntPtr]$Dialog.Current.NativeWindowHandle
    if ($dialogHandle -ne [IntPtr]::Zero) {
        [PingAnWindowActivation]::ActivateWindow($dialogHandle)
        Start-Sleep -Milliseconds 100
    }

    $liveDates = @(Get-DialogDateValues $Dialog)
    if ($liveDates.Count -ge 2) {
        try {
            $startCurrent = [datetime]::Parse([string]$liveDates[0].Pattern.Current.Value,
                [Globalization.CultureInfo]::CurrentCulture)
            $endCurrent = [datetime]::Parse([string]$liveDates[1].Pattern.Current.Value,
                [Globalization.CultureInfo]::CurrentCulture)
            $script:PingAnStartCalendarMonth = [datetime]::new($startCurrent.Year, $startCurrent.Month, 1)
            $script:PingAnEndCalendarMonth = [datetime]::new($endCurrent.Year, $endCurrent.Month, 1)
        } catch { }
    }

    function Set-OneCalendarDate([string]$Text, [bool]$IsEnd) {
        $target = [datetime]::ParseExact($Text, 'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
        if ($IsEnd) {
            $buttonX = 599; $gridX = 439; $leftMonthX = 431; $rightMonthX = 553
            $currentMonth = $script:PingAnEndCalendarMonth
        } else {
            # DatePicker drop arrow is at the far-right edge of the start editor.
            $buttonX = 331; $gridX = 160; $leftMonthX = 148; $rightMonthX = 270
            $currentMonth = $script:PingAnStartCalendarMonth
        }
        if ($currentMonth -isnot [datetime] -or $currentMonth -eq [datetime]::MinValue) {
            $today = Get-Date
            $currentMonth = [datetime]::new($today.Year, $today.Month, 1)
            if (-not $IsEnd) { $currentMonth = $currentMonth.AddMonths(-1) }
        }

        # First click focuses this custom editor; the second opens its calendar.
        Invoke-ClientClick ([int]($bounds.X + $buttonX)) ([int]($bounds.Y + 288))
        Invoke-ClientClick ([int]($bounds.X + $buttonX)) ([int]($bounds.Y + 288))
        $targetMonth = [datetime]::new($target.Year, $target.Month, 1)
        $monthDelta = (($targetMonth.Year - $currentMonth.Year) * 12) + ($targetMonth.Month - $currentMonth.Month)
        $monthButtonX = if ($monthDelta -lt 0) { $leftMonthX } else { $rightMonthX }
        for ($monthStep = 0; $monthStep -lt [math]::Abs($monthDelta); $monthStep++) {
            Invoke-ClientClick ([int]($bounds.X + $monthButtonX)) ([int]($bounds.Y + 336))
        }
        $firstDay = Get-Date -Year $target.Year -Month $target.Month -Day 1
        $mondayFirstOffset = ([int]$firstDay.DayOfWeek + 6) % 7
        $cellIndex = $mondayFirstOffset + $target.Day - 1
        $column = $cellIndex % 7
        $row = [math]::Floor($cellIndex / 7)
        $x = [int]($bounds.X + $gridX + (45 * $column))
        $y = [int]($bounds.Y + 398 + (26 * $row))
        Invoke-ClientClick $x $y
        Start-Sleep -Milliseconds 100
        $newMonth = [datetime]::new($target.Year, $target.Month, 1)
        if ($IsEnd) { $script:PingAnEndCalendarMonth = $newMonth }
        else { $script:PingAnStartCalendarMonth = $newMonth }
    }

    Set-OneCalendarDate $StartText $false
    Set-OneCalendarDate $EndText $true
}

function Invoke-PinganQfqExportForCode([string]$Code, [string]$Date) {
    if ($Code -notmatch '^(000|001|002|003|600|601|603|605)\d{3}$') {
        throw "股票代码不在沪深主板范围内：$Code"
    }
    $startDate = ([datetime]::ParseExact($Date, 'yyyyMMdd', [Globalization.CultureInfo]::InvariantCulture)).AddYears(-2)
    if ($startDate -lt [datetime]'2024-01-01') { $startDate = [datetime]'2024-01-01' }
    $startText = $startDate.ToString('yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
    $endText = [datetime]::ParseExact($Date, 'yyyyMMdd', [Globalization.CultureInfo]::InvariantCulture).ToString('yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)

    $window = Get-WindowRoot
    $windowBounds = $window.Current.BoundingRectangle
    if ($windowBounds.IsEmpty) { throw '无法读取平安终端窗口位置' }
    if ($window.Current.Name -match '自选股') {
        # When the terminal opens on a quote list, first enter its chart view.
        # Typing a code while the table is active can leave the old chart selected.
        $rowX = [int]($windowBounds.X + 230)
        $rowY = [int]($windowBounds.Y + 230)
        Invoke-ClientDoubleClick $rowX $rowY
        Start-Sleep -Milliseconds 900
        $window = Get-WindowRoot
        if ($window.Current.Name -match '自选股') {
            throw '自选股列表未进入个股行情图，拒绝继续导出'
        }
        $windowBounds = $window.Current.BoundingRectangle
    }
    # 当前窗口的日线图在客户区左侧；敲入 6 位代码后由终端切换到对应个股。
    $chartX = [int]($windowBounds.X + 300)
    $chartY = [int]($windowBounds.Y + 250)
    # Clear a stale keyboard-helper query before entering the requested symbol.
    Send-Key 0x1B
    Start-Sleep -Milliseconds 100
    Invoke-ClientClick $chartX $chartY
    Send-ClientText $Code
    # The quote panel changes before the K-line canvas finishes replacing its
    # data. Wait for that refresh before opening the daily export menu.
    Start-Sleep -Milliseconds 2500
    # Select the visible 日线 tab on both quote-list and intraday chart layouts.
    # The main window title remains generic in this client build.
    $windowBounds = $window.Current.BoundingRectangle
    Invoke-ClientClick ([int]($windowBounds.X + 130)) ([int]($windowBounds.Y + 147))
    Start-Sleep -Milliseconds 1500
    $window = Get-WindowRoot
    Invoke-ClientRightClick $chartX $chartY
    # PingAn's custom context menu is not exposed by UIA. Its verified final
    # row “日线数据导出” is 169x809 px from the chart right-click anchor.
    Start-Sleep -Milliseconds 200
    Invoke-ClientClick ($chartX + 169) ($chartY + 809)
    Start-Sleep -Milliseconds 700

    $dialog = Find-TopWindow @('K线数据导出', '数据导出') -Timeout 15
    if ($null -eq $dialog) { throw "$Code 未打开 K 线数据导出窗口" }
    $bounds = $dialog.Current.BoundingRectangle
    if ($bounds.IsEmpty) { throw "$Code 导出窗口没有可用位置" }
    # The custom dropdown order is 不复权 / 前复权 / 后复权.
    Invoke-ClientClick ([int]($bounds.X + 240)) ([int]($bounds.Y + 220))
    Start-Sleep -Milliseconds 120
    Invoke-ClientClick ([int]($bounds.X + 240)) ([int]($bounds.Y + 310))
    Set-DialogDateRange $dialog $startText $endText
    $fileName = "${Code}_日线_前复权_${Date}_auto_${PID}_$([DateTime]::UtcNow.ToString('HHmmssfff'))"
    Set-DialogTextAt $dialog 355 420 $fileName
    if ($PrepareOnly) {
        $allControls = $dialog.FindAll([System.Windows.Automation.TreeScope]::Descendants,
            [System.Windows.Automation.Condition]::TrueCondition)
        return [pscustomobject]@{
            status = 'prepared'; code = $Code; trade_date = $Date
            dialog_bounds = [string]$dialog.Current.BoundingRectangle
            dialog_hwnd = $dialog.Current.NativeWindowHandle
            native_children = @([PingAnWindowActivation]::DescribeChildWindows(
                [IntPtr]$dialog.Current.NativeWindowHandle))
            ui_controls = @($allControls | Where-Object {
                $_.Current.ControlType -in @(
                    [System.Windows.Automation.ControlType]::Edit,
                    [System.Windows.Automation.ControlType]::ComboBox,
                    [System.Windows.Automation.ControlType]::Button,
                    [System.Windows.Automation.ControlType]::Text)
            } | Select-Object -First 60 | ForEach-Object { [pscustomobject]@{
                type = $_.Current.ControlType.ProgrammaticName; name = $_.Current.Name
                automation_id = $_.Current.AutomationId; hwnd = $_.Current.NativeWindowHandle
                bounds = [string]$_.Current.BoundingRectangle
            } })
            expected_start = $startText; expected_end = $endText
            expected_file_name = $fileName
        }
    }

    # Re-read the dialog bounds after editing; the custom form can relayout.
    $dialogHandle = [IntPtr]$dialog.Current.NativeWindowHandle
    [PingAnWindowActivation]::ActivateWindow($dialogHandle)
    Start-Sleep -Milliseconds 350
    $bounds = $dialog.Current.BoundingRectangle
    $exportX = [int]($bounds.X + 532)
    $exportY = [int]($bounds.Y + 680)
    $expectedPath = Join-Path (Get-PinganQfqExportRoot) ($fileName + '.txt')
    $exportStartedAt = Get-Date
    Invoke-ClientClick $exportX $exportY
    Start-Sleep -Milliseconds 800
    # Retry only while the exact export form still has focus.
    if (-not (Test-Path -LiteralPath $expectedPath -PathType Leaf) -and
        [PingAnWindowActivation]::GetForegroundWindow() -eq $dialogHandle) {
        Invoke-ClientClick $exportX $exportY
    }
    $deadline = [datetime]::UtcNow.AddSeconds($TimeoutSeconds)
    $valid = $null
    $defaultNamePattern = '^' + [regex]::Escape("${Code}_日线_前复权_${Date}") + '(?:_auto(?:_[^.]+)?)?\.txt$'
    $freshnessCutoff = $exportStartedAt.AddSeconds(-3)
    do {
        # The client may ignore the custom filename and always write its
        # default "<code>_日线_前复权_<date>_auto.txt". Validate matching files
        # directly. NTFS timestamp precision and the terminal's file writer
        # can make LastWriteTime appear a fraction before exportStartedAt even
        # when this export just completed.
        $candidates = @(Get-ChildItem -LiteralPath (Get-PinganQfqExportRoot) -Filter '*.txt' -File -ErrorAction SilentlyContinue |
            Where-Object {
                $_.FullName -eq $expectedPath -or
                ($_.Name -match $defaultNamePattern -and $_.LastWriteTime -ge $freshnessCutoff)
            } |
            ForEach-Object { Test-PinganQfqExport $_ $Date $startText } |
            Where-Object { $null -ne $_ })
        if ($candidates.Count -gt 0) {
            $valid = @($candidates | Sort-Object last_write_time_utc -Descending)[0]
            break
        }
        Start-Sleep -Milliseconds 500
    } while ([datetime]::UtcNow -lt $deadline)
    if ($null -eq $valid) {
        $reason = if (Test-Path -LiteralPath $expectedPath -PathType Leaf) { '文件未通过前复权校验' }
            else { '未生成预期导出文件' }
        throw "$Code 平安导出失败：$reason ($fileName.txt)"
    }
    $notice = Find-TopWindow @('数据导出提示', '数据导出') -Timeout 2
    if ($null -ne $notice) {
        $noticeHandle = [IntPtr]$notice.Current.NativeWindowHandle
        $done = Find-Element $notice '完成' 2
        if ($null -ne $done) {
            try { Invoke-Element $done } catch { }
        }
        Start-Sleep -Milliseconds 250
        $noticeStillOpen = @([PingAnWindowActivation]::FindWindows([uint32]$script:PingAnProcessId) |
            Where-Object { $_ -eq $noticeHandle }).Count -gt 0
        if ($noticeStillOpen) {
            # The completion prompt is a native modal with the blue “完成”
            # button focused by default on this build. Enter is reliable across
            # the terminal's DPI-scaled dialog coordinates.
            [PingAnWindowActivation]::ActivateWindow($noticeHandle)
            Start-Sleep -Milliseconds 100
            Send-Key 0x0D
            Start-Sleep -Milliseconds 250
            $noticeStillOpen = @([PingAnWindowActivation]::FindWindows([uint32]$script:PingAnProcessId) |
                Where-Object { $_ -eq $noticeHandle }).Count -gt 0
        }
        if ($noticeStillOpen) {
            # Some terminal builds draw the completion button without exposing
            # it to UI Automation. It sits at the same dialog-relative position
            # as the export button in this build; click it only while the exact
            # completion dialog is still open.
            $noticeBounds = $notice.Current.BoundingRectangle
            if ($noticeBounds.IsEmpty) { throw "$Code 导出完成提示没有可用位置" }
            Invoke-ClientClick ([int]($noticeBounds.X + 532)) ([int]($noticeBounds.Y + 680))
            Start-Sleep -Milliseconds 250
            $noticeStillOpen = @([PingAnWindowActivation]::FindWindows([uint32]$script:PingAnProcessId) |
                Where-Object { $_ -eq $noticeHandle }).Count -gt 0
        }
        if ($noticeStillOpen) {
            $dialogException = [InvalidOperationException]::new("$Code 平安导出完成提示未关闭")
            $dialogException.Data['PinganCompletionDialogOpen'] = $true
            throw $dialogException
        }
    }
    if ($valid.code -ne $Code) {
        $identityException = [InvalidOperationException]::new(
            "$Code 导出身份不匹配，终端文件内容对应 $($valid.code) $($valid.name)")
        $identityException.Data['PinganStockCodeMismatch'] = $true
        $identityException.Data['PinganRequestedCode'] = $Code
        $identityException.Data['PinganExportedCode'] = $valid.code
        throw $identityException
    }
    return $valid
}

function Process-TradeDate([string]$Date, [bool]$NoUi, [string[]]$RequestedCodes = @(),
    [IO.DirectoryInfo]$BridgeRoot = $null) {
    if ($NoUi -or $RequestedCodes.Count -eq 0) {
        return Stage-PinganQfqExports $Date $NoUi
    }
    $codes = @($RequestedCodes | ForEach-Object { ([string]$_ -replace '\D', '') } |
        Where-Object { $_ -match '^(000|001|002|003|600|601|603|605)\d{3}$' } | Select-Object -Unique)
    if ($codes.Count -eq 0) {
        return [pscustomobject]@{ status = 'rejected'; trade_date = $Date; reason = 'request_has_no_sh_sz_mainboard_codes' }
    }
    # A missing or ambiguous terminal window is a batch-level prerequisite,
    # not a per-stock export failure. Let the watcher keep the request and
    # retry after the user opens the single licensed terminal window.
    $clientWindows = @(Get-PinganClientWindows)
    if ($clientWindows.Count -ne 1) {
        $windowException = [InvalidOperationException]::new(
            "平安终端窗口数量不是 1，暂不处理采集请求：$($clientWindows.Count)")
        $windowException.Data['PinganWindowCount'] = $clientWindows.Count
        throw $windowException
    }
    $exports = @()
    $exportFailures = @()
    $anchorDate = [datetime]::ParseExact($Date, 'yyyyMMdd', [Globalization.CultureInfo]::InvariantCulture)
    $expectedStart = $anchorDate.AddYears(-2)
    if ($expectedStart -lt [datetime]'2024-01-01') { $expectedStart = [datetime]'2024-01-01' }
    $startText = $expectedStart.ToString('yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
    $verifiedByCode = @{}
    $existingCandidates = @(Get-ChildItem -LiteralPath (Get-PinganQfqExportRoot) -Filter '*.txt' -File -ErrorAction SilentlyContinue |
        ForEach-Object { Test-PinganQfqExport $_ $Date $startText } | Where-Object { $null -ne $_ })
    foreach ($group in @($existingCandidates | Group-Object code)) {
        $latest = @($group.Group | Sort-Object last_write_time_utc -Descending | Select-Object -First 1)
        if ($latest.Count -gt 0) { $verifiedByCode[$group.Name] = $latest[0] }
    }
    if ($existingCandidates.Count -gt 0) {
        # The terminal remembers the two visible calendar months between
        # exports. Seed that state from the newest verified UI export so the
        # first new symbol navigates from the month that the terminal actually
        # last used, rather than assuming the current month.
        $calendarSeed = @($existingCandidates | Sort-Object last_write_time_utc -Descending | Select-Object -First 1)[0]
        try {
            $seedStart = [datetime]::ParseExact([string]$calendarSeed.first_trade_date,
                'yyyy-MM-dd', [Globalization.CultureInfo]::InvariantCulture)
            $seedEnd = [datetime]::ParseExact($Date, 'yyyyMMdd', [Globalization.CultureInfo]::InvariantCulture)
            $script:PingAnStartCalendarMonth = [datetime]::new($seedStart.Year, $seedStart.Month, 1)
            $script:PingAnEndCalendarMonth = [datetime]::new($seedEnd.Year, $seedEnd.Month, 1)
        } catch { }
    }
    foreach ($code in $codes) {
        if ($null -ne $BridgeRoot) { Write-BridgeStatus $BridgeRoot 'processing' $Date '' }
        if ($verifiedByCode.ContainsKey($code)) {
            $existing = $verifiedByCode[$code]
            $exports += [pscustomobject]@{
                code = $code; status = 'already_exported'; path = $existing.path
                sha256 = $existing.sha256; rows = $existing.rows
            }
            continue
        }
        try {
            $exports += Invoke-PinganQfqExportForCode $code $Date
        } catch {
            # One stock without a usable K-line export window must not abort
            # the whole roster. Record the exact failure and continue.
            if ($_.Exception.Data.Contains('PinganCompletionDialogOpen') -or
                $_.Exception.Data.Contains('PinganStockCodeMismatch') -or
                $_.Exception.Message -match '导出完成提示未关闭|导出身份不匹配') { throw }
            $exportFailures += [pscustomobject]@{
                code = $code
                status = 'error'
                error = $_.Exception.Message
            }
        }
    }
    if ($PrepareOnly) {
        return [pscustomobject]@{
            status = if ($exportFailures.Count -gt 0) { 'partial_prepared' } else { 'prepared' }
            trade_date = $Date; requested_codes = $codes
            exports = $exports; export_failures = $exportFailures
            staging = @{ status = 'not_run'; reason = 'prepare_only_does_not_stage_existing_exports' }
            source_files_retained = $true
        }
    }
    $stage = Stage-PinganQfqExports $Date $false
    if ($exportFailures.Count -gt 0) {
        $stagedCodes = @($stage.files | ForEach-Object { $_.code } | Where-Object { $_ })
        $status = if ($stage.status -eq 'conflict') { 'conflict' }
            elseif ($stagedCodes.Count -gt 0) { 'partial' }
            else { 'error' }
        return [pscustomobject]@{
            status = $status; trade_date = $Date; requested_codes = $codes
            exports = $exports; export_failures = $exportFailures
            staging = $stage; source_files_retained = $true
        }
    }
    return [pscustomobject]@{
        status = $stage.status; trade_date = $Date; requested_codes = $codes
        exports = $exports; staging = $stage; source_files_retained = $true
    }
}

function Write-Result([IO.DirectoryInfo]$Root, [string]$Date, $Result) {
    $resultDir = Join-Path $Root.FullName 'results'
    New-Item -ItemType Directory -Force -Path $resultDir | Out-Null
    $path = Join-Path $resultDir ("$Date.json")
    $Result | ConvertTo-Json -Depth 12 | Set-Content -LiteralPath $path -Encoding UTF8
    return $path
}

if ($Watch) {
    $root = Get-RequestRoot
    New-Item -ItemType Directory -Force -Path $root.FullName | Out-Null
    $lastTradeDate = ''
    $lastError = ''
    $nextWindowCheck = @{}
    while ($true) {
        Write-BridgeStatus $root 'idle' $lastTradeDate $lastError
        $requests = @(Get-ChildItem -LiteralPath $root.FullName -Filter '*.json' -File -ErrorAction SilentlyContinue |
            Where-Object { $_.BaseName -match '^\d{8}$' })
        foreach ($request in $requests) {
            $retryAt = $nextWindowCheck[$request.FullName]
            if ($retryAt -and [DateTimeOffset]::UtcNow -lt $retryAt) { continue }
            $nextWindowCheck.Remove($request.FullName)
            $date = $request.BaseName
            $keepRequest = $false
            $lastError = ''
            try {
                $payload = Get-Content -Raw -LiteralPath $request.FullName | ConvertFrom-Json
                $date = ([string]$payload.trade_date).Replace('-', '')
                if ($date -notmatch '^\d{8}$') { throw "请求交易日无效：$date" }
                $codes = @($payload.stock_codes)
                Write-BridgeStatus $root 'processing' $date ''
                $result = Process-TradeDate $date ([bool]$DryRun) $codes $root
                if ($result.status -eq 'missing_qfq_export') {
                    $result.status = 'waiting_for_qfq_export'
                    $keepRequest = -not [bool]$DryRun
                }
                if ($result.status -in @('partial', 'error', 'conflict', 'rejected')) {
                    $failedCodes = @($result.export_failures | ForEach-Object { $_.code }) -join ', '
                    if (-not $failedCodes) { $failedCodes = [string]$result.reason }
                    $lastError = "导出结果 $($result.status)：$failedCodes"
                }
            } catch {
                $lastError = $_.Exception.Message
                if ($_.Exception.Data.Contains('PinganWindowCount')) {
                    $keepRequest = -not [bool]$DryRun
                    $nextWindowCheck[$request.FullName] = [DateTimeOffset]::UtcNow.AddSeconds(30)
                    $result = [pscustomobject]@{ status = 'waiting_for_pingan_window'; trade_date = $date
                        window_count = $_.Exception.Data['PinganWindowCount']; error = $lastError }
                } elseif ($_.Exception.Data.Contains('PinganCompletionDialogOpen') -or
                    $_.Exception.Message -match '导出完成提示未关闭') {
                    $keepRequest = -not [bool]$DryRun
                    $nextWindowCheck[$request.FullName] = [DateTimeOffset]::UtcNow.AddSeconds(30)
                    $result = [pscustomobject]@{ status = 'waiting_for_completion_dialog'; trade_date = $date; error = $lastError }
                } elseif ($_.Exception.Data.Contains('PinganStockCodeMismatch') -or
                    $_.Exception.Message -match '导出身份不匹配') {
                    $keepRequest = -not [bool]$DryRun
                    $nextWindowCheck[$request.FullName] = [DateTimeOffset]::UtcNow.AddSeconds(30)
                    $result = [pscustomobject]@{ status = 'waiting_for_stock_identity'; trade_date = $date; error = $lastError
                        requested_code = $_.Exception.Data['PinganRequestedCode']; exported_code = $_.Exception.Data['PinganExportedCode'] }
                } else {
                    $result = [pscustomobject]@{ status = 'error'; trade_date = $date; error = $lastError }
                }
            }
            $lastTradeDate = $date
            Write-Result $root $date $result | Out-Null
            if (-not $keepRequest) { Remove-Item -LiteralPath $request.FullName -Force }
            Write-BridgeStatus $root 'idle' $lastTradeDate $lastError
        }
        if ($Once) { break }
        Start-Sleep -Seconds 3
    }
}
if ($Watch -and $Once) { exit 0 }

if (-not $TradeDate) { throw '必须提供 -TradeDate YYYYMMDD，或使用 -Watch' }
$result = Process-TradeDate $TradeDate ([bool]$DryRun) $StockCodes
$result | ConvertTo-Json -Depth 12
if ($result.status -in @('error', 'missing_export', 'missing_qfq_export', 'conflict')) { exit 2 }
if ($result.status -eq 'partial') { exit 3 }
exit 0

