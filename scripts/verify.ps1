# Runs every check and prints a PASS/FAIL table. Nothing here sends anything.
$ErrorActionPreference = 'Continue'
Set-Location (Split-Path $PSScriptRoot -Parent)
$env:Path = "$env:USERPROFILE\.cargo\bin;$env:Path"
$env:QUEEN_DRY_RUN = '1'
$logs = Join-Path ([IO.Path]::GetTempPath()) "queen-verify-$PID"
New-Item -ItemType Directory -Force $logs | Out-Null

# Cargo steps share a build lock, so they form one chain; Python steps run beside it.
$rust = @(
    @('rust format', 'cargo fmt --check'),
    @('rust lint', 'cargo clippy --release --all-targets -- -D warnings'),
    @('rust tests', 'cargo test --release --no-fail-fast'),
    @('engine dry run', 'cargo run --release --quiet -- bench 8')
)
$python = @(
    @('python format', 'python -m ruff format --check .'),
    @('python lint', 'python -m ruff check .'),
    @('python types', 'python -m compileall -q lab bot pytests'),
    @('python tests', 'python -m pytest -q')
)
$runner = {
    param($steps, $dir, $logs)
    Set-Location $dir
    foreach ($s in $steps) {
        $log = Join-Path $logs (($s[0] -replace ' ', '-') + '.log')
        cmd /c "$($s[1]) > `"$log`" 2>&1"
        [pscustomobject]@{ Check = $s[0]; Result = $(if ($LASTEXITCODE -eq 0) { 'PASS' } else { 'FAIL' }); Log = $log }
    }
}
$jobs = @((Start-Job $runner -ArgumentList $rust, $PWD.Path, $logs), (Start-Job $runner -ArgumentList $python, $PWD.Path, $logs))
$results = $jobs | Wait-Job | Receive-Job | Select-Object Check, Result, Log

$tracked = git ls-files
$leak = ($tracked -contains '.env') -or [bool](git grep -lE '(lip_[A-Za-z0-9]{12,}|[0-9]{8,10}:AA[A-Za-z0-9_-]{30,})')
$results = @($results) + [pscustomobject]@{ Check = 'no secrets in git'; Result = $(if ($leak) { 'FAIL' } else { 'PASS' }); Log = '' }

$results | Format-Table Check, Result -AutoSize
$failed = @($results | Where-Object Result -eq 'FAIL')
foreach ($f in $failed) { if ($f.Log) { "--- $($f.Check)"; Get-Content $f.Log -Tail 40 } }
Remove-Item -Recurse -Force $logs
if ($failed.Count) { "VERIFY: FAIL"; exit 1 }
"VERIFY: PASS"
