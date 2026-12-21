# Buildbarn lab deployment

Configuration patterns are adapted from Apache-2.0-licensed
[buildbarn/bb-deployments](https://github.com/buildbarn/bb-deployments/tree/eae07e972336ff6bbd470a994cbb3264a7e59692),
revision `eae07e972336ff6bbd470a994cbb3264a7e59692` (2024-12-19).
Copyright remains with the upstream authors; see `LICENSE.upstream`.
No upstream source checkout or binaries are committed here.

Pinned image versions and OCI index digests, inspected from GHCR:

| Component | Upstream tag | Digest |
|---|---|---|
| Storage | `20241212T082716Z-078d9d7` | `sha256:40b87afab3e20346fcbe703746262559209fa6f58793c839d9b402bc5cd2ef63` |
| Scheduler | `20241215T094620Z-d03d5e3` | `sha256:8cf7e2925b33070f63674eb34238c38713a8c44f9394c55cf7725b449ab12b32` |
| Worker | `20241215T094620Z-d03d5e3` | `sha256:8541814732aa0d45424f2be340e6aa67294580c13aa5a32ba25f933b60e578e3` |
| Runner installer | `20241215T094620Z-d03d5e3` | `sha256:45bab5921bb86d20b9f9814c56ecbebb1f9f5b1cf7de404513441c0e25b1d47f` |

This set is selected for the pinned Bazel 6.4.0 client. Its storage
[`capabilities/server.go`](https://github.com/buildbarn/bb-storage/blob/078d9d76e0f03cf20480f5e9afa76484f2701a30/pkg/capabilities/server.go)
advertises REAPI 2.0 through 2.3. The initial 2026 set rejected the real
Bazel 6.4.0 client because that scheduler required REAPI 2.3; the failed run is
retained rather than bypassing capability validation. The 2024 scheduler uses
`actionAndCommand` platform extraction to handle the client's Command platform.

Compose project `agentbuild-buildbarn-202412` deliberately uses a fresh namespace
for all named volumes. The incompatible 2026 chunk-storage state is not reused
or deleted. Do not mount those old volumes into these older binaries.

This is an unauthenticated local lab. Only the client endpoint is published,
on `127.0.0.1:8980` by default. No Portal/Postgres/FUSE service is needed.
One combined storage/frontend routes REAPI execution requests to the scheduler.
Both hardlinking workers share that storage and have distinct worker IDs and
separate named work volumes. Each has one execution slot. This is one physical
machine, not multi-machine scalability evidence.

The CAS has 1 GiB disk capacity and an 8 MiB key map. The action-cache store
are small. Storage has a 384 MiB container memory limit; it can evict data or
cause a capacity bottleneck on a larger workload. Worker file caches are 64 MiB.
Each runner is capped at 1 CPU/1 GiB; Docker resource limits are experimental
inputs and must be retained with results. Adjust only with a recorded rationale.

## Start after the baseline image and real baseline succeed

From the repository root:

```powershell
./scripts/start-buildbarn.ps1 -ValidateOnly
./scripts/start-buildbarn.ps1
docker compose -f infrastructure/buildbarn/compose.yaml ps
docker compose -f infrastructure/buildbarn/compose.yaml logs --no-color
```

The script refuses to start without the locally built baseline image and checks
port availability. It records the actual image ID, then generates ignored worker
identity and remote Bazel settings. Both runners use exactly that baseline image
tag/toolchain. The `agentbuild-image-id` execution property includes its actual
local image ID so rebuilding a mutable local tag changes action keys. This is
not a registry digest or a claim the image is published. Preserve the image ID
and build log; exporting a tag name alone does not reproduce its contents.

The generated Bazel settings have config name `agentbuild-remote`. Use
`--bazelrc=<path-to-remote.generated.bazelrc>` before the `test`/`build` command,
then `--config=agentbuild-remote`. For a Bazel client in another container on the
same Compose network, use endpoint `grpc://storage:8980`; for a Linux client
outside that network use its reachable host endpoint, not its own localhost.
Keep the exact generated execution properties. Remote flags alone do not make
a differently detected local compiler toolchain compatible with the runners.

Capture execution JSON, RPC logs, BEP, profiles, and worker/scheduler logs.
Require real compile actions from both worker IDs and an unreachable-endpoint
negative control. Cache hits cannot prove which workers compiled. Use a fresh
local output base to distinguish shared-cache reuse from Bazel's local state.

`docker compose -f infrastructure/buildbarn/compose.yaml down` stops the lab and
retains named volumes. No script here removes volumes. Do not use `down -v` for
routine restarts or overwrite unrelated Docker state. Failures and cache
evictions must be reported rather than hidden with local fallback.

Executed verification: `remote-002` compiled the real gRPC workload on both
workers (80 C++ compiles on worker-a, 105 on worker-b), with all ten tests passing.
Three fresh-client warm runs reused all 256 C++ compile/link action results with
zero C++ execution. The unreachable-executor control failed without local
execution. See `results/remote-002.json`, `results/remote-cases.json` and
`docs/evidence.md` for measured scope and retained negative bring-up results.
