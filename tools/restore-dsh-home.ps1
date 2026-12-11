param(
    [Parameter(Mandatory = $true)][string]$Zip,
    [string]$DshHome = "$env:USERPROFILE\.dsh",
    [switch]$Force
)

# 从 tools\backup-dsh-home.ps1 生成的快照恢复 DSH 配置。
#
# 默认先备份当前状态（调用 backup-dsh-home.ps1），再解包覆盖。
# profile 的 node_modules 不在快照内：恢复后需要在 profile 目录跑一次 pnpm install
# （或让 DSH 桌面端重新加载插件树）。
#
# 用法：pwsh -File tools\restore-dsh-home.ps1 -Zip state\backups\dsh-home-20261210-110000.zip

$ErrorActionPreference = 'Stop'
if (-not (Test-Path $Zip)) { throw "snapshot not found: $Zip" }
if (-not $Force) {
    $answer = Read-Host "恢复将覆盖 $DshHome 的 profile 配置/凭据/storages/会话/fleet 账本，继续? (yes/no)"
    if ($answer -ne 'yes') { Write-Host 'aborted'; return }
}

$backupScript = Join-Path $PSScriptRoot 'backup-dsh-home.ps1'
if (Test-Path $backupScript) {
    Write-Host '先为当前状态做一份快照...'
    & $backupScript -DshHome $DshHome | Out-Host
}

$stage = Join-Path ([IO.Path]::GetTempPath()) ("dsh-restore-" + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $stage | Out-Null
try {
    Expand-Archive -Path $Zip -DestinationPath $stage -Force
    $manifest = Join-Path $stage 'manifest.json'
    if (Test-Path $manifest) {
        $entries = Get-Content $manifest -Raw | ConvertFrom-Json
        $bad = @($entries | Where-Object {
            $p = Join-Path $stage $_.path
            -not (Test-Path $p) -or (Get-FileHash $p -Algorithm SHA256).Hash -ne $_.sha256
        })
        if ($bad.Count -gt 0) { throw ("快照校验失败，$($bad.Count) 个文件不一致：" + ($bad[0..([Math]::Min(4, $bad.Count - 1))].path -join ', ')) }
        Write-Host ("快照校验通过：{0} 个文件" -f $entries.Count)
    }

    foreach ($rel in @('profiles', '.credentials.yaml', 'storages', 'sessions', 'dsh-fleet')) {
        $src = Join-Path $stage $rel
        if (-not (Test-Path $src)) { continue }
        $dst = Join-Path $DshHome $rel
        if (Test-Path $src -PathType Leaf) {
            Copy-Item $src $dst -Force
        }
        else {
            New-Item -ItemType Directory -Force -Path $dst | Out-Null
            Copy-Item (Join-Path $src '*') $dst -Recurse -Force
        }
        Write-Host ("restored {0}" -f $rel)
    }

    Write-Host '完成。若 profile 依赖缺失，请在 profiles\desktop 下执行 pnpm install，然后重启 DSH。'
}
finally {
    Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
}
