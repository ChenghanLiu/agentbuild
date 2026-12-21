#!/usr/bin/env bash
set -euo pipefail
workload="${1:-/work/grpc}"
revision=96f984744fe728e196c11d33b91b022566c0d40f
if [[ ! -d "$workload/.git" ]]; then
    if [[ -e "$workload" ]]; then
        echo "Refusing to overwrite an existing non-repository: $workload" >&2
        exit 2
    fi
    git init "$workload"
    git -C "$workload" remote add origin https://github.com/grpc/grpc.git
fi
if [[ -n "$(git -C "$workload" status --porcelain)" ]]; then
    echo "Refusing to change a dirty upstream checkout" >&2
    exit 2
fi
git -C "$workload" fetch --depth 1 origin "$revision"
git -C "$workload" checkout --detach "$revision"
test "$(git -C "$workload" rev-parse HEAD)" = "$revision"
test "$(cat "$workload/.bazelversion")" = 6.4.0
git -C "$workload" submodule status
echo "Pinned upstream checkout ready: $revision"
