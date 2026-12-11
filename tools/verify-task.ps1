<#
.SYNOPSIS
    Collect the minimal evidence pack for one verification round (read-only).

.DESCRIPTION
    Used by the verifier role (see docs/ROLES.md). The script gathers git facts
    first, then runs the build / vet / test / lint commands (Go) or
    lint / type-check / test / build commands (frontend) that actually exist in
    the worktree. Results go to <OutDir>\verify.json plus a short human summary
    on stdout (15 lines or fewer).

    Step status vocabulary:
      passed  - command ran and exited 0, or git fact collected.
      failed  - command ran and exited non-zero (a code / repo problem).
      skipped - step was not applicable: flag given, script missing, tool
                missing. A skip never decides the verdict.
      blocked - environment prevented the run (a golangci-lint lock conflict:
                "parallel golangci-lint is running"). Retry later, do not
                report it as a code failure.

    READ-ONLY CONTRACT: never calls git add / commit / push / checkout / switch
    and never writes inside -Repo. Every artifact lands in -OutDir.

.PARAMETER Repo
    Absolute path of the worktree to verify.

.PARAMETER Kind
    go | frontend. Chooses which step set is collected.

.PARAMETER OutDir
    Output directory for verify.json. Created when missing.

.PARAMETER TestRun
    Optional "go test -run" regex, e.g. 'TestSearchHostCertHistory'. Without it
    the go test step is recorded as skipped.

.PARAMETER SkipLint
    Skips golangci-lint (Go) / "pnpm lint" (frontend). Use it while another
    golangci-lint process holds the build cache lock.

.PARAMETER SkipTest
    Skips go test / "pnpm test". For frontend it also skips "pnpm build":
    a build is the heavy step of the same "run the product" group.

.EXAMPLE
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools\verify-task.ps1 `
        -Repo D:\backend\.wt-min -Kind go -OutDir D:\evidence\b1 `
        -TestRun 'TestSearchHostCertHistory' -SkipLint

.EXAMPLE
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools\verify-task.ps1 `
        -Repo D:\fofa-frontend-v5\.wt-m1 -Kind frontend -OutDir D:\evidence\f1 `
        -SkipTest -SkipLint

.OUTPUTS
    verify.json (fields: repo, kind, branch, head, generatedAt, steps[],
    verdict, diffBaseNote, readOnly, tool) and a stdout summary.

    Process exit code: 0 = passed, 3 = failed, 4 = blocked, 2 = usage /
    environment error before any step could run.

.NOTES
    Keep this file pure ASCII. Windows PowerShell 5.1 reads a BOM-less script as
    ANSI and would mangle non-ASCII text.
#>

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$Repo,
    [Parameter(Mandatory = $true)][ValidateSet('go', 'frontend')][string]$Kind,
    [Parameter(Mandatory = $true)][string]$OutDir,
    [string]$TestRun = '',
    [switch]$SkipLint,
    [switch]$SkipTest
)

$ErrorActionPreference = 'Continue'

$script:Steps = @()
$script:DiffBaseNote = 'git diff --stat HEAD lists uncommitted changes of the worktree against the current HEAD (working tree vs HEAD, not base branch vs head). For a base comparison run: git -C <repo> diff --stat <base>...HEAD'

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

function Find-Tool {
    param([string[]]$Names)
    foreach ($n in $Names) {
        $c = Get-Command -Name $n -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($null -ne $c -and -not [string]::IsNullOrWhiteSpace($c.Source)) { return $c.Source }
    }
    return $null
}

function Get-TailText {
    param([string[]]$Lines, [int]$Count = 40)
    if ($null -eq $Lines -or $Lines.Count -eq 0) { return '' }
    if ($Lines.Count -gt $Count) {
        $start = $Lines.Count - $Count
        return (($Lines[$start..($Lines.Count - 1)]) -join "`n")
    }
    return ($Lines -join "`n")
}

function Invoke-Native {
    param([string]$ExePath, [string[]]$ArgList, [string]$WorkDir)
    $lines = @()
    $code = -1
    Push-Location -LiteralPath $WorkDir
    try {
        $lines = @(& $ExePath @ArgList 2>&1 | ForEach-Object { $_.ToString() })
        $code = $LASTEXITCODE
    }
    catch {
        $lines = @(('invoke failed: ' + $_.Exception.Message))
        $code = -1
    }
    finally {
        Pop-Location
    }
    if ($null -eq $code) { $code = -1 }
    return [pscustomobject]@{ Exit = [int]$code; Lines = $lines }
}

function Add-Step {
    param(
        [string]$Name,
        [string]$Status,
        [object]$ExitCode = $null,
        [string]$OutputTail = '',
        [string]$Command = '',
        [string]$Reason = ''
    )
    $script:Steps += [pscustomobject]@{
        name       = $Name
        status     = $Status
        exit       = $ExitCode
        outputTail = $OutputTail
        command    = $Command
        reason     = $Reason
    }
}

function Add-SkippedStep {
    param([string]$Name, [string]$Reason, [string]$Command = '')
    Add-Step -Name $Name -Status 'skipped' -ExitCode $null -OutputTail '' -Command $Command -Reason $Reason
}

function Invoke-Step {
    param(
        [string]$Name,
        [string]$ExePath,
        [string[]]$ArgList,
        [string]$WorkDir,
        [switch]$DetectLock
    )
    $quoted = @()
    foreach ($a in $ArgList) {
        if ($a -match '\s') { $quoted += ('"' + $a + '"') } else { $quoted += $a }
    }
    $cmdText = (($ExePath | Split-Path -Leaf) + ' ' + ($quoted -join ' '))
    $res = Invoke-Native -ExePath $ExePath -ArgList $ArgList -WorkDir $WorkDir
    $status = 'passed'
    $reason = ''
    if ($res.Exit -ne 0) {
        $status = 'failed'
        $reason = 'command exited non-zero'
        if ($DetectLock.IsPresent) {
            $all = ($res.Lines -join "`n")
            if ($all -match 'parallel golangci-lint is running') {
                $status = 'blocked'
                $reason = 'golangci-lint lock conflict: another golangci-lint is running (environment, not code)'
            }
        }
    }
    Add-Step -Name $Name -Status $status -ExitCode $res.Exit -OutputTail (Get-TailText -Lines $res.Lines) -Command $cmdText -Reason $reason
    return $res
}

# ---------------------------------------------------------------------------
# 0. Inputs
# ---------------------------------------------------------------------------

if (-not (Test-Path -LiteralPath $Repo -PathType Container)) {
    Write-Host ("verify-task: repo path not found: " + $Repo)
    exit 2
}
$repoFull = (Resolve-Path -LiteralPath $Repo).ProviderPath

$git = Find-Tool @('git.exe', 'git')
if ($null -eq $git) {
    Write-Host 'verify-task: git not found on PATH'
    exit 2
}

$check = Invoke-Native -ExePath $git -ArgList @('-C', $repoFull, 'rev-parse', '--git-dir') -WorkDir $repoFull
if ($check.Exit -ne 0) {
    Write-Host ("verify-task: not a git worktree: " + $repoFull)
    $check.Lines | ForEach-Object { Write-Host ("  " + $_) }
    exit 2
}

if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}
$outFull = (Resolve-Path -LiteralPath $OutDir).ProviderPath

# ---------------------------------------------------------------------------
# 1. Git evidence (read-only commands only)
# ---------------------------------------------------------------------------

function Invoke-GitStep {
    param([string]$Name, [string[]]$ExtraArgs)
    $allArgs = @('-C', $repoFull) + $ExtraArgs
    $res = Invoke-Native -ExePath $git -ArgList $allArgs -WorkDir $repoFull
    $status = 'passed'
    $reason = ''
    if ($res.Exit -ne 0) {
        $status = 'failed'
        $reason = 'git command exited non-zero'
    }
    Add-Step -Name $Name -Status $status -ExitCode $res.Exit -OutputTail (Get-TailText -Lines $res.Lines) -Command ('git -C <repo> ' + ($ExtraArgs -join ' ')) -Reason $reason
    return $res
}

$resHead = Invoke-GitStep -Name 'git.head' -ExtraArgs @('rev-parse', '--short', 'HEAD')
$head = ''
if ($resHead.Exit -eq 0 -and $resHead.Lines.Count -gt 0) { $head = $resHead.Lines[0].Trim() }

$resBranch = Invoke-GitStep -Name 'git.branch' -ExtraArgs @('rev-parse', '--abbrev-ref', 'HEAD')
$branch = ''
if ($resBranch.Exit -eq 0 -and $resBranch.Lines.Count -gt 0) { $branch = $resBranch.Lines[0].Trim() }

$resStatus = Invoke-GitStep -Name 'git.status-porcelain' -ExtraArgs @('status', '--porcelain')
$dirtyLines = @()
foreach ($l in $resStatus.Lines) { if (-not [string]::IsNullOrWhiteSpace($l)) { $dirtyLines += $l.TrimEnd() } }
$dirtyCount = $dirtyLines.Count

$resLog = Invoke-GitStep -Name 'git.log-oneline-3' -ExtraArgs @('log', '--oneline', '-3')

$resDiff = Invoke-GitStep -Name 'git.diff-stat-head' -ExtraArgs @('diff', '--stat', 'HEAD')
# Make the diff base explicit inside the step output itself.
for ($i = 0; $i -lt $script:Steps.Count; $i++) {
    if ($script:Steps[$i].name -eq 'git.diff-stat-head') {
        $script:Steps[$i].outputTail = ($script:DiffBaseNote + "`n" + $script:Steps[$i].outputTail).TrimEnd()
    }
}

# ---------------------------------------------------------------------------
# 2a. Go steps
# ---------------------------------------------------------------------------

if ($Kind -eq 'go') {
    $go = Find-Tool @('go.exe', 'go')
    $hasGoMod = Test-Path -LiteralPath (Join-Path $repoFull 'go.mod')

    if ($null -eq $go) {
        Add-SkippedStep -Name 'go.build' -Reason 'go toolchain not found on PATH'
        Add-SkippedStep -Name 'go.vet' -Reason 'go toolchain not found on PATH'
        Add-SkippedStep -Name 'go.test' -Reason 'go toolchain not found on PATH'
    }
    elseif (-not $hasGoMod) {
        Add-SkippedStep -Name 'go.build' -Reason 'no go.mod in repo root'
        Add-SkippedStep -Name 'go.vet' -Reason 'no go.mod in repo root'
        Add-SkippedStep -Name 'go.test' -Reason 'no go.mod in repo root'
    }
    else {
        [void](Invoke-Step -Name 'go.build' -ExePath $go -ArgList @('build', './...') -WorkDir $repoFull)
        [void](Invoke-Step -Name 'go.vet' -ExePath $go -ArgList @('vet', './...') -WorkDir $repoFull)

        if ([string]::IsNullOrWhiteSpace($TestRun)) {
            Add-SkippedStep -Name 'go.test' -Reason '-TestRun not given: targeted go test not requested' -Command 'go test ./... -run <regex> -count=1'
        }
        else {
            [void](Invoke-Step -Name 'go.test' -ExePath $go -ArgList @('test', './...', '-run', $TestRun, '-count=1') -WorkDir $repoFull)
        }
    }

    $lintExe = Find-Tool @('golangci-lint.exe', 'golangci-lint')
    $lintArgs = @('run', '--config', '.golangci.yml', '--new-from-rev=HEAD', '--tests=true')
    $lintCmd = 'golangci-lint ' + ($lintArgs -join ' ')
    if ($SkipLint.IsPresent) {
        Add-SkippedStep -Name 'go.golangci-lint' -Reason '-SkipLint given (avoids the lock when another golangci-lint is running)' -Command $lintCmd
    }
    elseif ($null -eq $lintExe) {
        Add-SkippedStep -Name 'go.golangci-lint' -Reason 'golangci-lint not found on PATH' -Command $lintCmd
    }
    elseif (-not (Test-Path -LiteralPath (Join-Path $repoFull '.golangci.yml'))) {
        Add-SkippedStep -Name 'go.golangci-lint' -Reason '.golangci.yml missing in repo root' -Command $lintCmd
    }
    else {
        [void](Invoke-Step -Name 'go.golangci-lint' -ExePath $lintExe -ArgList $lintArgs -WorkDir $repoFull -DetectLock)
    }
}

# ---------------------------------------------------------------------------
# 2b. Frontend steps
# ---------------------------------------------------------------------------

if ($Kind -eq 'frontend') {
    $pkgPath = Join-Path $repoFull 'package.json'
    $frontendNames = @('lint', 'type-check', 'test', 'build')

    if (-not (Test-Path -LiteralPath $pkgPath)) {
        foreach ($n in $frontendNames) {
            Add-SkippedStep -Name ('frontend.' + $n) -Reason 'package.json missing in repo root' -Command ('pnpm ' + $n)
        }
    }
    else {
        $scripts = @{}
        $parseError = ''
        try {
            $pkg = Get-Content -LiteralPath $pkgPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($null -ne $pkg.scripts) {
                foreach ($p in $pkg.scripts.PSObject.Properties) { $scripts[$p.Name] = [string]$p.Value }
            }
        }
        catch {
            $parseError = 'package.json is not parsable: ' + $_.Exception.Message
        }

        if (-not [string]::IsNullOrWhiteSpace($parseError)) {
            foreach ($n in $frontendNames) {
                Add-SkippedStep -Name ('frontend.' + $n) -Reason $parseError -Command ('pnpm ' + $n)
            }
        }
        else {
            $pnpm = Find-Tool @('pnpm.cmd', 'pnpm')
            $plan = @(
                [pscustomobject]@{ Name = 'frontend.lint';       Keys = @('lint');               Skip = $SkipLint.IsPresent; SkipReason = '-SkipLint given' },
                [pscustomobject]@{ Name = 'frontend.type-check'; Keys = @('type-check', 'typecheck'); Skip = $false;         SkipReason = '' },
                [pscustomobject]@{ Name = 'frontend.test';       Keys = @('test');               Skip = $SkipTest.IsPresent; SkipReason = '-SkipTest given' },
                [pscustomobject]@{ Name = 'frontend.build';      Keys = @('build');              Skip = $SkipTest.IsPresent; SkipReason = '-SkipTest given: build is the heavy step of the same run group, skipped with test' }
            )
            foreach ($item in $plan) {
                $key = $null
                foreach ($k in $item.Keys) {
                    if ($scripts.ContainsKey($k)) { $key = $k; break }
                }
                if ($null -eq $key) {
                    Add-SkippedStep -Name $item.Name -Reason ('no "' + ($item.Keys -join '" / "') + '" script in package.json') -Command ('pnpm ' + $item.Keys[0])
                }
                elseif ($item.Skip) {
                    Add-SkippedStep -Name $item.Name -Reason $item.SkipReason -Command ('pnpm ' + $key)
                }
                elseif ($null -eq $pnpm) {
                    Add-SkippedStep -Name $item.Name -Reason 'pnpm not found on PATH' -Command ('pnpm ' + $key)
                }
                else {
                    [void](Invoke-Step -Name $item.Name -ExePath $pnpm -ArgList @($key) -WorkDir $repoFull)
                }
            }
        }
    }
}

# ---------------------------------------------------------------------------
# 3. Verdict + artifacts
# ---------------------------------------------------------------------------

$failedSteps = @($script:Steps | Where-Object { $_.status -eq 'failed' })
$blockedSteps = @($script:Steps | Where-Object { $_.status -eq 'blocked' })
$skippedSteps = @($script:Steps | Where-Object { $_.status -eq 'skipped' })

if ($failedSteps.Count -gt 0) { $verdict = 'failed' }
elseif ($blockedSteps.Count -gt 0) { $verdict = 'blocked' }
else { $verdict = 'passed' }

$result = [pscustomobject]@{
    repo         = $repoFull
    kind         = $Kind
    branch       = $branch
    head         = $head
    generatedAt  = (Get-Date).ToString('o')
    steps        = @($script:Steps)
    verdict      = $verdict
    diffBaseNote = $script:DiffBaseNote
    readOnly     = $true
    tool         = 'tools/verify-task.ps1'
}

$jsonPath = Join-Path $outFull 'verify.json'
$json = ConvertTo-Json -InputObject $result -Depth 8
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($jsonPath, $json + "`n", $utf8NoBom)

# ---------------------------------------------------------------------------
# 4. Human summary (15 lines max, ASCII)
# ---------------------------------------------------------------------------

function Limit-Text {
    param([string]$Text, [int]$Max = 150)
    if ($null -eq $Text) { return '' }
    if ($Text.Length -le $Max) { return $Text }
    return $Text.Substring(0, $Max) + '...'
}

$summary = New-Object System.Collections.ArrayList
[void]$summary.Add('verify-task: kind=' + $Kind + ' repo=' + $repoFull)
[void]$summary.Add('git: head=' + $head + ' branch=' + $branch + ' dirty=' + $dirtyCount + ' file(s)')
if ($dirtyCount -gt 0) {
    $shown = @($dirtyLines | Select-Object -First 3) -join ' | '
    if ($dirtyCount -gt 3) { $shown = $shown + ' | (+' + ($dirtyCount - 3) + ' more)' }
    [void]$summary.Add('  dirty: ' + (Limit-Text -Text $shown))
}
foreach ($s in @($script:Steps | Where-Object { $_.name -like 'git.*' -and $_.status -ne 'passed' })) {
    [void]$summary.Add('  [' + $s.status + '] ' + $s.name + ' - ' + (Limit-Text -Text $s.reason))
}
foreach ($s in @($script:Steps | Where-Object { $_.name -notlike 'git.*' })) {
    $line = '  [' + $s.status + '] ' + $s.name
    if ($s.status -eq 'skipped' -or $s.status -eq 'blocked') { $line = $line + ' - ' + $s.reason }
    elseif ($s.status -eq 'failed') { $line = $line + ' - exit ' + $s.exit + ', see verify.json outputTail' }
    [void]$summary.Add((Limit-Text -Text $line -Max 200))
}
[void]$summary.Add('verdict: ' + $verdict + ' (failed=' + $failedSteps.Count + ' blocked=' + $blockedSteps.Count + ' skipped=' + $skippedSteps.Count + ')')
[void]$summary.Add('json: ' + $jsonPath)

if ($summary.Count -gt 15) {
    $trimmed = New-Object System.Collections.ArrayList
    [void]$trimmed.Add($summary[0])
    [void]$trimmed.Add('... ' + ($summary.Count - 14) + ' line(s) trimmed, see verify.json ...')
    [void]$trimmed.AddRange(@($summary[($summary.Count - 13)..($summary.Count - 1)]))
    $summary = $trimmed
}

$summary | ForEach-Object { Write-Output $_ }

if ($verdict -eq 'failed') { exit 3 }
if ($verdict -eq 'blocked') { exit 4 }
exit 0
