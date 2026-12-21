# Executed evidence

## Local baseline: baseline-001

Pinned gRPC `96f984744fe728e196c11d33b91b022566c0d40f`, Bazel 6.4.0, Clang 14 and LLVM lld; target `//test/core/gprpp:time_test`. Ten real GoogleTest cases passed in each of six runs. Upstream revision and tracked file bytes were restored. Machine: 8 CPU cores, 16 GiB physical RAM, an 8 GiB WSL limit shared with existing applications; two build jobs, 3 GiB container limit.

| Condition | Wall seconds | C++ compiles |
|---|---:|---:|
| Cold local action/output state | 59.589 | 185 |
| No change | 8.919 | 0 |
| Source comment changed | 11.854 | 1 |
| Source restored | 9.782 | 1 |
| Shared-header comment changed | 11.214 | 5 |
| Header restored | 11.062 | 5 |

Single observations, including batch-mode Bazel startup; fetch/aquery excluded. No optimization or scalability claim. The cold build executed 71 links in addition to 185 compiles. The real configured graph contained 825 actions and 1,608 artifacts. Raw commands, stdout/stderr, BEP, profiles, compiler/linker commands and spawn logs remain in ignored `results/raw/baseline-001`; `results/baseline-001.json` retains measured summaries and raw-file hashes.

## Investigation findings

The shared header reaches compile inputs through a `Middleman` producer. A direct compile-input lookup is insufficient. Conservative reachability predicts 38 candidate compiles, while Bazel's include-aware execution rebuilt 5. Candidate impact and actual execution must be reported separately. One validation root does not establish a need for a new scheduler or any selection savings.

## Remote bring-up

Initial registration rejected unsorted execution properties; the worker configuration was corrected to lexicographic order. The first remote attempt (`remote-001`) failed before compilation: Bazel `fetch` did not accept spawn-strategy flags and the selected newer Buildbarn server required REAPI >=2.3 while Bazel 6.4.0 advertises 2.0. Raw failure logs are retained. The deployment was replaced with an immutable December 2024 set supporting REAPI 2.0-2.3, in a new namespace with fresh volumes; incompatible old state was preserved.

## Verified distributed execution and shared caching

`remote-002` passed all six scenarios and all ten original tests per scenario. The cold run took 55.222 seconds and executed 185 compiles, 71 links and one TestRunner remotely. RPC execution metadata proves 80 compiles on worker-a and 105 on worker-b. No local C++ runner was accepted. This validates two workers on one machine, not multi-machine scale. Transport/client CPU allocations differ from the local-only configuration; these single cold observations do not establish a speedup.

Three subsequent warm runs used separate fresh local output bases and the same primed shared cache. All 256 C++ compile/link results were remote cache hits; zero C++ actions executed, while the original tests executed remotely again. Wall times were 29.645, 19.089 and 17.745 seconds (median 19.089). Variability and upstream Bazel/Buildbarn caching benefits must remain separate from owned AgentBuild value.

`remote-unavailable-001` used an unreachable executor with fallback disabled. The command failed with an actual connection error and zero execution; the harness accepted this only as an expected negative control. Raw logs, configuration, profiles, BEP and RPC streams are local; `results/remote-cases.json` defines the action-cache lookup denominator and retains measured summaries.

The first spawn parser counted a legacy `cacheHit` field; actual Bazel 6.4 uses `remoteCacheHit`. The parser was corrected and regression-tested from the observed schema. Cache claims above are independently supported by runner names and RPC action-result records, rather than the earlier generic counter.

## Owned C++20 impact analysis

The C++ importer expands dependency sets and artifact producers, including Middleman nodes. It rejects malformed/cyclic graphs and requests full validation for unknown inputs, changed generated outputs, stale metadata or no reachable test. Thirteen GoogleTests pass under Clang 14 UBSan. The Python snapshot boundary records graph hashes and actual tool/configuration fingerprints, recomputes current context and isolates verified graph bytes before calling C++; 24 boundary tests pass.

A real three-root snapshot (`time_test`, `bitset_test`, `table_test`) required 22.169 seconds to capture. Source impact identified one candidate compile and only `time_test`; the shared header identified 40 candidate compiles and all three roots. Source analysis took 1.727 seconds including fresh context checks; the Debug/UBSan C++ CLI portion was 0.366 seconds. These are measured costs, not an optimization claim. Graph enrichment is separate from agent feedback timings. Actual observed time_test rebuild outputs are covered by these conservative candidates. See `results/impact-001.json`.

Review found that inherited environment settings and recursively imported RC files could escape the original fingerprint. The boundary now refuses unbound inherited action/test/repository environment settings and external RC imports, fingerprints internal imports of any filename extension and records missing optional imports. A refreshed real snapshot under this policy (`impact-002`) took 23.115 seconds; source/header analysis took 1.868/1.784 seconds and retained the same one/40 candidate selections. These refreshed costs do not replace the older context costs used by the native pilot.

No custom compilation scheduler was added: Bazel already supplies it. A custom validation scheduler has not yet been justified by observed independent workloads and remains unimplemented.

## Failure recovery and independent output checks

`worker-failure-001` disabled remote result reuse, then forcibly stopped only worker-a and runner-a during real compilation. The recorded C++ action returned REAPI status 14 on worker-a and the same action succeeded on worker-b 1.003 seconds after the failed response. All three real test targets passed after 187 remote compiles; worker-a was restored. Total run time was 76.291 seconds. This is one observed upstream Bazel/Buildbarn recovery, not custom scheduler recovery or a general availability guarantee. `results/worker-recovery-001.json` correlates the exact action IDs.

The independent oracle checked 256 matching compile/link recipes, then compared all 71 linked outputs from independent local state against remote incremental-restored state. Both sides had uncached passing BEP evidence and ten executed GoogleTests. All bytes matched. Corrupting a copied binary and removing a copied library were rejected, then restored and rechecked. The initial negative-control setup hit read-only copied file modes; that failed attempt was retained, and copying bytes into writable experiment copies fixed the setup. No Bazel output or CAS was modified. Scope is restored original source/header equivalence; the semantic generated-input comparison below is separate. Reference and candidate roots must resolve to different directories, including through symlink aliases.

## Generated inputs, flags and rejection controls

The workload was expanded to `//src/proto/grpc/testing:messages_gen_proto` alongside the original `time_test`. A temporary unused `int32` field with tag 50000 in `SimpleRequest` changed real protobuf input. The first bootstrap (`generated-001`) passed the actual build and ten tests after 297 new C++ compilations, but the collector correctly failed because its assumed flat output path did not match Bazel's nested virtual-import layout. That failure remains retained. The collector now derives named outputs from actual GenProto execution records and has seven regression tests.

`generated-002` passed all five stages. Every stage executed the original ten tests with zero skips; all C++ execution was remote with local fallback disabled.

| Condition | Wall seconds | Actually executed C++ compiles |
|---|---:|---:|
| Primed baseline | 24.029 | 0 |
| Protobuf field change | 13.225 | 1 |
| Independent fresh-output reference | 323.550 | 482 |
| Compiler flag change | 54.689 | 186 |
| Original input/flag restored | 12.656 | 0 |

The input mutation executed Genrule, GenProto, compilation and linking/archive actions. The changed generated `.pb.cc`, `.pb.h`, static library and shared library matched the four named outputs from the independent reference exactly. That reference disabled remote action-result acceptance; shared input CAS and page caches could remain warm. The flag stage retained normal caching and actual remote compile commands contain `-DAGENTBUILD_FLAG_PROBE=1`; recompilation was not forced by disabling cache reuse. Source bytes and tracked Git state were restored. These single observations establish invalidation and scoped byte equivalence, not a speedup or a proof of all protobuf semantics. See `results/generated-002.json`.

`negative-acceptance-001` primed good outputs, removed `time.cc` and confirmed the existing old binary could not make acceptance pass. It then restored source and injected one real `GTEST_SKIP`: Bazel and BEP reported PASSED, but the independent XML gate rejected nonzero skipped tests. After restoring original source/test bytes, all ten tests passed again. The missing-input and skipped-test cases took 9.294/10.997 seconds; the restored control took 9.389 seconds. Original acceptance criteria were never relaxed. See `results/negative-acceptance-001.json`.

## Measured profile and final boundary checks

`build-profile-001` joined all 185 cold remote compile command digests to successful worker execution metadata. `gtest.cc` was the longest worker compile at 2.375 seconds; `time_test.cc` followed at 1.634 seconds. Bazel reported a 3.640-second dependency critical path and 53.204-second elapsed time. Trace durations are microseconds; critical components sum to 3.640991 seconds. Aggregate worker work, client wall time and dependency critical path are different measurements. This is analysis of upstream measurements, with no custom critical-path algorithm or optimization claim.

The final owned suite passes 99 pytest checks and 13 Clang 14 UBSan GoogleTests. Additional review fixed process-group cleanup when a leader exits before its descendants, canonicalized trusted acceptance roots, and rejected identical artifact-comparison roots. The shared-checkout PowerShell launchers use one atomic Docker container-name guard; an actual collision was rejected without disturbing the active controller, and analysis succeeded after release (`results/launcher-lock-001.json`). Direct manual containers are outside that guard. Raw artifacts, source checkouts, toolchains, credentials and private resume documents remain outside Git. Hosted CI runs the owned suites; real distributed and authenticated native experiments remain local.

## Native Codex repair pilot

Native CLI 0.172.0, signed-in ChatGPT authentication, explicitly selected discovered default `gpt-6.3-astra`, medium reasoning. Two synthetic faults in real gRPC `time.cc` were paired across conventional raw compiler/test feedback and enhanced raw feedback plus advisory dependency context. Both arms repaired both faults on the first attempt (2/2 each). Every repair passed the original ten tests with zero skips, uncached BEP evidence, pinned HEAD and protected test/config hashes. Agent self-reports were insufficient.

Budgets matched: at most two attempts, 120 seconds per agent invocation and 900 seconds per independent verification. Order was compile/control, compile/enhanced, semantic/enhanced, semantic/control. Native CLI token usage, agent time, feedback acquisition and post-repair verification are reported in `results/native-repair-001.json`. Enhanced graph context was precomputed and advisory; acceptance always executed the full original target. Graph capture/analysis costs are reported separately. One trial per fault/arm and varying startup/cache/tool trajectories prevent a general efficiency or end-to-end speedup claim. Authentication files and raw agent rollouts are never committed.
