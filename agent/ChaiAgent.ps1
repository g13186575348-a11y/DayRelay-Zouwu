# ChaiAgent: resident fast-control agent for the user's Windows desktop session.
# Listens on loopback only (127.0.0.1:28765). Reached from Muse via an SSH tunnel.
# Every request must carry the token from token.txt in this folder.
# Remove: stop the ChaiAgent scheduled task and delete this folder.
$ErrorActionPreference = 'Continue'
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$tokenFile = Join-Path $dir 'token.txt'
$logFile = Join-Path $dir 'agent.log'
$script:Token = ''
if (Test-Path $tokenFile) { $script:Token = (Get-Content $tokenFile -Raw).Trim() }

function Log($m) {
  try { Add-Content -Path $logFile -Value ("{0} {1}" -f (Get-Date -Format 'HH:mm:ss'), $m) } catch {}
}

Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public class Win32 {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, IntPtr extra);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern int GetWindowTextLength(IntPtr h);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr p);
  public delegate bool EnumProc(IntPtr h, IntPtr p);
  public struct RECT { public int Left, Top, Right, Bottom; }
  public static string Title(IntPtr h) {
    int n = GetWindowTextLength(h); if (n <= 0) return "";
    var sb = new StringBuilder(n + 1); GetWindowText(h, sb, sb.Capacity); return sb.ToString();
  }
}
"@
[Win32]::SetProcessDPIAware() | Out-Null

function Get-WindowsList {
  $list = New-Object System.Collections.ArrayList
  $cb = [Win32+EnumProc]{
    param($h, $p)
    if ([Win32]::IsWindowVisible($h)) {
      $t = [Win32]::Title($h)
      if ($t.Length -gt 0) {
        $pidv = 0; [Win32]::GetWindowThreadProcessId($h, [ref]$pidv) | Out-Null
        $r = New-Object Win32+RECT; [Win32]::GetWindowRect($h, [ref]$r) | Out-Null
        $proc = ''
        try { $proc = (Get-Process -Id $pidv -ErrorAction Stop).ProcessName } catch {}
        [void]$list.Add(@{ hwnd = [int64]$h; title = $t; process = $proc; pid = [int]$pidv;
          x = $r.Left; y = $r.Top; w = ($r.Right - $r.Left); h = ($r.Bottom - $r.Top) })
      }
    }
    return $true
  }
  [Win32]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null
  return $list
}

function Get-ShotBase64($x, $y, $w, $h, $scale, $quality) {
  $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
  if ($null -eq $x) { $x = $bounds.X; $y = $bounds.Y; $w = $bounds.Width; $h = $bounds.Height }
  $bmp = New-Object System.Drawing.Bitmap($w, $h)
  $g = [System.Drawing.Graphics]::FromImage($bmp)
  $g.CopyFromScreen($x, $y, 0, 0, (New-Object System.Drawing.Size($w, $h)))
  $g.Dispose()
  if ($scale -and $scale -ne 1.0) {
    $nw = [int]($w * $scale); $nh = [int]($h * $scale)
    $small = New-Object System.Drawing.Bitmap($nw, $nh)
    $g2 = [System.Drawing.Graphics]::FromImage($small)
    $g2.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
    $g2.DrawImage($bmp, 0, 0, $nw, $nh); $g2.Dispose(); $bmp.Dispose(); $bmp = $small
  }
  $ms = New-Object System.IO.MemoryStream
  $codec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq 'image/jpeg' }
  $ep = New-Object System.Drawing.Imaging.EncoderParameters(1)
  $ep.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, [int64]$quality)
  $bmp.Save($ms, $codec, $ep); $bmp.Dispose()
  $b64 = [Convert]::ToBase64String($ms.ToArray()); $ms.Dispose()
  return $b64
}

function Do-Click($x, $y, $button, $double) {
  [Win32]::SetCursorPos([int]$x, [int]$y) | Out-Null
  Start-Sleep -Milliseconds 40
  $down = 0x0002; $up = 0x0004
  if ($button -eq 'right') { $down = 0x0008; $up = 0x0010 }
  [Win32]::mouse_event($down, 0, 0, 0, [IntPtr]::Zero)
  Start-Sleep -Milliseconds 30
  [Win32]::mouse_event($up, 0, 0, 0, [IntPtr]::Zero)
  if ($double) {
    Start-Sleep -Milliseconds 60
    [Win32]::mouse_event($down, 0, 0, 0, [IntPtr]::Zero); Start-Sleep -Milliseconds 30
    [Win32]::mouse_event($up, 0, 0, 0, [IntPtr]::Zero)
  }
}

Add-Type @"
using System;
using System.Runtime.InteropServices;
public class Input32 {
  [StructLayout(LayoutKind.Sequential)] public struct KEYBDINPUT { public ushort wVk; public ushort wScan; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT { public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo; }
  [StructLayout(LayoutKind.Explicit)] public struct INPUT { [FieldOffset(0)] public uint type; [FieldOffset(8)] public KEYBDINPUT ki; [FieldOffset(8)] public MOUSEINPUT mi; }
  [DllImport("user32.dll")] public static extern uint SendInput(uint n, ref INPUT p, int size);
  public static void TypeUnicode(string text) {
    int sz = Marshal.SizeOf(typeof(INPUT));
    foreach (char c in text) {
      INPUT i = new INPUT(); i.type = 1; i.ki.wVk = 0; i.ki.wScan = (ushort)c; i.ki.dwFlags = 0x0004;
      SendInput(1, ref i, sz);
      i.ki.dwFlags = 0x0004 | 0x0002;
      SendInput(1, ref i, sz);
    }
  }
}
"@

function Do-Type($text, $mode) {
  if ($mode -eq 'clipboard') {
    Set-Clipboard -Value $text
    Start-Sleep -Milliseconds 60
    [System.Windows.Forms.SendKeys]::SendWait('^v')
  } else {
    # Default: SendInput unicode keystrokes. Never touches the clipboard,
    # so parallel work on the desktop cannot fight over it.
    [Input32]::TypeUnicode($text)
  }
}

function Get-UiaTree($hwnd, $max) {
  if (-not $max) { $max = 300 }
  $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwnd)
  if ($null -eq $root) { return @() }
  $cond = [System.Windows.Automation.Condition]::TrueCondition
  $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
  $out = New-Object System.Collections.ArrayList
  $i = 0
  foreach ($el in $all) {
    if ($i -ge $max) { break }
    try {
      $c = $el.Current
      $r = $c.BoundingRectangle
      [void]$out.Add(@{ name = $c.Name; type = $c.ControlType.ProgrammaticName; automationId = $c.AutomationId;
        className = $c.ClassName; enabled = $c.IsEnabled;
        x = [int]$r.X; y = [int]$r.Y; w = [int]$r.Width; h = [int]$r.Height })
      $i++
    } catch {}
  }
  return $out
}

function Invoke-Uia($hwnd, $name, $automationId, $value) {
  $root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$hwnd)
  if ($null -eq $root) { return 'no-root' }
  $cond = [System.Windows.Automation.Condition]::TrueCondition
  $all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
  foreach ($el in $all) {
    try {
      $c = $el.Current
      $match = $false
      if ($automationId -and $c.AutomationId -eq $automationId) { $match = $true }
      if ($name -and $c.Name -eq $name) { $match = $true }
      if (-not $match) { continue }
      if ($null -ne $value -and $value -ne '') {
        $vp = $null
        if ($el.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$vp)) {
          $vp.SetValue([string]$value); return 'value-set'
        }
      }
      $ip = $null
      if ($el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$ip)) {
        $ip.Invoke(); return 'invoked'
      }
      $sp = $null
      if ($el.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern, [ref]$sp)) {
        $sp.Select(); return 'selected'
      }
      $r = $c.BoundingRectangle
      Do-Click ([int]($r.X + $r.Width / 2)) ([int]($r.Y + $r.Height / 2)) 'left' $false
      return 'clicked-center'
    } catch {}
  }
  return 'not-found'
}


# --- Resident terminal: one long-lived shell process in the desktop session.
# State (cwd, variables, running programs) persists across requests.
$script:TermProc = $null
$script:TermLines = [System.Collections.ArrayList]::Synchronized((New-Object System.Collections.ArrayList))

function Term-State {
  $alive = $false; $pidv = 0
  if ($script:TermProc) { try { $alive = -not $script:TermProc.HasExited; $pidv = $script:TermProc.Id } catch {} }
  return @{ alive = $alive; pid = $pidv; lines = $script:TermLines.Count }
}

function Term-Open($shell) {
  $st = Term-State
  if ($st.alive) { return $st }
  $script:TermLines.Clear()
  $psi = New-Object System.Diagnostics.ProcessStartInfo
  if ($shell -eq 'cmd') { $psi.FileName = 'cmd.exe'; $psi.Arguments = '/K chcp 65001 >nul' }
  else { $psi.FileName = 'powershell.exe'; $psi.Arguments = '-NoProfile -NoLogo' }
  $psi.RedirectStandardInput = $true
  $psi.RedirectStandardOutput = $true
  $psi.RedirectStandardError = $true
  $psi.UseShellExecute = $false
  $psi.CreateNoWindow = $true
  try { $psi.StandardInputEncoding = [System.Text.Encoding]::UTF8 } catch {}
  $psi.StandardOutputEncoding = [System.Text.Encoding]::GetEncoding(936)
  $psi.StandardErrorEncoding = [System.Text.Encoding]::GetEncoding(936)
  $proc = New-Object System.Diagnostics.Process
  $proc.StartInfo = $psi
  $proc.EnableRaisingEvents = $true
  [void]$proc.Start()
  $script:TermProc = $proc
  $lines = $script:TermLines
  Register-ObjectEvent -InputObject $proc -EventName OutputDataReceived -SourceIdentifier ChaiTermOut -MessageData $lines -Action {
    if ($null -ne $EventArgs.Data) { [void]$Event.MessageData.Add($EventArgs.Data) }
  } | Out-Null
  Register-ObjectEvent -InputObject $proc -EventName ErrorDataReceived -SourceIdentifier ChaiTermErr -MessageData $lines -Action {
    if ($null -ne $EventArgs.Data) { [void]$Event.MessageData.Add('[err] ' + $EventArgs.Data) }
  } | Out-Null
  $proc.BeginOutputReadLine()
  $proc.BeginErrorReadLine()
  if ($shell -ne 'cmd') {
    $proc.StandardInput.WriteLine('function prompt { "" }')
    $proc.StandardInput.Flush()
  }
  Start-Sleep -Milliseconds 300
  return (Term-State)
}

function Term-Send($text) {
  $st = Term-State
  if (-not $st.alive) { [void](Term-Open 'powershell') }
  $script:TermProc.StandardInput.WriteLine($text)
  $script:TermProc.StandardInput.Flush()
  return (Term-State)
}

function Term-Read($from) {
  if ($null -eq $from) { $from = 0 }
  $from = [int]$from
  $total = $script:TermLines.Count
  $out = New-Object System.Collections.ArrayList
  for ($i = $from; $i -lt $total -and $out.Count -lt 500; $i++) { [void]$out.Add([string]$script:TermLines[$i]) }
  return @{ lines = @($out); from = $from; next = $total }
}

function Term-Run($cmd, $timeoutMs) {
  if (-not $timeoutMs) { $timeoutMs = 15000 }
  if ($timeoutMs -gt 60000) { $timeoutMs = 60000 }
  $st = Term-State
  if (-not $st.alive) { [void](Term-Open 'powershell') }
  $start = $script:TermLines.Count
  $marker = '__CHAI_DONE_' + [guid]::NewGuid().ToString('N').Substring(0,8) + '__'
  $sw = [System.Diagnostics.Stopwatch]::StartNew()
  $script:TermProc.StandardInput.WriteLine($cmd)
  $script:TermProc.StandardInput.WriteLine("echo $marker")
  $script:TermProc.StandardInput.Flush()
  $done = $false; $endIdx = -1
  while ($sw.ElapsedMilliseconds -lt $timeoutMs) {
    Start-Sleep -Milliseconds 50
    for ($i = $start; $i -lt $script:TermLines.Count; $i++) {
      if ([string]$script:TermLines[$i] -eq $marker) { $done = $true; $endIdx = $i; break }
    }
    if ($done) { break }
  }
  $sw.Stop()
  if (-not $done) { $endIdx = $script:TermLines.Count }
  $out = New-Object System.Collections.ArrayList
  for ($i = $start; $i -lt $endIdx; $i++) {
    $ln = [string]$script:TermLines[$i]
    $ln = $ln -replace '^PS>\s?', ''
    $ln = $ln -replace '^PS [A-Z]:\\[^>]*>\s?', ''
    if ($ln.Trim() -eq $cmd.Trim()) { continue }
    if ($ln -match '^echo __CHAI_DONE_') { continue }
    if ($ln.Trim() -eq '') { continue }
    [void]$out.Add($ln)
  }
  return @{ output = (@($out) -join "`n"); done = $done; elapsed_ms = [int]$sw.ElapsedMilliseconds; next = $script:TermLines.Count }
}

function Term-Close {
  if ($script:TermProc) {
    try { $script:TermProc.Kill() } catch {}
    $script:TermProc = $null
  }
  Unregister-Event -SourceIdentifier ChaiTermOut -ErrorAction SilentlyContinue
  Unregister-Event -SourceIdentifier ChaiTermErr -ErrorAction SilentlyContinue
  return @{ closed = $true }
}

function Run-Step($s) {
  $op = [string]$s.op
  switch ($op) {
    'ping' {
      $fg = [Win32]::GetForegroundWindow()
      return @{ ok = $true; foreground = [Win32]::Title($fg); time = (Get-Date -Format 'HH:mm:ss'); version = 2; term = (Term-State) }
    }
    'windows' { return @{ ok = $true; windows = @(Get-WindowsList) } }
    'shot' {
      $scale = 0.6; if ($s.scale) { $scale = [double]$s.scale }
      $q = 70; if ($s.quality) { $q = [int]$s.quality }
      $x = $null; $y = $null; $w = $null; $h = $null
      if ($s.hwnd) {
        $r = New-Object Win32+RECT; [Win32]::GetWindowRect([IntPtr][int64]$s.hwnd, [ref]$r) | Out-Null
        $x = $r.Left; $y = $r.Top; $w = $r.Right - $r.Left; $h = $r.Bottom - $r.Top
      } elseif ($null -ne $s.x) { $x = [int]$s.x; $y = [int]$s.y; $w = [int]$s.w; $h = [int]$s.h }
      $b64 = Get-ShotBase64 $x $y $w $h $scale $q
      return @{ ok = $true; shot = $b64; format = 'jpeg' }
    }
    'click' {
      if ($s.hwnd) { [Win32]::ShowWindow([IntPtr][int64]$s.hwnd, 9) | Out-Null; [Win32]::SetForegroundWindow([IntPtr][int64]$s.hwnd) | Out-Null; Start-Sleep -Milliseconds 120 }
      Do-Click $s.x $s.y ([string]$s.button) ([bool]$s.double)
      return @{ ok = $true }
    }
    'type' {
      if ($s.hwnd) { [Win32]::SetForegroundWindow([IntPtr][int64]$s.hwnd) | Out-Null; Start-Sleep -Milliseconds 120 }
      Do-Type ([string]$s.text) ([string]$s.mode)
      return @{ ok = $true }
    }
    'keys' { [System.Windows.Forms.SendKeys]::SendWait([string]$s.keys); return @{ ok = $true } }
    'uia' { return @{ ok = $true; elements = @(Get-UiaTree ([int64]$s.hwnd) $s.max) } }
    'uia_click' { return @{ ok = $true; result = (Invoke-Uia ([int64]$s.hwnd) ([string]$s.name) ([string]$s.automationId) $s.value) } }
    'launch' {
      if ($s.args) { Start-Process -FilePath ([string]$s.path) -ArgumentList ([string]$s.args) }
      else { Start-Process -FilePath ([string]$s.path) }
      return @{ ok = $true }
    }
    'focus' {
      [Win32]::ShowWindow([IntPtr][int64]$s.hwnd, 9) | Out-Null
      [Win32]::SetForegroundWindow([IntPtr][int64]$s.hwnd) | Out-Null
      return @{ ok = $true; foreground = [Win32]::Title([Win32]::GetForegroundWindow()) }
    }
    'ps' {
      $out = Invoke-Expression ([string]$s.script) 2>&1 | Out-String
      return @{ ok = $true; output = $out }
    }
    'wait' { Start-Sleep -Milliseconds ([int]$s.ms); return @{ ok = $true } }
    'term_open' { return @{ ok = $true; term = (Term-Open ([string]$s.shell)) } }
    'term_send' { return @{ ok = $true; term = (Term-Send ([string]$s.text)) } }
    'term_read' { $r = Term-Read $s.from; return @{ ok = $true; lines = $r.lines; from = $r.from; next = $r.next } }
    'term_run' { $r = Term-Run ([string]$s.cmd) $s.timeout_ms; return @{ ok = $true; output = $r.output; done = $r.done; elapsed_ms = $r.elapsed_ms; next = $r.next } }
    'term_state' { return @{ ok = $true; term = (Term-State) } }
    'term_close' { return @{ ok = $true; term = (Term-Close) } }
    default { return @{ ok = $false; error = "unknown op $op" } }
  }
}

$listener = New-Object System.Net.HttpListener
$listener.Prefixes.Add('http://127.0.0.1:28765/')
try { $listener.Start() } catch { Log ("bind failed: " + $_.Exception.Message); exit 1 }
Log 'ChaiAgent started on 28765'
while ($listener.IsListening) {
  try {
    $ctx = $listener.GetContext()
    $req = $ctx.Request; $res = $ctx.Response
    $body = ''
    if ($req.HasEntityBody) {
      $reader = New-Object System.IO.StreamReader($req.InputStream, [System.Text.Encoding]::UTF8)
      $body = $reader.ReadToEnd(); $reader.Close()
    }
    $tok = $req.Headers['X-Chai-Token']
    $result = $null
    if ($script:Token -ne '' -and $tok -ne $script:Token) {
      $result = @{ ok = $false; error = 'bad token' }
      $res.StatusCode = 401
    } else {
      $obj = $null
      if ($body.Trim().Length -gt 0) { $obj = $body | ConvertFrom-Json }
      if ($obj -and $obj.steps) {
        $results = New-Object System.Collections.ArrayList
        foreach ($st in $obj.steps) {
          try { [void]$results.Add((Run-Step $st)) } catch { [void]$results.Add(@{ ok = $false; error = $_.Exception.Message }) }
        }
        $result = @{ ok = $true; results = @($results) }
      } elseif ($obj) {
        try { $result = Run-Step $obj } catch { $result = @{ ok = $false; error = $_.Exception.Message } }
      } else {
        $result = Run-Step @{ op = 'ping' }
      }
    }
    $json = $result | ConvertTo-Json -Depth 8 -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    $res.ContentType = 'application/json; charset=utf-8'
    $res.ContentLength64 = $bytes.Length
    $res.OutputStream.Write($bytes, 0, $bytes.Length)
    $res.OutputStream.Close()
  } catch {
    Log ("loop error: " + $_.Exception.Message)
    Start-Sleep -Milliseconds 200
  }
}
