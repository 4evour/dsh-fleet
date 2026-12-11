# 等待 DSH 宿主退出后，把 fleet 插件产物同步进运行目录（lib/client）
# 用法：脱离会话后台运行；用户手动关闭 DSH 后脚本自动执行 --sync，然后写日志。
$ErrorActionPreference = 'Continue'
$repo = Split-Path -Parent $PSScriptRoot
$root = Join-Path $repo 'packages\fleetcord'
$log  = Join-Path $repo 'state\plugin-sync.log'

function Log([string]$m) {
  $line = "[{0}] {1}" -f (Get-Date -Format 'HH:mm:ss'), $m
  Add-Content -Path $log -Value $line -Encoding utf8
}

Log "watcher started; waiting for all 'DeepSeek Harness' processes to exit"
$deadline = (Get-Date).AddMinutes(30)
while ((Get-Date) -lt $deadline) {
  $procs = Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue
  if (-not $procs) { break }
  Start-Sleep -Seconds 2
}

$still = Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue
if ($still) {
  Log ("timeout: DSH still running (pids: " + (($still | ForEach-Object Id) -join ',') + "); sync NOT applied")
  exit 1
}

Log "DSH closed; running build --sync"
Push-Location $root
try {
  $out = & node scripts/build.mjs --sync 2>&1
  Log ("sync exit=" + $LASTEXITCODE)
  foreach ($l in $out) { Log ("  " + $l) }
  $chk = & node scripts/build.mjs --check 2>&1
  Log ("check exit=" + $LASTEXITCODE)
  foreach ($l in $chk) { Log ("  " + $l) }
} catch {
  Log ("ERROR: " + $_.Exception.Message)
} finally {
  Pop-Location
}
Log "done; reopen DSH to load the new bundle"
