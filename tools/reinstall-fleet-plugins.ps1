# 重启前后一键装回 Fleet 插件（fleetcord 面板 + novel-reader 阅读器）
# 使用前提：**DSH 已完全退出**（托盘也退），且 desktop profile 已被 DSH 初始化过一次。
# 用法：右键「使用 PowerShell 运行」，或在终端执行 powershell -File <本文件>
$ErrorActionPreference = 'Continue'
# dsh CLI 的安装位置因安装方式而异：优先环境变量 DSH_CLI，其次 PATH 上的 dsh.cmd。
$dsh = $env:DSH_CLI
if (-not $dsh) {
  $cmd = Get-Command 'dsh.cmd' -ErrorAction SilentlyContinue
  if ($cmd) { $dsh = $cmd.Source }
}
$prof = Join-Path $env:USERPROFILE '.dsh\profiles\desktop'
$repo = Split-Path -Parent $PSScriptRoot
$fleetcord = Join-Path $repo 'packages\fleetcord'
$novel = Join-Path $env:USERPROFILE 'Documents\deepseek-harness\default-workspace\novel-reader-plugin'

function Fail($msg, $code) { ""; "失败：$msg"; exit $code }

"== 1/4 前置检查 =="
if (-not $dsh -or -not (Test-Path $dsh)) { Fail "找不到 dsh 命令：$dsh（可用环境变量 DSH_CLI 指定）" 2 }
if (Get-Process 'DeepSeek Harness' -ErrorAction SilentlyContinue) {
  Fail "DSH 仍在运行。请从托盘完全退出后再运行本脚本（关窗口不够）。" 3
}
if (-not (Test-Path (Join-Path $prof 'package.json'))) {
  Fail "profile 还没初始化：先打开一次 DSH Desktop（没有面板是正常的），完全退出，再重跑本脚本。" 4
}
if (-not (Test-Path (Join-Path $fleetcord 'package.json'))) { Fail "找不到 fleetcord 包：$fleetcord" 5 }
if (-not (Test-Path (Join-Path $novel 'package.json'))) { Fail "找不到 novel-reader 包：$novel" 6 }
"  dsh=$(& $dsh --version 2>&1)"
"  profile=$prof"

"== 2/4 安装 fleetcord =="
& $dsh plugin --profile desktop add ("file:" + $fleetcord) 2>&1 | Select-Object -Last 6
if ($LASTEXITCODE -ne 0) { Fail "fleetcord 安装失败（exit $LASTEXITCODE）" 7 }

"== 3/4 安装 novel-reader =="
& $dsh plugin --profile desktop add ("file:" + $novel) 2>&1 | Select-Object -Last 6
if ($LASTEXITCODE -ne 0) { "  警告：novel-reader 安装失败（exit $LASTEXITCODE），小说阅读会不可用；不影响 Fleet 面板。" }

"== 4/4 静态自检 =="
$ok = $true
function Check($name, $pass, $detail) { if ($pass) { "  [OK]   $name  $detail" } else { "  [FAIL] $name  $detail"; $script:ok = $false } }
$pkgJson = Join-Path $prof 'package.json'
$bundles = @()
if (Test-Path $pkgJson) {
  try { $bundles = (Get-Content $pkgJson -Raw -Encoding utf8 | ConvertFrom-Json).dsh.profile.bundles } catch { }
}
Check 'profile bundles 含 fleetcord' ($bundles -contains 'fleetcord') ($bundles -join ',')
$installed = Join-Path $prof 'node_modules\fleetcord'
Check '安装副本存在' (Test-Path (Join-Path $installed 'package.json')) $installed
$raw = @()
if (Test-Path (Join-Path $installed 'package.json')) { $raw = [IO.File]::ReadAllBytes((Join-Path $installed 'package.json')) }
$hasBom = ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF)
Check 'package.json 无 BOM' (-not $hasBom) ("首字节=" + ($(if ($raw.Length -gt 0) { $raw[0] } else { 'n/a' })))
$tag = ''
$client = Join-Path $installed 'client\client.js'
if (Test-Path $client) {
  $m = Select-String -Path $client -Pattern "CLIENT_BUILD_TAG = '(b\d+)'" | Select-Object -First 1
  if ($m) { $tag = $m.Matches[0].Groups[1].Value }
}
$srcClient = Join-Path $fleetcord 'src\client.ts'
$expect = ''
if (Test-Path $srcClient) {
  $sm = Select-String -Path $srcClient -Pattern "CLIENT_BUILD_TAG\s*=\s*'(b\d+)'" | Select-Object -First 1
  if ($sm) { $expect = $sm.Matches[0].Groups[1].Value }
}
Check "客户端产物标记 = $expect" ($expect -ne '' -and $tag -eq $expect) "tag=$tag"
Check 'novel-reader 安装副本存在' (Test-Path (Join-Path $prof 'node_modules\novel-reader-plugin\package.json')) ''

""
if ($ok) {
  "结论：静态检查全过。现在启动 DSH，然后跑 tools\check-fleetcord-install.ps1 做运行期自检（面板 + 路由）。"
} else {
  "结论：有 [FAIL]，把上面输出整段贴回来。"
  exit 8
}
