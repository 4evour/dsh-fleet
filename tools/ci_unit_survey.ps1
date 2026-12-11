$ErrorActionPreference = 'Continue'
$env:PYTHONIOENCODING = 'utf-8'
$env:PYTHONUTF8 = '1'
$host_ = 'git.gobies.org'
Set-Location 'D:\backend\backend'
function GApi([string]$path) { return (glab api --hostname $host_ $path 2>&1 | Out-String) }

$out = Join-Path (Split-Path -Parent $PSScriptRoot) 'state\ci-unit-survey.json'
$pipelinesJson = GApi 'projects/784/pipelines?per_page=25'
if ($pipelinesJson -notmatch '^\s*\[') { Write-Output ('pipelines query failed'); exit 1 }
$pipelines = $pipelinesJson | ConvertFrom-Json
Write-Output ('pipelines=' + $pipelines.Count)

$records = @()
foreach ($p in $pipelines) {
    $jobsJson = GApi ('projects/784/pipelines/' + $p.id + '/jobs?per_page=100')
    if ($jobsJson -notmatch '^\s*\[') { continue }
    $jobs = $jobsJson | ConvertFrom-Json
    foreach ($j in ($jobs | Where-Object { $_.name -match '^build-test-slot-\d$' })) {
        $records += [pscustomobject][ordered]@{
            pipeline = $p.id; ref = $p.ref; pipeline_status = $p.status;
            job_id = $j.id; job_name = $j.name; status = $j.status;
            created_at = $j.created_at; category = ''; detail = ''
        }
    }
}
$failedRecs = @($records | Where-Object { $_.status -eq 'failed' })
Write-Output ('unit total=' + $records.Count + ' success=' + @($records | Where-Object { $_.status -eq 'success' }).Count + ' failed=' + $failedRecs.Count)

$i = 0
foreach ($r in $failedRecs) {
    $i++
    if ($i -gt 8) { $r.category = 'not-sampled'; $r.detail = 'trace not fetched'; continue }
    $trace = GApi ('projects/784/jobs/' + $r.job_id + '/trace')
    if ($trace -match 'index outside the registered prefix') { $r.category = 'platform-es-lease'; $r.detail = 'shared-unit-middleware ES index prefix' }
    elseif ($trace -match 'log exceeded|maximum log size') { $r.category = 'platform-log-flood'; $r.detail = 'job log overflow' }
    elseif ($trace -match 'panic:|panicked') { $r.category = 'panic'; $r.detail = 'panic' }
    elseif ($trace -match '--- FAIL|^FAIL\s') { $r.category = 'test-failure'; $r.detail = 'go test failure' }
    elseif ($trace -match 'coverage') { $r.category = 'coverage-gate'; $r.detail = 'coverage gate' }
    elseif ($trace -match 'connection refused|no such host|i/o timeout|deadline exceeded') { $r.category = 'platform-network'; $r.detail = 'network/dependency' }
    else { $r.category = 'other'; $r.detail = (($trace -split "`n" | Where-Object { $_.Trim() -ne '' } | Select-Object -Last 1)) }
    Write-Output ('sampled job ' + $r.job_id + ' -> ' + $r.category)
}

$records | ConvertTo-Json -Depth 4 | Set-Content -Path $out -Encoding utf8
$records | Where-Object { $_.status -eq 'failed' } | Group-Object category | Sort-Object Count -Descending | ForEach-Object { Write-Output ('category=' + $_.Name + ' count=' + $_.Count) }
Write-Output 'DONE'
