# Screenshot of the MediaMind window without bringing it to the front: Windows renders the window's
# own content (PrintWindow with PW_RENDERFULLCONTENT), so it works while the window sits behind other
# windows and the person keeps working. It does not work while the window is minimized.
#
#   powershell -ExecutionPolicy Bypass -File scripts\app-shot.ps1 -Out test\_shots\page.png
#
# Privacy guard: it refuses unless the selected tab shows a folder under the repository's test\
# folder (personal media must never be captured). -Require narrows that to a tab name.

param(
    [Parameter(Mandatory = $true)][string]$Out,
    [string]$Require = ""
)

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes, System.Drawing
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class MmShot {
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdc, uint flags);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hwnd, out RECT r);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hwnd);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
}
"@

$proc = Get-Process Files -ErrorAction SilentlyContinue | Where-Object MainWindowHandle -ne 0 | Select-Object -First 1
if (-not $proc) { throw "MediaMind is not open." }
$hwnd = $proc.MainWindowHandle
if ([MmShot]::IsIconic($hwnd)) { throw "The window is minimized; Windows cannot render it. Restore it (it may stay behind other windows)." }

$A = [System.Windows.Automation.AutomationElement]; $T = [System.Windows.Automation.TreeScope]
$window = $A::FromHandle($hwnd)
$tabs = $window.FindAll($T::Descendants, (New-Object System.Windows.Automation.PropertyCondition($A::ControlTypeProperty, [System.Windows.Automation.ControlType]::TabItem)))
$selected = ($tabs | Where-Object { $_.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern).Current.IsSelected } | Select-Object -First 1).Current.Name
$testRoot = Join-Path (Split-Path $PSScriptRoot -Parent) "test"
$testFolders = Get-ChildItem $testRoot -Directory | ForEach-Object Name
$onTest = $testFolders | Where-Object { $selected -match [regex]::Escape($_) + '$' }
if (-not $onTest -or ($Require -and $selected -notmatch [regex]::Escape($Require))) {
    throw "Refused: the selected tab is not a test folder. Open a test\ folder's tab first."
}

$rect = New-Object MmShot+RECT
[void][MmShot]::GetWindowRect($hwnd, [ref]$rect)
$bmp = New-Object System.Drawing.Bitmap(($rect.Right - $rect.Left), ($rect.Bottom - $rect.Top))
$g = [System.Drawing.Graphics]::FromImage($bmp)
$hdc = $g.GetHdc()
$ok = [MmShot]::PrintWindow($hwnd, $hdc, 2)
$g.ReleaseHdc($hdc); $g.Dispose()
if (-not $ok) { $bmp.Dispose(); throw "Windows could not render the window." }
New-Item -ItemType Directory -Force (Split-Path $Out -Parent) | Out-Null
$bmp.Save($Out, [System.Drawing.Imaging.ImageFormat]::Png); $bmp.Dispose()
"Saved $Out (tab: $selected)"
