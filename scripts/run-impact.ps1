param(
    [ValidateSet('capture','analyze')][string]$Operation = 'capture',
    [string]$SnapshotId = 'impact-001',
    [string[]]$Changed = @('src/core/lib/gprpp/time.cc'),
    [string[]]$Target = @('//test/core/gprpp:time_test','//test/core/gprpp:bitset_test','//test/core/gprpp:table_test')
)
$ErrorActionPreference = 'Stop'
if ($SnapshotId -notmatch '^[A-Za-z0-9_-]+$') { throw 'Invalid snapshot name.' }
$repoRoot=Split-Path $PSScriptRoot -Parent
$image='agentbuild/baseline:grpc-1.62.2-bazel-6.4.0'
$imageId=(& docker image inspect $image --format '{{.Id}}').Trim()
if ($LASTEXITCODE -ne 0) { throw 'Baseline image is unavailable.' }
$rawRoot=Join-Path $repoRoot 'results\raw'
New-Item -ItemType Directory -Force -Path $rawRoot | Out-Null
$impactArgs=@($Operation,'--workload','/work/grpc','--snapshot',"/results/$SnapshotId",'--toolchain-id',$imageId,'--output-base',"/work/bazel-state/$SnapshotId",'--bazel-arg=--enable_bzlmod=false','--bazel-arg=--jobs=2','--bazel-arg=--local_ram_resources=1600')
foreach ($testTarget in $Target) { $impactArgs+=@('--target',$testTarget) }
if ($Operation -eq 'analyze') {
    $impactArgs+=@('--impact-bin','/build/agentbuild-impact')
    foreach ($inputPath in $Changed) { $impactArgs+=@('--changed',$inputPath) }
}
& docker run --rm --init --name agentbuild-workload-runner --memory 2g --cpus 2 --mount type=volume,source=agentbuild-baseline-work,target=/work --mount type=volume,source=agentbuild-bazel-cache,target=/root/.cache/bazel --mount type=volume,source=agentbuild-owned-cpp-build,target=/build --mount "type=bind,source=$repoRoot,target=/agentbuild,readonly" --mount "type=bind,source=$rawRoot,target=/results" -w /agentbuild $image python3 -m harness.impact_snapshot @impactArgs
if ($LASTEXITCODE -notin @(0,3)) { throw 'Graph capture/analysis refused its input.' }
