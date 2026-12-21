# AgentBuild

Agent-aware build investigation and validation around real Bazel builds. Development is in progress; only executed experiments count as evidence.

## Reproduce the first baseline

Requirements: Docker Desktop using Linux containers, PowerShell, Git, network access, and approximately 3 GiB available memory. The initial host has 8 CPU cores and 16 GiB physical memory, with an 8 GiB WSL memory limit shared with other applications. Start with two jobs.

```powershell
./scripts/run-baseline.ps1
```

The script builds a digest-pinned Ubuntu 22.04 environment with Clang 14 and Bazel 6.4.0, fetches gRPC v1.62.2 at commit `96f984744fe728e196c11d33b91b022566c0d40f`, and runs the real `//test/core/gprpp:time_test` workload. Bazel fetches its dependencies; no third-party source is committed here. Upstream gRPC keeps its own language settings; owned systems components use C++20. Resolved packages and the actual local image ID are recorded with experiments; the Dockerfile alone does not promise bit-identical historical image bytes.

Raw local output goes to ignored `results/raw/<run-id>/`. Source and build caches live in the Docker volume `agentbuild-baseline-work`, outside Git. Dependency acquisition is recorded separately from measured compilation. Cold/no-change/source-edit/header-edit runs retain commands, logs, build events, execution logs, profiles and action graph data. Mutations are temporary input-content changes, not evidence of a performance improvement or a semantic bug repair.

## Ownership and current scope

Bazel owns actual action-graph and execution semantics. Buildbarn supplies remote execution and shared content-addressable storage. AgentBuild owns experiment orchestration, C++20 conservative impact analysis, profile/RPC analysis, independent output/test verification and a bounded native Codex repair harness.

Distributed compilation on two identifiable Buildbarn workers, shared-cache reuse, worker interruption/recovery and four independently verified native repairs are executed; see [the evidence notes](docs/evidence.md) and the small summaries under `results/`. Workers are containers on one physical machine. Custom validation scheduling/prioritization remains unimplemented because these workloads have not justified it. Swift Build research is a later project.

```powershell
./scripts/start-buildbarn.ps1
./scripts/run-remote.ps1 -RunId remote-new-cold
./scripts/run-remote-case.ps1 -Mode warm -RunId remote-new-warm
./scripts/run-remote-case.ps1 -Mode unavailable -RunId remote-new-negative
```

The first remote command requires an unprimed remote action cache for its strict uncached-compilation gate. For repeated compilation with an already primed cache, use `run-remote-case.ps1 -Mode uncached`; it bypasses action-result acceptance while retaining shared input blobs. Fresh cache namespaces and input-cache state must be recorded before calling an experiment cold.

The PowerShell workload entrypoints share the Docker container name `agentbuild-workload-runner`. A second launch fails before it can touch the shared checkout. Allow the active run to finish and inspect its restoration evidence before restarting; manually launched containers are outside this guard. Stop this lab without removing caches using `docker compose -f infrastructure/buildbarn/compose.yaml stop`.

## Owned impact analysis

The implemented C++20 component provides conservative dependency-impact context for external validation and diagnostics. It consumes real Bazel action data, traverses Middleman/producer edges and refuses unsafe targeted selection. The Python boundary binds snapshots to actual graph/configuration/toolchain fingerprints. It runs in advisory mode; Bazel remains the execution authority.

```powershell
./scripts/test-owned.ps1
./scripts/run-impact.ps1 -Operation capture -SnapshotId new-impact
./scripts/run-impact.ps1 -Operation analyze -SnapshotId new-impact -Changed src/core/lib/gprpp/time.cc
```

Snapshot capture/analysis costs are reported separately. Unknown inputs, stale fingerprints and unavailable metadata require full validation; malformed C++ input exits nonzero. Internal RC imports are fingerprinted recursively; external imports and unbound inherited action/test/repository environment settings are refused. Raw snapshots, dependencies and compiled products stay outside Git. The owned suite has 99 Python checks and 13 C++ tests under UBSan. GitHub Actions runs these owned checks in the same Docker environment; full gRPC/Buildbarn and authenticated Codex experiments run locally.

## Independent verification and native repair

`harness.artifacts` compares named live outputs against a pinned clean-reference manifest and rejects missing/corrupt files. Build success, executed tests and input provenance are separate gates. The recorded oracle matched 71 local/remote outputs and rejected both negative controls. Worker-loss injection and correlated upstream recovery are recorded separately.

The expanded generated-input experiment builds the real `messages_gen_proto` library and the original ten-case test target. A changed protobuf field regenerates and recompiles its C++ output; all four named generated/compiled artifacts match an independent fresh-output build with remote action-result reuse disabled. A separate flag probe retains normal caching. Actual missing-input and skipped-test controls are rejected, including a skipped test that Bazel itself reports as passing.

```powershell
./scripts/run-generated-probe.ps1 -RunId generated-new
./scripts/run-negative-acceptance.ps1 -RunId negative-new
```

Both probes restore tracked upstream bytes in `finally`, require a clean pinned checkout and retain failures. The generated probe's independent reference executed 482 C++ compiles and took 323.550 seconds on this host; reserve time and memory for real work. Shared input CAS may remain warm. See [the generated summary](results/generated-002.json) and [rejection controls](results/negative-acceptance-001.json) for the exact measured scope.

`harness.codex_repair` is a small bounded native CLI runner, with external acceptance criteria, isolated linked worktrees, protected tests/configuration and independent rebuilds. The pilot repaired two seeded faults in each feedback arm; it does not establish a general repair-efficiency gain. See `results/native-repair-001.json` and `docs/evidence.md`.

Repair experiments require the inspected WSL `Agentic-Dev` environment, native Codex authentication and the Buildbarn services. Use a new experiment directory beneath `/home/agentic/.cache/agentbuild-repair-20261221`, prepare linked worktrees with `scripts/prepare-agent-worktrees.sh`, seed paired cases with `benchmarks/prepare_repair_cases.py`, then run `benchmarks/run-native-pilot.sh`. Existing evidence is never overwritten. The scripts never copy authentication files into containers. Agent rollouts, workload checkouts and build products remain local and ignored by Git.
