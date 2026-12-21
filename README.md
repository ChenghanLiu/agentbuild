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

Distributed execution, custom graph analysis, validation scheduling and Codex experiments are not yet verified. Swift Build research is a separate later project.
