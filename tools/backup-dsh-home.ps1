param(
    [string]$DshHome = $(Join-Path $env:USERPROFILE '.dsh'),
    [string]$OutDir = $(Join-Path (Split-Path -Parent $PSScriptRoot) 'state\backups'),
    [int]$Keep = 15
)

# Snapshot the DSH configuration and state so an accidental wipe is recoverable.
#
# Included: profile config files (no node_modules), credential store, storages,
#           session logs, small fleet ledgers.
# Excluded: node_modules, *.log, *.lock, watcher pid files.
#
# Usage:  powershell -NoProfile -File tools\backup-dsh-home.ps1 [-Keep 15]
# Restore: powershell -NoProfile -File tools\restore-dsh-home.ps1 -Zip <snapshot.zip>

$ErrorActionPreference = 'Stop'
if (-not (Test-Path $DshHome)) { throw "DSH home not found: $DshHome" }
if (-not (Test-Path $OutDir)) { New-Item -ItemType Directory -Force -Path $OutDir | Out-Null }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$stage = Join-Path $env:TEMP ('dsh-snap-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $stage | Out-Null

try {
    # 1) profile config files
    $profileDir = Join-Path $DshHome 'profiles\desktop'
    if (Test-Path $profileDir) {
        $dst = Join-Path $stage 'profiles\desktop'
        New-Item -ItemType Directory -Force -Path $dst | Out-Null
        Get-ChildItem $profileDir -File -Force |
            Where-Object { $_.Name -match '^(cordis.*\.ya?ml|package\.json|pnpm-.*\.yaml)$' } |
            ForEach-Object { Copy-Item $_.FullName $dst -Force }
    }

    # 2) credential store
    $credFile = Join-Path $DshHome '.credentials.yaml'
    if (Test-Path $credFile) { Copy-Item $credFile (Join-Path $stage '.credentials.yaml') -Force }

    # 2b) user-level skills (lost once already: empty dirs are meaningless, so copy the trees)
    $skillsDir = Join-Path $DshHome 'skills'
    if (Test-Path $skillsDir) {
        Copy-Item $skillsDir (Join-Path $stage 'skills') -Recurse -Force
    }

    # 3) storages
    $storDir = Join-Path $DshHome 'storages'
    if (Test-Path $storDir) { Copy-Item $storDir (Join-Path $stage 'storages') -Recurse -Force }

    # 4) session logs
    $sessDir = Join-Path $DshHome 'sessions'
    if (Test-Path $sessDir) {
        Get-ChildItem $sessDir -Recurse -File -Filter 'session*.jsonl*' | ForEach-Object {
            $rel = $_.FullName.Substring($sessDir.Length).TrimStart('\')
            $target = Join-Path (Join-Path $stage 'sessions') $rel
            New-Item -ItemType Directory -Force -Path (Split-Path $target) | Out-Null
            Copy-Item $_.FullName $target -Force
        }
    }

    # 5) fleet ledgers (small files only)
    $fleetDir = Join-Path $DshHome 'dsh-fleet'
    if (Test-Path $fleetDir) {
        $dst = Join-Path $stage 'dsh-fleet'
        New-Item -ItemType Directory -Force -Path $dst | Out-Null
        Get-ChildItem $fleetDir -File -Force |
            Where-Object { $_.Length -lt 5MB -and $_.Name -notlike '*.lock' -and $_.Name -notlike '*.pid' } |
            ForEach-Object { Copy-Item $_.FullName $dst -Force }
    }

    # 6) manifest
    $manifest = Get-ChildItem $stage -Recurse -File | ForEach-Object {
        [pscustomobject]@{
            path   = $_.FullName.Substring($stage.Length).TrimStart('\')
            bytes  = $_.Length
            sha256 = (Get-FileHash $_.FullName -Algorithm SHA256).Hash
        }
    }
    $manifest | ConvertTo-Json -Depth 3 | Set-Content (Join-Path $stage 'manifest.json') -Encoding utf8
    $count = ($manifest | Measure-Object).Count

    $zip = Join-Path $OutDir ("dsh-home-$stamp.zip")
    Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip -CompressionLevel Optimal
    $sizeMb = [math]::Round((Get-Item $zip).Length / 1MB, 2)
    Write-Host ("snapshot -> {0} ({1} MB, {2} files)" -f $zip, $sizeMb, $count)

    # 7) rotation
    Get-ChildItem $OutDir -Filter 'dsh-home-*.zip' |
        Sort-Object LastWriteTime -Descending |
        Select-Object -Skip $Keep |
        ForEach-Object { Remove-Item $_.FullName -Force; Write-Host ('pruned ' + $_.Name) }
}
finally {
    Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
}
