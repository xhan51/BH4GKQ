param(
    [string]$Source = $PSScriptRoot,
    [string]$Dest = (Join-Path $env:LOCALAPPDATA 'BH4GKQ'),
    [switch]$Silent
)
$ErrorActionPreference = 'Stop'
$appName = 'BH4GKQ 同声传译'

Write-Host ""
Write-Host "==================================================" -ForegroundColor Cyan
Write-Host "  $appName  安装程序" -ForegroundColor Cyan
Write-Host "  源目录: $Source"
Write-Host "  安装到: $Dest"
Write-Host "  约 3.7 GB，请保持窗口打开，几分钟后完成。" -ForegroundColor Yellow
Write-Host "==================================================" -ForegroundColor Cyan

if (-not (Test-Path (Join-Path $Source 'BH4GKQ.exe'))) {
    throw "源目录里没有 BH4GKQ.exe，请把整个文件夹一起复制后再安装。"
}

Get-Process BH4GKQ, llama-server -ErrorAction SilentlyContinue | Stop-Process -Force
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$rc = @($Source, $Dest, '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP')
& robocopy @rc | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "复制失败（robocopy 返回 $LASTEXITCODE）。检查磁盘空间，或先关掉杀毒软件实时扫描。"
}

$ws = New-Object -ComObject WScript.Shell
$exe = Join-Path $Dest 'BH4GKQ.exe'
$desktop = [Environment]::GetFolderPath('Desktop')
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
foreach ($dir in @($desktop, $startMenu)) {
    $lnk = Join-Path $dir ($appName + '.lnk')
    $sc = $ws.CreateShortcut($lnk)
    $sc.TargetPath = $exe
    $sc.WorkingDirectory = $Dest
    $sc.IconLocation = $exe + ',0'
    $sc.Description = '本地同声传译：Hy-MT3 翻译 + SenseVoice 识别，全部离线'
    $sc.Save()
}

$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BH4GKQ'
Remove-Item $key -Recurse -Force -ErrorAction SilentlyContinue
New-Item -Path $key -Force | Out-Null
$sum = (Get-ChildItem $Dest -Recurse -File -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
$sizeKb = [int]($sum / 1KB)
$uninst = 'cmd /c "' + (Join-Path $Dest '卸载.bat') + '"'
Set-ItemProperty $key DisplayName $appName
Set-ItemProperty $key DisplayVersion '1.0'
Set-ItemProperty $key Publisher '本地离线运行'
Set-ItemProperty $key DisplayIcon ($exe + ',0')
Set-ItemProperty $key InstallLocation $Dest
Set-ItemProperty $key EstimatedSize $sizeKb -Type DWord
Set-ItemProperty $key UninstallString $uninst
Set-ItemProperty $key NoModify 1 -Type DWord
Set-ItemProperty $key NoRepair 1 -Type DWord
Set-ItemProperty $key Comments '同声传译字幕工具，模型与推理引擎全部内置'

Write-Host ""
Write-Host "  安装完成：桌面和开始菜单都有快捷方式了。" -ForegroundColor Green
Write-Host "  程序目录: $Dest"
if (-not $Silent) {
    Start-Sleep -Seconds 1
    Start-Process $exe
}