# AgentBuild

Agent-aware build investigation and validation around real Bazel builds. Development is in progress; only executed experiments count as evidence.

## Reproduce the first baseline

Requirements: Docker Desktop using Linux containers, PowerShell, Git, network access, and approximately 3 GiB available memory. The initial host has 8 CPU cores and 16 GiB physical memory, with an 8 GiB WSL memory limit shared with other applications. Start with two jobs.

```powershell
./scripts/run-baseline.ps1
```

The script builds a digest-pinned Ubuntu 22.04 environment with Clang 14 and Bazel 6.4.0, fetches gRPC v1.62.2 at commit `96f984744fe728e196c11d33b91b022566c0d40f`, and runs the real `//test/core/gprpp:time_test` workload. Bazel fetches its dependencies; no third-party source is committed here. Upstream gRPC keeps its own language settings; owned systems components will use C++20.

Raw local output goes to ignored `results/raw/<run-id>/`. Source and build caches live in the Docker volume `agentbuild-baseline-work`, outside Git. Dependency acquisition is recorded separately from measured compilation. Cold/no-change/source-edit/header-edit runs retain commands, logs, build events, execution logs, profiles and action graph data. Mutations are temporary input-content changes, not evidence of a performance improvement or a semantic bug repair.

## Ownership and current scope

Bazel owns actual action-graph and execution semantics. Buildbarn will supply remote execution and shared content-addressable storage. AgentBuild owns experiment orchestration, analysis and independent verification; it does not implement either upstream system. Custom C++ components will be selected from observed workflow problems after the real baseline and remote-execution investigation.

Distributed compilation on two identifiable Buildbarn workers and shared-cache reuse are executed; see `docs/evidence.md` and the small summaries under `results/`. Workers are containers on one physical machine. Custom analysis, validation orchestration and Codex experiments remain separately gated. Swift Build research is a later project.

```powershell
./scripts/start-buildbarn.ps1
./scripts/run-remote.ps1 -RunId remote-new-cold
./scripts/run-remote-case.ps1 -Mode warm -RunId remote-new-warm
./scripts/run-remote-case.ps1 -Mode unavailable -RunId remote-new-negative
```

The first remote command requires an unprimed remote action cache for its strict uncached-compilation gate. For repeated compilation with an already primed cache, use `run-remote-case.ps1 -Mode uncached`; it bypasses action-result acceptance while retaining shared input blobs. Fresh cache namespaces and input-cache state must be recorded before calling an experiment cold.

## Owned impact analysis

The implemented C++20 component provides conservative dependency-impact context for external validation and diagnostics. It consumes real Bazel action data, traverses Middleman/producer edges and refuses unsafe targeted selection. The Python boundary binds snapshots to actual graph/configuration/toolchain fingerprints. It runs in advisory mode; Bazel remains the execution authority.

```powershell
./scripts/test-owned.ps1
./scripts/run-impact.ps1 -Operation capture -SnapshotId new-impact
./scripts/run-impact.ps1 -Operation analyze -SnapshotId new-impact -Changed src/core/lib/gprpp/time.cc
```

Snapshot capture/analysis costs are reported separately. Unknown inputs, stale fingerprints and unavailable metadata require full validation; malformed C++ input exits nonzero. Raw snapshots, dependencies and compiled products stay outside Git.
