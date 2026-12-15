$ErrorActionPreference = 'SilentlyContinue'
$dest = $PSScriptRoot
$appName = 'BH4GKQ 同声传译'
$exe = Join-Path $dest 'BH4GKQ.exe'
if (-not (Test-Path $exe)) { Write-Host 'missing BH4GKQ.exe'; Start-Sleep 6; exit 1 }
Get-Process BH4GKQ, llama-server -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Milliseconds 800
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'
foreach ($dir in @($desktop, $startMenu)) {
    $lnk = Join-Path $dir ($appName + '.lnk')
    $sc = $ws.CreateShortcut($lnk)
    $sc.TargetPath = $exe
    $sc.WorkingDirectory = $dest
    $sc.IconLocation = $exe + ',0'
    $sc.Description = 'BH4GKQ - 本地同声传译（Hy-MT3 + SenseVoice，全离线）'
    $sc.Save()
}
$key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BH4GKQ'
Remove-Item $key -Recurse -Force -ErrorAction SilentlyContinue
New-Item -Path $key -Force | Out-Null
$sum = [int64]0
Get-ChildItem $dest -Recurse -File -Force | ForEach-Object { $sum += $_.Length }
$sizeKb = [int]($sum / 1024)
$uninst = 'cmd /c "' + (Join-Path $dest '卸载.bat') + '"'
Set-ItemProperty $key DisplayName $appName
Set-ItemProperty $key DisplayVersion '1.0'
Set-ItemProperty $key Publisher 'BH4GKQ'
Set-ItemProperty $key DisplayIcon ($exe + ',0')
Set-ItemProperty $key InstallLocation $dest
Set-ItemProperty $key EstimatedSize $sizeKb -Type DWord
Set-ItemProperty $key UninstallString $uninst
Set-ItemProperty $key NoModify 1 -Type DWord
Set-ItemProperty $key NoRepair 1 -Type DWord
Set-ItemProperty $key Comments '本地同声传译字幕工具，模型与推理引擎全部内置'
Write-Host ('installed: ' + $dest + '  ' + [math]::Round($sum/1GB,2) + ' GB')
Start-Process $exe