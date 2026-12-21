#!/usr/bin/env bash
set -euo pipefail
[[ $# == 4 || $# == 5 ]] || { echo 'usage: accept-native.sh WORKTREE EVIDENCE CASE_ID IMAGE_ID [EXPERIMENT_ROOT]' >&2; exit 2; }
repair_parent=$(realpath -e -- "${5:-/home/agentic/.cache/agentbuild-repair-20261221}")
[[ -d "$repair_parent" && "$repair_parent" != / ]] || { echo 'require a scoped existing experiment root' >&2; exit 2; }
worktree=$(realpath -e -- "$1")
evidence=$(realpath -e -- "$2")
case_id=$3
image_id=$4
[[ $case_id =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$ ]] || { echo 'invalid case ID' >&2; exit 2; }
[[ $image_id =~ ^sha256:[0-9a-f]{64}$ ]] || { echo 'invalid image ID' >&2; exit 2; }
[[ "$worktree" != "$repair_parent" && "$evidence" != "$repair_parent" ]] || { echo 'worktree and evidence must be descendants of experiment root' >&2; exit 2; }
case "$worktree/" in "$repair_parent/"*) ;; *) echo 'worktree escapes repair parent' >&2; exit 2;; esac
case "$evidence/" in "$repair_parent/"*) ;; *) echo 'evidence escapes repair parent' >&2; exit 2;; esac
case "$evidence/" in "$worktree/"*) echo 'evidence must be outside writable worktree' >&2; exit 2;; esac
[[ -f "$worktree/.git" && -d "$evidence" ]] || { echo 'require linked worktree and existing evidence directory' >&2; exit 2; }
[[ $(docker image inspect --format '{{.Id}}' "$image_id") == "$image_id" ]] || { echo 'Docker image ID mismatch' >&2; exit 2; }
container_name="agentbuild-accept-${case_id}-$$"
worktree_key=$(printf '%s' "$worktree" | sha256sum | cut -c1-12)
cleanup() { docker rm --force "$container_name" >/dev/null 2>&1 || true; }
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
docker create --name "$container_name" --label agentbuild.role=native-acceptance --label "agentbuild.case=$case_id" \
  --network agentbuild-buildbarn-202412_default --memory 2g --cpus 2 \
  --mount "type=bind,source=$repair_parent,target=$repair_parent" \
  --mount 'type=bind,source=/mnt/d/Projects/AgentBuild,target=/agentbuild,readonly' \
  --mount 'type=volume,source=agentbuild-native-work,target=/work' \
  --mount 'type=volume,source=agentbuild-bazel-cache,target=/root/.cache/bazel' \
  --workdir /agentbuild "$image_id" python3 -m harness.accept_grpc \
  --workload "$worktree" --evidence "$evidence" --output-base "/work/native-state/${case_id}-${worktree_key}" --image-id "$image_id" >/dev/null
docker start --attach "$container_name"
container_exit=$(docker inspect --format '{{.State.ExitCode}}' "$container_name")
exit "$container_exit"
