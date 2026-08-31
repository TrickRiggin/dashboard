$ErrorActionPreference = "Stop"

$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$serverPath = Join-Path $scriptDir "server.py"
$configPath = Join-Path $scriptDir "config.json"
if (Test-Path -LiteralPath $configPath) {
    $config = Get-Content -LiteralPath $configPath -Raw | ConvertFrom-Json
    $hostName = $config.server.host
    $port = [int]$config.server.port
} else {
    $hostName = "127.0.0.1"
    $port = 44771
}
$url = "http://${hostName}:$port/"

# Resolve a real Python install. The bare "python" command can resolve to the
# Microsoft Store stub (which just opens the Store), so prefer known install
# locations and only fall back to whatever is on PATH.
$python = @(
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
    "C:\Program Files\Python312\python.exe",
    "C:\Program Files\Python311\python.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $python) { $python = "python" }

# ---------------------------------------------------------------------------
# 1. Dashboard server (Python, port 44771) — restart fresh, hidden console
# ---------------------------------------------------------------------------
$existing = Get-NetTCPConnection -LocalAddress $hostName -LocalPort $port -State Listen -ErrorAction SilentlyContinue
if ($existing) {
    $existing | ForEach-Object {
        $ownerPid = $_.OwningProcess
        $owner = Get-CimInstance Win32_Process -Filter "ProcessId = $ownerPid" -ErrorAction SilentlyContinue
        if ($owner.CommandLine -and $owner.CommandLine.IndexOf($serverPath, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) {
            Stop-Process -Id $ownerPid -Force -ErrorAction Stop
        } else {
            throw "Port $port is already owned by another process (PID $ownerPid). Refusing to kill it."
        }
    }
    Start-Sleep -Milliseconds 400
}
Start-Process -FilePath $python -ArgumentList "`"$serverPath`"" -WindowStyle Hidden

# ---------------------------------------------------------------------------
# 2. LibreHardwareMonitor (web feed on :8085 → CPU temp). Needs elevation to
#    read sensors, so this pops a UAC prompt. Only launch if not already
#    running; if the prompt is dismissed, the dashboard still works (the
#    server falls back to WMI for CPU temp).
# ---------------------------------------------------------------------------
$lhmRunning = Get-Process -Name "LibreHardwareMonitor" -ErrorAction SilentlyContinue
if (-not $lhmRunning) {
    $lhmCandidates = @(
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links\LibreHardwareMonitor.exe"),
        (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Packages\LibreHardwareMonitor.LibreHardwareMonitor_Microsoft.Winget.Source_8wekyb3d8bbwe\LibreHardwareMonitor.exe"),
        (Join-Path $env:ProgramFiles "LibreHardwareMonitor\LibreHardwareMonitor.exe")
    )
    $lhm = $lhmCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($lhm) {
        try {
            Start-Process -FilePath $lhm -Verb RunAs -ErrorAction Stop
        } catch {
            # UAC dismissed or elevation failed — keep going, temps use WMI fallback.
        }
    }
}

# ---------------------------------------------------------------------------
# 3. Wait for the dashboard server, then open it in a windowed Edge --app
#    window on the XENEON. Windowed (NOT kiosk) on purpose: the taskbar stays
#    visible, you can move the window, and Ctrl+R refreshes. Positioned and
#    sized to the XENEON so it fills that monitor without locking you out.
#    Falls back to Chrome --app if Edge is missing, so it always opens.
# ---------------------------------------------------------------------------
Start-Sleep -Milliseconds 900
if (-not (Get-NetTCPConnection -LocalAddress $hostName -LocalPort $port -State Listen -ErrorAction SilentlyContinue)) {
    Write-Error "Dashboard server failed to start on ${url}"
    exit 1
}

# Locate the XENEON monitor (2560x720) so the dashboard opens THERE instead of
# the primary display. Detected by size so it survives display rearrangement.
Add-Type -AssemblyName System.Windows.Forms
$xeneon = [System.Windows.Forms.Screen]::AllScreens |
    Where-Object { $_.Bounds.Width -eq 2560 -and $_.Bounds.Height -eq 720 } |
    Select-Object -First 1

$positionArgs = @()
if ($xeneon) {
    $positionArgs = @(
        "--window-position=$($xeneon.Bounds.X),$($xeneon.Bounds.Y)",
        "--window-size=$($xeneon.Bounds.Width),$($xeneon.Bounds.Height)"
    )
}

$edge = @(
    (Join-Path $env:ProgramFiles "Microsoft\Edge\Application\msedge.exe"),
    (Join-Path ${env:ProgramFiles(x86)} "Microsoft\Edge\Application\msedge.exe"),
    "msedge.exe"
) | Where-Object { $_ -eq "msedge.exe" -or (Test-Path $_) } | Select-Object -First 1

if ($edge) {
    $edgeArgs = @("--app=$url", "--new-window") + $positionArgs
    Start-Process -FilePath $edge -ArgumentList $edgeArgs
} else {
    $chrome = @(
        (Join-Path $env:ProgramFiles "Google\Chrome\Application\chrome.exe"),
        (Join-Path ${env:ProgramFiles(x86)} "Google\Chrome\Application\chrome.exe"),
        (Join-Path $env:LOCALAPPDATA "Google\Chrome\Application\chrome.exe")
    ) | Where-Object { Test-Path $_ } | Select-Object -First 1
    $chromeArgs = @("--app=$url", "--new-window") + $positionArgs
    Start-Process -FilePath $chrome -ArgumentList $chromeArgs
}

# ---------------------------------------------------------------------------
# 4. Chromium ignores --window-position when a browser process is already
#    running (the new app window gets adopted by the existing process), so
#    the dashboard can land on the wrong monitor. Enforce placement with
#    Win32: find the window by title and move it onto the XENEON, adjusting
#    for the invisible resize borders so the content fills the screen edge
#    to edge. Retries briefly while the window is still spawning.
# ---------------------------------------------------------------------------
if ($xeneon) {
    Add-Type @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class DashboardWindow {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int L, T, R, B; }
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumWindowsProc cb, IntPtr lParam);
    [DllImport("user32.dll")] static extern int GetWindowText(IntPtr h, StringBuilder text, int count);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr h, out RECT r);
    [DllImport("user32.dll")] static extern bool MoveWindow(IntPtr h, int x, int y, int w, int hgt, bool repaint);
    [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr h, int attr, out RECT r, int size);
    delegate bool EnumWindowsProc(IntPtr h, IntPtr lParam);

    static IntPtr Find(string title) {
        IntPtr found = IntPtr.Zero;
        EnumWindows((h, l) => {
            if (!IsWindowVisible(h)) return true;
            var sb = new StringBuilder(256);
            GetWindowText(h, sb, 256);
            if (sb.ToString() == title) { found = h; return false; }
            return true;
        }, IntPtr.Zero);
        return found;
    }

    public static bool Place(string title, int x, int y, int w, int h) {
        IntPtr hwnd = Find(title);
        if (hwnd == IntPtr.Zero) return false;
        MoveWindow(hwnd, x, y, w, h, true);
        // The window rect includes invisible resize borders; the DWM frame is
        // what the eye sees. Measure the difference and re-place so the
        // visible frame lands exactly on the target bounds.
        RECT win; RECT frame;
        if (GetWindowRect(hwnd, out win) &&
            DwmGetWindowAttribute(hwnd, 9 /*DWMWA_EXTENDED_FRAME_BOUNDS*/, out frame, Marshal.SizeOf(typeof(RECT))) == 0) {
            int leftInset = frame.L - win.L;
            int topInset = frame.T - win.T;
            int rightInset = win.R - frame.R;
            int bottomInset = win.B - frame.B;
            MoveWindow(hwnd, x - leftInset, y - topInset, w + leftInset + rightInset, h + topInset + bottomInset, true);
        }
        return true;
    }
}
"@
    $deadline = (Get-Date).AddSeconds(15)
    while ((Get-Date) -lt $deadline) {
        if ([DashboardWindow]::Place("XENEON Dashboard", $xeneon.Bounds.X, $xeneon.Bounds.Y, $xeneon.Bounds.Width, $xeneon.Bounds.Height)) {
            break
        }
        Start-Sleep -Milliseconds 500
    }
}
