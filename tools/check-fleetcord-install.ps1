# 校验 fleetcord 插件是否已正确安装到 desktop profile（重启后运行本脚本即可）
# 只认 fleetcord（改名前的 dsh-fleet 不再兼容）；重启 DSH 后运行本脚本即可。
$ErrorActionPreference = 'Continue'
$prof = Join-Path $env:USERPROFILE '.dsh\profiles\desktop'
$ok = $true
function Check($name, $pass, $detail) {
  if ($pass) { "  [OK]   $name  $detail" } else { "  [FAIL] $name  $detail"; $script:ok = $false }
}
function FirstExisting($paths) {
  $paths | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}

# 1) 安装副本存在且包名正确
$pkgCandidates = @(
  (Join-Path $prof 'node_modules\fleetcord')
)
$pkgDir = FirstExisting $pkgCandidates
Check '安装副本存在' ($null -ne $pkgDir) ($pkgCandidates -join ' | ')
$raw = @()
if ($pkgDir) {
  $pkgJson = Join-Path $pkgDir 'package.json'
  if (Test-Path $pkgJson) { $raw = [IO.File]::ReadAllBytes($pkgJson) }
}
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

# 2.1) 迁移残留：旧包 dsh-fleet 仍然存在时给出明确提示（属于未完成迁移，不算脚本缺陷）
$legacyDir = Join-Path $prof 'node_modules\dsh-fleet'
$legacyLeft = @()
if (Test-Path $legacyDir) { $legacyLeft += 'node_modules/dsh-fleet' }
if ($bundles -contains 'dsh-fleet') { $legacyLeft += 'profile bundles 里的 dsh-fleet' }
if (Test-Path (Join-Path (Split-Path -Parent $PSScriptRoot) 'packages\dsh-fleet')) { $legacyLeft += 'packages/dsh-fleet' }
if ($legacyLeft.Count -gt 0) { '  [WARN] 检测到旧包残留（迁移未完成）：' + ($legacyLeft -join '、') + '；请按 INSTALL.md 迁移到 fleetcord' }

# 3) 客户端产物标记：期望值来自源码 CLIENT_BUILD_TAG，不写死版本号
#    仓库根 = 本脚本所在目录（tools）的上一级；源码读不到就直接报错，不许静默跳过。
$repoRoot = Split-Path -Parent $PSScriptRoot
$srcCandidates = @(
  (Join-Path $repoRoot 'packages\fleetcord\src\client.ts')
)
$srcClient = FirstExisting $srcCandidates
$expect = ''
if ($srcClient) {
  $sm = Select-String -Path $srcClient -Pattern "CLIENT_BUILD_TAG\s*=\s*'(b\d+)'" | Select-Object -First 1
  if ($sm) { $expect = $sm.Matches[0].Groups[1].Value }
}
Check '源码里有期望构建标记' ($expect -ne '') ("期望=$expect 来源=" + $(if ($srcClient) { $srcClient } else { $srcCandidates -join ' | ' }))
$client = if ($pkgDir) { Join-Path $pkgDir 'client\client.js' } else { '' }
$tag = ''
if ($client -and (Test-Path $client)) {
  $m = Select-String -Path $client -Pattern "CLIENT_BUILD_TAG = '(b\d+)'" | Select-Object -First 1
  if ($m) { $tag = $m.Matches[0].Groups[1].Value }
}
Check "客户端产物为 $expect" ($expect -ne '' -and $tag -eq $expect) "tag=$tag 期望=$expect"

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
else {
  "结论：仍有不满足项，按上面 [FAIL] 处理；若只是「未重启」，重启 DSH 后重跑本脚本。"
  exit 1
}
