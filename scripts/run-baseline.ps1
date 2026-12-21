param(
    [string]$RunId = (Get-Date -Format 'yyyyMMddTHHmmss'),
    [int]$Jobs = 2,
    [switch]$SkipImageBuild
)
$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path $PSScriptRoot -Parent
$image = 'agentbuild/baseline:grpc-1.62.2-bazel-6.4.0'
if ($Jobs -lt 1 -or $Jobs -gt 2) { throw 'Initial baseline supports one or two jobs on the inspected host.' }
if ($RunId -notmatch '^[A-Za-z0-9_-]+$') { throw 'RunId must be a simple directory name.' }
function Invoke-DockerChecked {
    param([string[]]$DockerArguments)
    & docker @DockerArguments
    if ($LASTEXITCODE -ne 0) { throw "Docker command failed: $($DockerArguments[0])" }
}
if (-not $SkipImageBuild) {
    Invoke-DockerChecked -DockerArguments @('build','-f',(Join-Path $repoRoot 'infrastructure\Dockerfile.baseline'),'-t',$image,$repoRoot)
}
$resultPath = Join-Path $repoRoot "results\raw\$RunId"
if (Test-Path -LiteralPath $resultPath) { throw 'Result directory already exists. Use a new RunId.' }
# The harness creates the run directory and refuses to replace evidence.
$rawRoot = Join-Path $repoRoot 'results\raw'
New-Item -ItemType Directory -Force -Path $rawRoot | Out-Null
$command = "bash /agentbuild/scripts/prepare-grpc.sh /work/grpc && python3 /agentbuild/harness/baseline.py --workload /work/grpc --results /results/$RunId --target //test/core/gprpp:time_test --source src/core/lib/gprpp/time.cc --header src/core/lib/gpr/useful.h --expected-revision 96f984744fe728e196c11d33b91b022566c0d40f --jobs $Jobs"
Invoke-DockerChecked -DockerArguments @('run','--rm','--init','--name',"agentbuild-workload-runner",'--label','org.agentbuild.project=agentbuild','--memory','3g','--cpus','2','--mount','type=volume,source=agentbuild-baseline-work,target=/work','--mount','type=volume,source=agentbuild-bazel-cache,target=/root/.cache/bazel','--mount',"type=bind,source=$repoRoot,target=/agentbuild,readonly",'--mount',"type=bind,source=$rawRoot,target=/results",$image,'bash','-lc',$command)
