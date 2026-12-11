# 把本机 API key 注入当前进程环境（dot-source 使用）。
#
# 真源优先级：
#   1) HKCU\Environment（Windows 用户级环境变量，权威）
#   2) 仓库内副本 state/secrets/env.local（state/ 已在 .gitignore 中，不会入库）
#   3) ~/.dsh/.credentials.yaml 的 refs 段（review.py 的回落来源）
#
# 用法：
#   . .\tools\load-secrets.ps1
#   python D:\local-review\review.py --repo <repo> --base auto --prelint --json
#
# 为什么要有这个脚本：DSH 主进程启动早于环境变量变更时不会继承新值，子会话里
# $env:OPENCODE_API_KEY 可能是空的；review.py 需要它，否则 exit 3（未评审）。

$names = @('OPENCODE_API_KEY', 'OPENCODE_GO_API_KEY', 'FANYING_API_KEY', 'YCC_API_KEY')
$file = Join-Path $PSScriptRoot '..\state\secrets\env.local'

foreach ($name in $names) {
    $value = [Environment]::GetEnvironmentVariable($name, 'User')
    if ([string]::IsNullOrWhiteSpace($value) -and (Test-Path $file)) {
        foreach ($line in Get-Content $file -Encoding utf8) {
            if ($line -match ('^\s*' + [regex]::Escape($name) + '\s*=\s*(.+)$')) { $value = $Matches[1].Trim(); break }
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($value)) {
        Set-Item -Path ("Env:" + $name) -Value $value
        Write-Verbose ("injected " + $name)
    }
}
