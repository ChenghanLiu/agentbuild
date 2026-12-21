param(
    [string]$RunId = (Get-Date -Format 'yyyyMMddTHHmmss'),
    [ValidateRange(1,2)][int]$Jobs = 2
)
$ErrorActionPreference = 'Stop'
if ($RunId -notmatch '^[A-Za-z0-9_-]+$') { throw 'RunId must be a simple directory name.' }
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
$remoteOptions = @(
    '--bazel-arg=--remote_executor=grpc://storage:8980',
    '--bazel-arg=--remote_instance_name=agentbuild',
    '--bazel-arg=--remote_default_exec_properties=OSFamily=linux',
    "--bazel-arg=--remote_default_exec_properties=agentbuild-image-id=$currentId",
    "--bazel-arg=--remote_default_exec_properties=container-image=docker://$image",
    '--bazel-arg=--spawn_strategy=remote',
    '--bazel-arg=--noremote_local_fallback',
    '--bazel-arg=--remote_download_outputs=all'
) -join ' '
$command = "bash /agentbuild/scripts/prepare-grpc.sh /work/grpc && python3 /agentbuild/harness/baseline.py --workload /work/grpc --results /results/$RunId --target //test/core/gprpp:time_test --source src/core/lib/gprpp/time.cc --header src/core/lib/gpr/useful.h --expected-revision 96f984744fe728e196c11d33b91b022566c0d40f --jobs $Jobs --remote-only $remoteOptions"
& docker run --rm --init --name "agentbuild-workload-runner" --label org.agentbuild.project=agentbuild --memory 2g --cpus 2 --network agentbuild-buildbarn-202412_default --mount type=volume,source=agentbuild-baseline-work,target=/work --mount type=volume,source=agentbuild-bazel-cache,target=/root/.cache/bazel --mount "type=bind,source=$repoRoot,target=/agentbuild,readonly" --mount "type=bind,source=$rawRoot,target=/results" $image bash -lc $command
if ($LASTEXITCODE -ne 0) { throw 'Remote experiment failed; raw logs were retained.' }
