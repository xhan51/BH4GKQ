$ErrorActionPreference = 'Continue'
$here = $PSScriptRoot
$appName = 'BH4GKQ 同声传译'
Write-Host "正在卸载 $appName ..." -ForegroundColor Cyan
Get-Process BH4GKQ, llama-server -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 1
Remove-Item (Join-Path ([Environment]::GetFolderPath('Desktop')) ($appName + '.lnk')) -Force -ErrorAction SilentlyContinue
Remove-Item (Join-Path (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs') ($appName + '.lnk')) -Force -ErrorAction SilentlyContinue
Remove-Item 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\BH4GKQ' -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "已删除快捷方式和卸载登记，正在删除程序文件（含模型，约 3.7 GB）..." -ForegroundColor Yellow
$leaf = Split-Path $here -Leaf
if ($leaf -eq 'BH4GKQ') {
    $cmd = 'timeout /t 2 >nul & rd /s /q "' + $here + '"'
    Start-Process -WindowStyle Hidden -FilePath 'cmd.exe' -ArgumentList '/c', $cmd
} else {
    Write-Host "程序文件保留在: $here （绿色版直接删文件夹即可）" -ForegroundColor DarkGray
}
Write-Host "卸载完成。" -ForegroundColor Green