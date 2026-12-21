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

Two Buildbarn worker/runner pairs were started, but service startup is not remote execution evidence. Initial registration rejected unsorted execution properties; the worker configuration was corrected to lexicographic order. The first remote attempt (`remote-001`) failed before compilation: Bazel `fetch` did not accept spawn-strategy flags and the selected newer Buildbarn server required REAPI >=2.3 while Bazel 6.4.0 advertises 2.0. Raw failure logs are retained. Compatible version selection and remote execution verification are in progress; no remote success is claimed here.
