param(
    [switch]$ValidateOnly,
    [ValidateRange(1024,65535)][int]$Port = 8980
)
$ErrorActionPreference = 'Stop'
$repository = Split-Path -Parent $PSScriptRoot
$deployment = Join-Path $repository 'infrastructure\buildbarn'
$composeFile = Join-Path $deployment 'compose.yaml'
$baselineImage = 'agentbuild/baseline:grpc-1.62.2-bazel-6.4.0'
$env:AGENTBUILD_REMOTE_PORT = "$Port"

& docker compose -f $composeFile config --quiet
if ($LASTEXITCODE -ne 0) { throw 'Compose configuration validation failed.' }
if ($ValidateOnly) {
    Write-Output 'Compose configuration validated. No services started.'
    exit 0
}

$imageId = & docker image inspect $baselineImage --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or -not $imageId) {
    throw 'Build and verify the pinned baseline image before starting remote execution.'
}
$imageId = $imageId.Trim()
$existingStorage = & docker compose -f $composeFile ps --status running -q storage
if (-not $existingStorage) {
    $listener = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    if ($listener) { throw "Port $Port is occupied. Choose a free -Port explicitly." }
}
$identity = [ordered]@{
    image = $baselineImage
    imageId = $imageId
    recordedAtUtc = (Get-Date).ToUniversalTime().ToString('o')
}
$utf8WithoutBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText(
    (Join-Path $deployment 'config\toolchain.generated.json'),
    (($identity | ConvertTo-Json) + "`n"),
    $utf8WithoutBom
)
$remoteFlags = @(
    "build:agentbuild-remote --remote_executor=grpc://localhost:$Port",
    'build:agentbuild-remote --remote_instance_name=agentbuild',
    'build:agentbuild-remote --remote_default_exec_properties=OSFamily=linux',
    "build:agentbuild-remote --remote_default_exec_properties=container-image=docker://$baselineImage",
    "build:agentbuild-remote --remote_default_exec_properties=agentbuild-image-id=$imageId",
    'build:agentbuild-remote --spawn_strategy=remote',
    'build:agentbuild-remote --noremote_local_fallback',
    'build:agentbuild-remote --remote_download_outputs=all',
    'build:agentbuild-remote --jobs=2'
)
[System.IO.File]::WriteAllText(
    (Join-Path $deployment 'remote.generated.bazelrc'),
    (($remoteFlags -join "`n") + "`n"),
    $utf8WithoutBom
)
& docker compose -f $composeFile up -d
if ($LASTEXITCODE -ne 0) { throw 'Buildbarn startup failed; inspect Compose logs.' }
Write-Output "Started isolated agentbuild-buildbarn-202412 services using baseline image $imageId."
Write-Output 'Startup alone is not remote compilation evidence; inspect logs and execute the real workload.'
