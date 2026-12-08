# 校验 fleetcord 插件是否已正确安装到 desktop profile（重启后运行本脚本即可）
$ErrorActionPreference = 'Continue'
$prof = Join-Path $env:USERPROFILE '.dsh\profiles\desktop'
$pkgDir = Join-Path $prof 'node_modules\fleetcord'
$ok = $true
function Check($name, $pass, $detail) {
  if ($pass) { "  [OK]   $name  $detail" } else { "  [FAIL] $name  $detail"; $script:ok = $false }
}

# 1) 安装副本存在且包名正确
Check '安装副本存在' (Test-Path $pkgDir) $pkgDir
$raw = if (Test-Path (Join-Path $pkgDir 'package.json')) { [IO.File]::ReadAllBytes((Join-Path $pkgDir 'package.json')) } else { @() }
$hasBom = ($raw.Length -ge 3 -and $raw[0] -eq 0xEF -and $raw[1] -eq 0xBB -and $raw[2] -eq 0xBF)
Check 'package.json 无 BOM' (-not $hasBom) ("首字节=" + ($(if ($raw.Length -gt 0) { $raw[0] } else { 'n/a' })))
$name = ''
if ($raw.Length -gt 0) { $name = ([Text.Encoding]::UTF8.GetString($raw) | ConvertFrom-Json).name }
Check '包名 = fleetcord' ($name -eq 'fleetcord') "name=$name"

# 2) profile bundles 含 fleetcord
$profPkg = Join-Path $prof 'package.json'
$bundles = @()
if (Test-Path $profPkg) { $bundles = (Get-Content $profPkg -Raw -Encoding utf8 | ConvertFrom-Json).dsh.profile.bundles }
Check 'profile bundles 含 fleetcord' ($bundles -contains 'fleetcord') ($bundles -join ',')

# 3) 客户端产物标记
$client = Join-Path $pkgDir 'client\client.js'
$tag = ''
if (Test-Path $client) {
  $m = Select-String -Path $client -Pattern "CLIENT_BUILD_TAG = '(b\d+)'" | Select-Object -First 1
  if ($m) { $tag = $m.Matches[0].Groups[1].Value }
}
Check '客户端产物为 b1244' ($tag -eq 'b1244') "tag=$tag"

# 4) 是否已重启（host 进程启动时间晚于修复时间 2026-12-08 20:33）
$hostProc = Get-Process -Name 'DeepSeek Harness' -ErrorAction SilentlyContinue |
  Sort-Object StartTime | Select-Object -First 1
if ($hostProc) {
  $started = $hostProc.StartTime
  $fixedAt = Get-Date '2026-12-08 20:33'
  Check 'DSH 已在修复后重启' ($started -gt $fixedAt) ("host 启动=" + $started.ToString('HH:mm:ss'))
} else {
  Check 'DSH host 进程存在' $false '未找到 host 进程'
}

""
if ($ok) { "结论：安装状态正确、且已重启 —— Fleet 面板应可用（左上「Fleet · 指挥台」）。" }
else { "结论：仍有不满足项，按上面 [FAIL] 处理；若只是「未重启」，重启 DSH 后重跑本脚本。" }
