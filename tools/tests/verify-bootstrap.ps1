<#
.SYNOPSIS
  Operational acceptance test for tools/fleet-bootstrap.ps1 (NOT a unit test).
.DESCRIPTION
  With -Restart it stops the three DSH Fleet sidecars that this FLEET_HOME owns
  (identity-matched only: heartbeat.json / health-monitor.pid /
  sidecar-watchdog.pid, validated by tools/fleet_identity.py), then:
    1. runs fleet-bootstrap.ps1 (starts whatever is missing),
    2. runs it again and asserts nothing was started twice (idempotency),
    3. asserts each of the three identity files names exactly one live process,
    4. polls fleet_sidecar_guard.py until verdict=ok (<=120 s),
    5. polls <audit dir>/health-monitor.jsonl for a cycle whose guard is ok.
  Without -Restart it only verifies the currently running set.

  The check uses per-home identity files and per-home lifetime locks only: it
  never enumerates the global process table, so it is safe beside sidecars from
  another checkout (and it is the negative-test boundary for the unittest suite).

  Run it with an isolated FLEET_HOME (and FLEET_AUDIT_DIR) to avoid the live
  sidecars; -Restart stops only processes whose identity in that home matches.
  Output is one JSON object; exit 0 when every check passed.

.EXAMPLE
  $env:FLEET_HOME = "$env:TEMP\fleet-verify-home"
  $env:FLEET_AUDIT_DIR = "$env:TEMP\fleet-verify-audit"
  powershell -NoProfile -ExecutionPolicy Bypass -File tools\tests\verify-bootstrap.ps1 -Restart -Race
#>
[CmdletBinding()]
param(
    [switch]$Restart,
    [switch]$Race,
    [switch]$DryRun,
    [int]$TimeoutSeconds = 120
)

$ErrorActionPreference = "Stop"
$Tools = Split-Path -Parent $PSScriptRoot
$Repo = Split-Path -Parent $Tools
$Bootstrap = Join-Path $Tools "fleet-bootstrap.ps1"
$GuardScript = Join-Path $Tools "fleet_sidecar_guard.py"
$IdentityScript = Join-Path $Tools "fleet_identity.py"
$DshHome = $env:DSH_HOME
if ([string]::IsNullOrEmpty($DshHome)) { $DshHome = Join-Path $env:USERPROFILE ".dsh" }
$FleetHome = $env:FLEET_HOME
if ([string]::IsNullOrEmpty($FleetHome)) { $FleetHome = Join-Path $DshHome "dsh-fleet" }
$AuditDir = $env:FLEET_AUDIT_DIR
if ([string]::IsNullOrEmpty($AuditDir)) { $AuditDir = Join-Path $Repo "state\ux-audit" }
$LegacyMonitorPidfile = Join-Path $AuditDir "health-monitor.pid"
# Keep every child (bootstrap, guard, sidecars) on the resolved home/audit dir.
$env:FLEET_HOME = $FleetHome
$env:FLEET_AUDIT_DIR = $AuditDir
$HealthFile = Join-Path $AuditDir "health-monitor.jsonl"
$Python = (Get-Command python.exe -ErrorAction Stop).Source

function Invoke-IdentityStatus {
    $raw = @(& $Python $IdentityScript status --home $FleetHome --tools $Tools `
        --legacy-monitor-pidfile $LegacyMonitorPidfile --json 2>$null) | Out-String
    if ([string]::IsNullOrWhiteSpace($raw)) { throw "identity status produced no JSON" }
    return ($raw | ConvertFrom-Json)
}

function Invoke-IdentityStop {
    $raw = @(& $Python $IdentityScript stop --home $FleetHome --tools $Tools `
        --legacy-monitor-pidfile $LegacyMonitorPidfile --json 2>$null) | Out-String
    if ([string]::IsNullOrWhiteSpace($raw)) { throw "identity stop produced no JSON" }
    return ($raw | ConvertFrom-Json)
}

function Get-SidecarCounts {
    $status = Invoke-IdentityStatus
    $counts = New-Object 'System.Collections.Specialized.OrderedDictionary'
    $counts["parse-reports"] = 0
    $counts["health-monitor"] = 0
    $counts["sidecar-watchdog"] = 0
    foreach ($entry in @($status.sidecars)) {
        if (@('ok', 'stale') -contains [string]$entry.state) {
            $name = [string]$entry.name
            if ($counts.Contains($name)) { $counts[$name] = $counts[$name] + 1 }
        }
    }
    return $counts
}

function Stop-OwnSidecars {
    $stopped = @()
    $refused = @()
    try {
        $payload = Invoke-IdentityStop
        foreach ($item in @($payload.stopped)) { $stopped += [int]$item.pid }
        foreach ($item in @($payload.refused)) {
            $refused += ("{0} pid={1}: {2}" -f $item.alias, $item.pid, $item.reason)
        }
    } catch {
        $refused += ("identity stop failed: " + $_.Exception.Message)
    }
    if ($stopped.Count -gt 0) { Start-Sleep -Seconds 1 }
    return [pscustomobject]@{ stopped = $stopped; refused = $refused }
}

function Invoke-Bootstrap {
    param([switch]$DryRun)
    $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $Bootstrap)
    if ($DryRun) { $arguments += "-DryRun" }
    $raw = & powershell.exe @arguments 2>$null
    $code = $LASTEXITCODE
    $text = (@($raw) | Out-String).Trim()
    if ($code -ne 0) {
        throw "bootstrap exited $code : $text"
    }
    if ([string]::IsNullOrEmpty($text)) {
        throw "bootstrap produced no JSON"
    }
    return ($text | ConvertFrom-Json)
}

$startedAt = Get-Date
$notes = @()
$stopped = @()
$stopRefused = @()
if ($DryRun) {
    # -DryRun must never stop or start anything: it only asks the bootstrap what
    # it would do against the current environment (safe beside live sidecars).
    try {
        $dry = Invoke-Bootstrap -DryRun
    } catch {
        $dry = $null
        $notes += ("dry-run bootstrap failed: " + $_.Exception.Message)
    }
    $ok = ($null -ne $dry) -and [bool]$dry.ok -and ([bool]$dry.dryRun) -and (@($dry.started).Count -eq 0)
    $report = [ordered]@{
        ok = $ok
        at = (Get-Date).ToString("o")
        dryRun = $true
        home = $FleetHome
        firstRun = if ($null -eq $dry) { $null } else { [ordered]@{
            ok = $dry.ok
            started = @($dry.started)
            alreadyRunning = @($dry.alreadyRunning)
            wouldStart = @($dry.wouldStart)
            unverified = @($dry.identity.unverified)
            failed = @($dry.failed)
            sidecars = @($dry.sidecars)
        } }
        elapsedSeconds = [int](((Get-Date) - $startedAt).TotalSeconds)
        notes = @($notes)
    }
    $report | ConvertTo-Json -Depth 8
    if ($ok) { exit 0 } else { exit 1 }
}
if ($Restart) {
    $stopResult = Stop-OwnSidecars
    $stopped = @($stopResult.stopped)
    $stopRefused = @($stopResult.refused)
    if ($stopRefused.Count -gt 0) {
        $notes += $stopRefused
    } else {
        Start-Sleep -Seconds 1
    }
}
$startedAt = Get-Date

$first = Invoke-Bootstrap
$second = Invoke-Bootstrap
$counts = Get-SidecarCounts

$idempotent = (@($second.started).Count -eq 0)
$countsOk = (($counts["parse-reports"] -eq 1) -and
             ($counts["health-monitor"] -eq 1) -and
             ($counts["sidecar-watchdog"] -eq 1))

# Start-race check: two bootstraps launched at the same moment must still leave
# exactly one identity per sidecar (the start.lock serializes check+start).
$raceOk = $null
$raceCounts = $null
if ($Race) {
    $raceStop = Stop-OwnSidecars
    if (@($raceStop.refused).Count -gt 0) { $notes += @($raceStop.refused) }
    Start-Sleep -Seconds 1
    $raceLog1 = Join-Path $env:TEMP ("fleet-boot-race1-" + [guid]::NewGuid().ToString('N') + ".log")
    $raceLog2 = Join-Path $env:TEMP ("fleet-boot-race2-" + [guid]::NewGuid().ToString('N') + ".log")
    $bootArgs = '-NoProfile -ExecutionPolicy Bypass -File "' + $Bootstrap + '"'
    $p1 = Start-Process -FilePath "powershell.exe" -ArgumentList $bootArgs -WindowStyle Hidden `
        -RedirectStandardOutput $raceLog1 -RedirectStandardError ($raceLog1 + ".err") -PassThru
    $p2 = Start-Process -FilePath "powershell.exe" -ArgumentList $bootArgs -WindowStyle Hidden `
        -RedirectStandardOutput $raceLog2 -RedirectStandardError ($raceLog2 + ".err") -PassThru
    Wait-Process -Id $p1.Id, $p2.Id -Timeout 90 -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 800
    $raceCounts = Get-SidecarCounts
    $raceOk = (($raceCounts["parse-reports"] -eq 1) -and
               ($raceCounts["health-monitor"] -eq 1) -and
               ($raceCounts["sidecar-watchdog"] -eq 1))
    $notes += ("race logs: " + $raceLog1 + " ; " + $raceLog2)
}

$guard = $null
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while ((Get-Date) -lt $deadline) {
    $out = @(& $Python $GuardScript --json 2>$null) | Out-String
    try {
        $candidate = $out | ConvertFrom-Json
    } catch {
        $candidate = $null
    }
    if ($null -ne $candidate) {
        $guard = $candidate
        if (($guard.verdict -eq "ok") -and (@($guard.sidecars).Count -eq 1)) {
            break
        }
    }
    Start-Sleep -Seconds 3
}
$guardOk = ($null -ne $guard) -and ($guard.verdict -eq "ok") -and (@($guard.sidecars).Count -eq 1)

$health = $null
$healthOk = $false
if (Test-Path -LiteralPath $HealthFile -PathType Leaf) {
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        foreach ($line in @(Get-Content -LiteralPath $HealthFile -Tail 6)) {
            if ([string]::IsNullOrWhiteSpace($line)) { continue }
            try {
                $record = $line | ConvertFrom-Json
            } catch {
                continue
            }
            $at = $null
            try { $at = [datetime]$record.at } catch { $at = $null }
            if ($null -eq $at -or $at -lt $startedAt.AddSeconds(-2)) { continue }
            $health = $record
            if (($null -ne $record.guard) -and ($record.guard.verdict -eq "ok")) {
                $healthOk = $true
            }
        }
        if ($healthOk) { break }
        Start-Sleep -Seconds 5
    }
} else {
    $notes += ("health log missing: " + $HealthFile)
}

$guardSummary = $null
if ($null -ne $guard) {
    $guardSummary = [ordered]@{
        verdict = $guard.verdict
        sidecars = @($guard.sidecars).Count
        watchdog = [bool]$guard.watchdog
        lastCycleAgeSeconds = $guard.lastCycleAgeSeconds
        generatedAt = $guard.generatedAt
    }
}
$healthSummary = $null
if ($null -ne $health) {
    $healthSummary = [ordered]@{
        at = $health.at
        guardVerdict = $health.guard.verdict
        alerts = @($health.alerts).Count
    }
}

$ok = ($stopRefused.Count -eq 0) -and $idempotent -and $countsOk -and $guardOk -and $healthOk
if ($null -ne $raceOk) {
    $ok = $ok -and [bool]$raceOk
}
$report = [ordered]@{
    ok = $ok
    at = (Get-Date).ToString("o")
    home = $FleetHome
    auditDir = $AuditDir
    restart = [bool]$Restart
    race = [ordered]@{
        requested = [bool]$Race
        ok = $raceOk
        counts = $raceCounts
    }
    stoppedPids = @($stopped)
    stopRefused = @($stopRefused)
    firstRun = [ordered]@{
        ok = $first.ok
        started = @($first.started)
        alreadyRunning = @($first.alreadyRunning)
        unverified = @($first.identity.unverified)
        failed = @($first.failed)
    }
    secondRun = [ordered]@{
        ok = $second.ok
        started = @($second.started)
        alreadyRunning = @($second.alreadyRunning)
        unverified = @($second.identity.unverified)
        failed = @($second.failed)
    }
    identityCounts = $counts
    guard = $guardSummary
    health = $healthSummary
    checks = [ordered]@{
        idempotent = $idempotent
        countsOk = $countsOk
        raceCountsOk = $raceOk
        guardOk = $guardOk
        healthOk = $healthOk
    }
    elapsedSeconds = [int](((Get-Date) - $startedAt).TotalSeconds)
    notes = @($notes)
}
$report | ConvertTo-Json -Depth 8
if ($ok) { exit 0 } else { exit 1 }
