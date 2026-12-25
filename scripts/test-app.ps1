# Registers the current dev build as a second app, "MediaMind (test)", for automated checks. It runs
# beside "Files - Dev" and keeps its data in %USERPROFILE%\MediaMind-Test\data, never in
# %APPDATA%\MediaMind. The build's files are linked, not copied. Run after a build; delete the
# MediaMind-Test folder and the package when the app is finished.
#
#   powershell -ExecutionPolicy Bypass -File scripts\test-app.ps1
#
# -Name People makes a third app, "MediaMindTestPeople", with its data in MediaMind-TestPeople and a copy
# of this checkout's engine: for a session in its own worktree, beside another one's test app.
param([ValidatePattern('^[A-Za-z0-9]*$')][string]$Name = "")
$ErrorActionPreference = "Stop"
$repo = Split-Path $PSScriptRoot -Parent
$build = Join-Path $repo "winui-frontend\Files\src\Files.App\bin\x64\Debug\net10.0-windows10.0.26100.0\win-x64"
# A new folder every time: files of the last one can't be removed while "Files - Dev" runs from the same links.
$home_ = Join-Path $env:USERPROFILE "MediaMind-Test$Name"
$app = Join-Path $home_ ("app-" + (Get-Date -Format "yyyyMMddHHmmss"))

$running = @(Get-Process Files -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$home_\app*" } | ForEach-Object { $_.Id })
# Its engine outlives it and would keep the test index open.
$python = @(Get-CimInstance Win32_Process -Filter "Name='python.exe'")
while ($more = @($python | Where-Object { $running -contains $_.ParentProcessId -and $running -notcontains $_.ProcessId } | ForEach-Object { $_.ProcessId })) { $running += $more }
if ($running) {
    Stop-Process -Id $running -Force -Confirm:$false -ErrorAction SilentlyContinue
    Wait-Process -Id $running -Timeout 20 -ErrorAction SilentlyContinue
}
foreach ($file in Get-ChildItem -LiteralPath $build -Recurse -File) {
    $to = Join-Path $app $file.FullName.Substring($build.Length + 1)
    New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null
    if ($file.Name -eq "AppxManifest.xml") { continue }
    # The running app keeps resources.pri mapped, and through a link that would block the next build.
    if ($file.Extension -eq ".pri") { Copy-Item -LiteralPath $file.FullName -Destination $to; continue }
    New-Item -ItemType HardLink -Path $to -Target $file.FullName | Out-Null
}

$now = Get-Date
$version = "1.{0}.{1}.{2}" -f (($now.Year - 2000) * 12 + $now.Month), ($now.Day * 24 + $now.Hour), ($now.Minute * 60 + $now.Second)
$xml = [IO.File]::ReadAllText((Join-Path $build "AppxManifest.xml"))
$xml = $xml -replace '(<Identity[^>]*?Name=")FilesDev(")', ('${1}MediaMindTest' + $Name + '${2}')
$xml = $xml -replace '(<Identity[^>]*?Version=")[0-9.]+(")', "`${1}$version`${2}"
$xml = $xml -replace '<DisplayName>[^<]*</DisplayName>', "<DisplayName>MediaMind (test$(" $Name".TrimEnd()))</DisplayName>"
$xml = $xml -replace '(<uap:VisualElements[^>]*?DisplayName=")[^"]*(")', ('${1}MediaMind (test' + " $Name".TrimEnd() + ')${2}')
$xml = $xml -replace 'Name="files-dev"', "Name=`"mediamind-test$($Name.ToLower())`""
$xml = $xml -replace 'Alias="files-dev.exe"', "Alias=`"mediamind-test$($Name.ToLower()).exe`""
$xml = $xml -replace '(<uap5:StartupTask[^>]*?Enabled=")true(")', '${1}false${2}'
if ($Name) {
    robocopy (Join-Path $repo "backend\src\mediamind") (Join-Path $app "engine-src\mediamind") /MIR /XD __pycache__ /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Copying the engine failed (robocopy exit $LASTEXITCODE)." }
}
$manifest = Join-Path $app "AppxManifest.xml"
[IO.File]::WriteAllText($manifest, $xml, (New-Object Text.UTF8Encoding($false)))
Add-AppxPackage -Register $manifest -ForceApplicationShutdown
Get-ChildItem -LiteralPath $home_ -Directory -Filter "app*" | Where-Object { $_.FullName -ne $app } |
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
"Registered MediaMindTest$Name $version"
