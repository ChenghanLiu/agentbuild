# Offline impact context, with Bazel retaining execution authority

Observed problem: compiler/test feedback identifies a failure but does not package its candidate validation scope for an external repair runner. Capturing the three-root action graph took 22.169 seconds. Its shared-header dependencies pass through Middleman producers; direct file-to-compile lookup misses them, while treating all 40 declared candidates as actual recompilation overstates observed work.

Bazel already discovers inputs, invalidates actions and schedules compilation. Buildbarn already provides remote workers and caches. A second compilation scheduler or cache engine would duplicate those systems. A custom validation scheduler is deferred because these experiments have not established a need for one.

The owned component imports a saved graph for conservative advisory impact and diagnostic context. Python binds it to actual configuration/toolchain fingerprints and graph bytes; C++20 traverses dependency sets and producer edges. Measured analysis cost was 1.727 seconds, including fresh context checks; the Debug/UBSan C++ CLI took 0.366 seconds. These are costs, not a proven optimization against an equivalent alternative.

Acceptance: cover the actual observed source/header compile outputs, preserve all affected candidate validation roots, and refuse targeted selection on stale/unknown/malformed input. These gates passed for the recorded workload. Risks remain: conservative over-selection, undeclared runtime dependencies, limited query scope and incomplete experiments. The tool stays in advisory mode; it cannot certify exact invalidation, omit required acceptance checks or declare an agent repair successful.
