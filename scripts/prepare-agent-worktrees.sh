#!/usr/bin/env bash
set -euo pipefail
experiment_root="${1:?Pass an absolute new Linux experiment directory}"
case "$experiment_root" in /*) ;; *) echo 'Require an absolute path' >&2; exit 2;; esac
if [[ -e "$experiment_root" ]]; then
    echo "Refusing to replace an existing experiment directory: $experiment_root" >&2
    exit 2
fi
mkdir -p "$experiment_root"
revision=96f984744fe728e196c11d33b91b022566c0d40f
git init "$experiment_root/upstream"
git -C "$experiment_root/upstream" remote add origin https://github.com/grpc/grpc.git
git -C "$experiment_root/upstream" fetch --depth 1 origin "$revision"
git -C "$experiment_root/upstream" checkout --detach "$revision"
for trial in compile-conventional compile-enhanced semantic-conventional semantic-enhanced; do
    git -C "$experiment_root/upstream" worktree add --detach "$experiment_root/$trial" "$revision"
done
printf 'Prepared isolated upstream worktrees at %s\n' "$experiment_root"
