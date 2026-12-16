# 读取 token，自动完成：fork EduWork -> 推送 feat/live-caption -> 开 Draft PR
param(
  [string]$TokenFile = 'D:\logs\pat.txt',
  [string]$Upstream = 'ECNU/EduWork',
  [string]$RepoDir = 'D:\EduWork-pr',
  [string]$Branch = 'feat/live-caption',
  [string]$Base = 'main'
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path $TokenFile)) { throw ('找不到 token 文件: ' + $TokenFile) }
$token = (Get-Content $TokenFile -Raw).Trim()
if (-not $token) { throw 'token 文件是空的' }
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$prBody = Get-Content (Join-Path $here 'PR.md') -Raw -Encoding UTF8
$h = @{ Authorization = ('token ' + $token); 'User-Agent' = 'bh4gkq-pr' }
$me = Invoke-RestMethod -Uri 'https://api.github.com/user' -Headers $h -TimeoutSec 30
$user = $me.login
Write-Host ('账号: ' + $user)
$name = $Upstream.Split('/')[1]
Write-Host '创建 fork ...'
try {
  $null = Invoke-RestMethod -Uri ('https://api.github.com/repos/' + $Upstream + '/forks') -Method Post -Headers ($h + @{ 'Content-Type' = 'application/json' }) -Body '{}' -TimeoutSec 60
} catch { Write-Host ('fork 已存在或跳过: ' + $_.Exception.Message) }
$forkReady = $false
for ($i = 0; $i -lt 30; $i++) {
  Start-Sleep -Seconds 3
  try { $f = Invoke-RestMethod -Uri ('https://api.github.com/repos/' + $user + '/' + $name) -Headers $h -TimeoutSec 20; $forkReady = $true; break } catch { }
}
if (-not $forkReady) { throw 'fork 还没准备好，稍后重试' }
Write-Host ('fork: ' + $user + '/' + $name)
git -C $RepoDir remote remove fork 2>$null | Out-Null
git -C $RepoDir remote add fork ('https://github.com/' + $user + '/' + $name + '.git')
# 用凭据管理器存 token（不写进 remote URL）
$cred = @('protocol=https', 'host=github.com', 'username=x-access-token', ('password=' + $token), '') -join "`n"
$cred | git credential approve
$env:GIT_TERMINAL_PROMPT = '0'
git -C $RepoDir push fork $Branch 2>&1 | ForEach-Object { $_ }
Write-Host '推送完成'
$json = @{
  title = 'docs: 同声传译字幕提案';
  head = ($user + ':' + $Branch);
  base = $Base;
  body = $prBody;
  draft = $true
} | ConvertTo-Json -Depth 4
$bytes = [Text.Encoding]::UTF8.GetBytes($json)
$pr = Invoke-RestMethod -Uri ('https://api.github.com/repos/' + $Upstream + '/pulls') -Method Post -Headers ($h + @{ 'Content-Type' = 'application/json; charset=utf-8' }) -Body $bytes -TimeoutSec 60
Write-Host ('PR: ' + $pr.html_url)