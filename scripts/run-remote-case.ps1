param(
    [Parameter(Mandatory=$true)][ValidateSet('warm','uncached','unavailable')][string]$Mode,
    [string]$RunId = (Get-Date -Format 'yyyyMMddTHHmmss'),
    [string[]]$Target = @('//test/core/gprpp:time_test')
)
$ErrorActionPreference = 'Stop'
if ($RunId -notmatch '^[A-Za-z0-9_-]+$') { throw 'RunId must be a simple directory name.' }
foreach ($testTarget in $Target) {
    if ($testTarget -notmatch '^//[^\s():]*:[^\s():]+$') { throw 'Targets must be explicit Bazel test labels.' }
}
$repoRoot = Split-Path $PSScriptRoot -Parent
$identityFile = Join-Path $repoRoot 'infrastructure\buildbarn\config\toolchain.generated.json'
if (-not (Test-Path -LiteralPath $identityFile)) { throw 'Run start-buildbarn.ps1 first.' }
$identity = Get-Content -LiteralPath $identityFile -Raw | ConvertFrom-Json
$image = 'agentbuild/baseline:grpc-1.62.2-bazel-6.4.0'
$currentId = (& docker image inspect $image --format '{{.Id}}').Trim()
if ($LASTEXITCODE -ne 0 -or $currentId -ne $identity.imageId) { throw 'Toolchain changed; restart Buildbarn before this experiment.' }
$rawRoot = Join-Path $repoRoot 'results\raw'
New-Item -ItemType Directory -Force -Path $rawRoot | Out-Null
if (Test-Path -LiteralPath (Join-Path $rawRoot $RunId)) { throw 'Evidence directory exists. Choose a new RunId.' }
$endpoint = if ($Mode -eq 'unavailable') { 'grpc://127.0.0.1:1' } else { 'grpc://storage:8980' }
$caseArgs = @('--mode', $Mode, '--workload', '/work/grpc', '--results', "/results/$RunId",
    '--output-base', "/work/bazel-state/$RunId", '--image-id', $currentId, '--endpoint', $endpoint)
foreach ($testTarget in $Target) { $caseArgs += @('--target', $testTarget) }
# Reuse the already prepared, clean workload. Do not reset another active experiment.
& docker run --rm --init --name "agentbuild-workload-runner" --label org.agentbuild.project=agentbuild --memory 2g --cpus 2 --network agentbuild-buildbarn-202412_default --mount type=volume,source=agentbuild-baseline-work,target=/work --mount type=volume,source=agentbuild-bazel-cache,target=/root/.cache/bazel --mount "type=bind,source=$repoRoot,target=/agentbuild,readonly" --mount "type=bind,source=$rawRoot,target=/results" -w /agentbuild $image python3 -m harness.remote_case @caseArgs
if ($LASTEXITCODE -ne 0) { throw 'Remote case acceptance failed; raw evidence was retained.' }
