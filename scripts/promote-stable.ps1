# Copies the current dev build of MediaMind (the "Files - Dev" app) and the engine code into a
# separate app, "MediaMind (stable)", that keeps working unchanged while the dev build is rebuilt
# and its engine code is edited. Run it after a dev build you have checked.
#
#   powershell -ExecutionPolicy Bypass -File scripts\promote-stable.ps1
#
# Both apps share the same MediaMind data (libraries, people, scans in %APPDATA%\MediaMind), so
# run only one of them at a time. Each has its own window settings (tabs, pins, "don't ask").

param([string]$Target = (Join-Path $env:LOCALAPPDATA "MediaMind-Stable"))

$ErrorActionPreference = "Stop"
$repo = Split-Path $PSScriptRoot -Parent
$build = Join-Path $repo "winui-frontend\Files\src\Files.App\bin\x64\Debug\net10.0-windows10.0.26100.0\win-x64"
$app = Join-Path $Target "app"

if (-not (Test-Path (Join-Path $build "AppxManifest.xml"))) { throw "No dev build at $build. Build the app first." }
if (Get-Process Files -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$app*" }) {
    throw "MediaMind (stable) is running. Close it, then run this again."
}

Write-Host "Copying the app build to $app ..."
robocopy $build $app /MIR /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "Copying the app failed (robocopy exit $LASTEXITCODE)." }

Write-Host "Copying a snapshot of the engine code ..."
robocopy (Join-Path $repo "backend\src\mediamind") (Join-Path $app "engine-src\mediamind") /MIR /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "Copying the engine failed (robocopy exit $LASTEXITCODE)." }

# Its own package identity, link protocol and command alias, so Windows treats it as another app.
# The version grows with every promotion: Windows refuses to re-register a development package
# at the same version (0x80073CFB).
$now = Get-Date
$version = "1.{0}.{1}.{2}" -f (($now.Year - 2000) * 12 + $now.Month), ($now.Day * 24 + $now.Hour), ($now.Minute * 60 + $now.Second)
$manifest = Join-Path $app "AppxManifest.xml"
$xml = [IO.File]::ReadAllText($manifest)
$xml = $xml -replace '(<Identity[^>]*?Name=")FilesDev(")', '${1}MediaMindStable${2}'
$xml = $xml -replace '(<Identity[^>]*?Version=")[0-9.]+(")', "`${1}$version`${2}"
$xml = $xml -replace '<DisplayName>[^<]*</DisplayName>', '<DisplayName>MediaMind (stable)</DisplayName>'
$xml = $xml -replace '(<uap:VisualElements[^>]*?DisplayName=")[^"]*(")', '${1}MediaMind (stable)${2}'
$xml = $xml -replace 'Name="files-dev"', 'Name="mediamind-stable"'
$xml = $xml -replace 'Alias="files-dev.exe"', 'Alias="mediamind-stable.exe"'
$xml = $xml -replace '(<uap5:StartupTask[^>]*?Enabled=")true(")', '${1}false${2}'
[IO.File]::WriteAllText($manifest, $xml, (New-Object Text.UTF8Encoding($false)))

Write-Host "Registering MediaMind (stable) $version ..."
Add-AppxPackage -Register $manifest -ForceApplicationShutdown
$pkg = Get-AppxPackage MediaMindStable
Write-Host "Done: $($pkg.Name) $($pkg.Version). Open it from the Start menu: MediaMind (stable)."
