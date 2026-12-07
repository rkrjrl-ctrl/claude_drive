# 펀드 기준가 수집(이 PC에서): git pull --rebase → python scripts/fetch_fund_nav.py → data/fund_nav.csv만 커밋 → push
# 윈도우 작업 스케줄러 「펀드 기준가 수집」이 매일 18:30에 돌린다(Claude를 쓰지 않음). 기록: logs\local_fund_nav.log(깃에 안 올림)
# 금융투자협회가 깃허브 서버 접속을 끊어서(2026-11-27~) update-indicators.yml의 기준가 단계는 실패한다(continue-on-error라 다른 지표는 그대로).
# 이 저장소는 다른 자동 수집이 자주 올리므로 fund_nav.csv 하나만 커밋하고, 수집이 덧붙인 data/STATUS.md는 되돌린다.
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
New-Item -ItemType Directory -Force (Join-Path $root 'logs') | Out-Null
$log = Join-Path $root 'logs\local_fund_nav.log'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$OutputEncoding = [Text.Encoding]::UTF8
$env:PYTHONIOENCODING = 'utf-8'
function Write-Log($m) { Add-Content -Path $log -Encoding UTF8 -Value ("[{0}] {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) }
function Invoke-Logged($exe, [string[]]$a) {
  $out = & $exe @a 2>&1 | ForEach-Object { "$_" }
  if ($out) { Add-Content -Path $log -Encoding UTF8 -Value $out }
  return $LASTEXITCODE
}
$git = 'git'
$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = 'C:\Users\rkrjr\AppData\Local\Programs\Python\Python312\python.exe' }
$csv = 'data/fund_nav.csv'

Write-Log '시작'
if ((Invoke-Logged $git @('pull', '--rebase', '--autostash', '-q')) -ne 0) {
  Invoke-Logged $git @('rebase', '--abort') | Out-Null
  Write-Log 'pull 실패, 끝냄'; exit 1
}
$rc = Invoke-Logged $py (@('-X', 'utf8', 'scripts/fetch_fund_nav.py') + $args)
Invoke-Logged $git @('checkout', '--', 'data/STATUS.md') | Out-Null
if ($rc -ne 0) { Write-Log "fetch_fund_nav.py 실패($rc), 끝냄"; exit 1 }

& $git diff --quiet -- $csv
if ($LASTEXITCODE -eq 0) { Write-Log '바뀐 것 없음, 끝냄'; exit 0 }
Invoke-Logged $git @('add', '--', $csv) | Out-Null
Invoke-Logged $git @('commit', '-q', '-m', 'fund_nav: 펀드 기준가 (PC)', '--', $csv) | Out-Null
for ($i = 1; $i -le 5; $i++) {
  if ((Invoke-Logged $git @('push', '-q')) -eq 0) { Write-Log "올림($i 번째 시도)"; exit 0 }
  Start-Sleep -Seconds 15
  if ((Invoke-Logged $git @('pull', '--rebase', '--autostash', '-q')) -ne 0) {
    # fund_nav.csv가 원격에서도 바뀌어 겹치면: 원격 것을 받고 다시 수집해 올린다(다음 시도)
    Invoke-Logged $git @('rebase', '--abort') | Out-Null
    Invoke-Logged $git @('fetch', '-q') | Out-Null
    Invoke-Logged $git @('reset', '-q', '--mixed', 'HEAD~1') | Out-Null
    Invoke-Logged $git @('checkout', '--', $csv) | Out-Null
    Invoke-Logged $git @('pull', '--rebase', '--autostash', '-q') | Out-Null
    Invoke-Logged $py @('-X', 'utf8', 'scripts/fetch_fund_nav.py') | Out-Null
    Invoke-Logged $git @('checkout', '--', 'data/STATUS.md') | Out-Null
    Invoke-Logged $git @('add', '--', $csv) | Out-Null
    Invoke-Logged $git @('commit', '-q', '-m', 'fund_nav: 펀드 기준가 (PC)', '--', $csv) | Out-Null
  }
}
Write-Log 'push 실패, 끝냄'; exit 1
