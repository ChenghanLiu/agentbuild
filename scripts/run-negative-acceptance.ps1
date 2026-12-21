param([string]$RunId='negative-acceptance-001')
$ErrorActionPreference='Stop'
if ($RunId -notmatch '^[A-Za-z0-9_-]+$') { throw 'Invalid evidence directory name.' }
$repoRoot=Split-Path $PSScriptRoot -Parent
$rawRoot=Join-Path $repoRoot 'results\raw'
$image='agentbuild/baseline:grpc-1.62.2-bazel-6.4.0'
$imageId=(& docker image inspect $image --format '{{.Id}}').Trim()
if ($LASTEXITCODE -ne 0) { throw 'Missing baseline image.' }
& docker run --rm --init --name "agentbuild-workload-runner" --label org.agentbuild.project=agentbuild --memory 2g --cpus 2 --network agentbuild-buildbarn-202412_default --mount type=volume,source=agentbuild-baseline-work,target=/work --mount type=volume,source=agentbuild-bazel-cache,target=/root/.cache/bazel --mount "type=bind,source=$repoRoot,target=/agentbuild,readonly" --mount "type=bind,source=$rawRoot,target=/results" -w /agentbuild $image python3 -m benchmarks.negative_acceptance --workload /work/grpc --results "/results/$RunId" --output-base "/work/bazel-state/$RunId" --image-id $imageId
if ($LASTEXITCODE -ne 0) { throw 'Negative acceptance verification failed; inspect retained summary and input restoration.' }
