#!/usr/bin/env bash
set -euo pipefail
project_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
repair_root=${1:-/home/agentic/.cache/agentbuild-repair-20261221}
codex_binary=${AGENTBUILD_CODEX_BIN:-/opt/agentic/node/bin/codex}
model=${AGENTBUILD_MODEL:-gpt-6.3-astra}
cd "$project_root"
for trial in compile-conventional compile-enhanced semantic-enhanced semantic-conventional; do
  result="$repair_root/evidence/$trial"
  if [[ -e "$result" ]]; then
    python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["status"]=="VERIFIED_REPAIR" and d["model"]==sys.argv[2] and d["reasoning_effort"]=="medium" and d["max_attempts"]==2 and d["agent_timeout_seconds"]==120, d' "$result/summary.json" "$model"
    printf '%s: retained verified result\n' "$trial"
    continue
  fi
  arm=${trial##*-}
  python3 -m harness.codex_repair --case "$repair_root/cases/$trial.json" \
    --worktree "$repair_root/$trial" --results "$result" --arm "$arm" \
    --model "$model" --reasoning-effort medium --max-attempts 2 \
    --agent-timeout 120 --verification-timeout 900 --codex "$codex_binary" \
    > "$repair_root/$trial.launch.log" 2>&1
  printf '%s: completed\n' "$trial"
done
