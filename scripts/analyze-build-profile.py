"""Read actual Bazel/REAPI evidence; do not execute or alter a workload."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import gzip
import json
from pathlib import Path
import re
import statistics
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from harness import artifacts, baseline

UNITS_SOURCE = "https://github.com/bazelbuild/bazel/blob/50b61e38fb6eaa08a6c811a313824a59f1c2abbf/src/main/java/com/google/devtools/build/lib/profiler/TraceEvent.java"


def interval(record, start, end):
    times = record.get("timestamps", {})
    if start not in times or end not in times:
        return None
    duration = times[end]["unix_ns"] - times[start]["unix_ns"]
    if duration < 0:
        raise ValueError(f"Negative {start}/{end} interval")
    return duration / 1e9


def cache_observations(directory):
    records = json.loads((directory / "remote-metadata.json").read_text())["records"]
    counts = Counter(record["kind"] for record in records
        if record.get("method") == "build.bazel.remote.execution.v2.ActionCache/GetActionResult")
    hits, misses = counts["cache_hit"], counts["cache_miss"]
    return {"hits": hits, "misses": misses, "hit_rate": hits / (hits + misses) if hits + misses else None,
        "denominator": "Observed GetActionResult successful hit or NOT_FOUND response records; excludes CAS reads and ExecuteResponse caching."}


def analyze(directory, expected_compiles):
    metadata = json.loads((directory / "remote-metadata.json").read_text())
    execution = baseline.read_json_stream(directory / "execution.json")
    commands = [entry for entry in execution if entry.get("mnemonic") == "CppCompile" and entry.get("exitCode", 0) == 0]
    by_digest = {entry["digest"]["hash"]: entry for entry in commands}
    records = [record for record in metadata["records"] if record.get("kind") == "executed"
        and record.get("action_mnemonic") == "CppCompile" and record.get("exit_code") == 0]
    if len(commands) != expected_compiles or len(records) != expected_compiles or len(by_digest) != expected_compiles:
        raise ValueError("Unexpected compile counts or ambiguous execution digests")
    ranked = []
    for record in records:
        action_id = record["action_id"]
        if action_id != record["action_digest"]["hash"] or action_id not in by_digest:
            raise ValueError("RPC action_id does not match an actual execution-log digest")
        command = by_digest.pop(action_id)
        if command.get("runner") != "remote" or command.get("remoteCacheHit") or command.get("cacheHit"):
            raise ValueError("Expected an uncached remote compilation")
        args = command["commandArgs"]
        if "-c" not in args or args.index("-c") + 1 == len(args):
            raise ValueError("Actual compiler command has no source argument")
        rpc_ns = record["rpc_end"]["unix_ns"] - record["rpc_start"]["unix_ns"]
        if rpc_ns < 0 or record["execution_duration_ns"] < 0:
            raise ValueError("Negative RPC or worker execution duration")
        ranked.append({"source": args[args.index("-c") + 1], "target": record["target_id"],
            "worker": record["worker"], "action_digest": action_id,
            "worker_execution_seconds": record["execution_duration_ns"] / 1e9,
            "rpc_wall_seconds": rpc_ns / 1e9,
            "scheduler_queue_seconds": interval(record, "queued", "worker_start"),
            "input_fetch_seconds": interval(record, "input_fetch_start", "input_fetch_completed"),
            "output_upload_seconds": interval(record, "output_upload_start", "output_upload_completed")})
    if by_digest:
        raise ValueError("Unmatched C++ execution records")
    ranked.sort(key=lambda item: item["worker_execution_seconds"], reverse=True)
    stderr = (directory / "stderr.log").read_text()
    printed = re.findall(r"Elapsed time: ([0-9.]+)s, Critical Path: ([0-9.]+)s", stderr)
    if len(printed) != 1:
        raise ValueError("Expected one Bazel elapsed/critical-path report")
    elapsed, critical = map(float, printed[0])
    profile = json.loads(gzip.decompress((directory / "profile.json.gz").read_bytes()))
    if profile.get("otherData", {}).get("bazel_version") != "release 6.4.0":
        raise ValueError("Chrome trace does not identify the pinned Bazel release")
    components = [event for event in profile["traceEvents"] if event.get("cat") == "critical path component" and event.get("ph") == "X"]
    if not components or any(type(event.get("dur")) is not int or event["dur"] < 0 or type(event.get("ts")) is not int for event in components):
        raise ValueError("Invalid/missing Bazel critical-path trace components")
    component_sum = sum(event["dur"] for event in components) / 1e6
    if abs(component_sum - critical) > 0.011:
        raise ValueError("Trace component microseconds disagree with Bazel's rounded critical-path report")
    graph_path = directory.parent / "aquery/summary.json"
    graph = json.loads(graph_path.read_text()) if graph_path.exists() else None
    return {"matched_successful_remote_compiles": len(ranked), "join": "REAPI RequestMetadata.action_id == ExecuteRequest.action_digest.hash == SpawnExec.digest.hash; all compile records matched exactly once",
        "bazel_reported_elapsed_seconds": elapsed, "bazel_reported_critical_path_seconds": critical,
        "critical_path_source": "Bazel stderr and Bazel-supplied trace components; no AgentBuild dependency-path algorithm",
        "chrome_trace_units": {"ts": "microseconds", "dur": "microseconds", "validated_against_pinned_parser": UNITS_SOURCE,
            "critical_component_sum_seconds": component_sum},
        "critical_components": [{"name": event["name"], "duration_seconds": event["dur"] / 1e6} for event in components],
        "top_five_worker_compiles": ranked[:5],
        "worker_compile_counts": dict(Counter(item["worker"] for item in ranked)),
        "worker_compile_median_seconds": statistics.median(item["worker_execution_seconds"] for item in ranked),
        "worker_compile_interval_sum_seconds": sum(item["worker_execution_seconds"] for item in ranked),
        "interval_scope": "Worker execution, queue, fetch and upload are server timestamps; RPC wall is client-call elapsed time. Sums are overlapping work, not build wall time.",
        "observed_graph_counts": {key: graph[key] for key in ("action_count", "artifact_count", "dependency_set_count", "cpp_compile_count", "cpp_link_count")} if graph else None,
        "cache": cache_observations(directory)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cold", type=Path, default=ROOT / "results/raw/remote-002/cold")
    parser.add_argument("--warm", type=Path, default=ROOT / "results/raw/remote-warm-003/test")
    parser.add_argument("--output", type=Path, default=ROOT / "results/build-profile-001.json")
    parser.add_argument("--expected-compiles", type=int, default=185)
    args = parser.parse_args()
    report = analyze(args.cold, args.expected_compiles)
    report.update(status="ANALYZED_RETAINED_EVIDENCE", created_at_utc=datetime.now(timezone.utc).isoformat(),
        cold_directory=str(args.cold.resolve()), source_sha256=baseline.sha256(Path(__file__)),
        input_sha256={name: baseline.sha256(args.cold / name) for name in ("remote-metadata.json", "execution.json", "stderr.log", "profile.json.gz")},
        limitations=["One cold run, one physical Docker Desktop machine, two one-slot workers; not multi-machine scalability or statistical speedup evidence.",
            "Workers capped at one CPU/one GiB each; client jobs=2. Per-action duration includes these experimental resource constraints.",
            "Bazel elapsed time, its reported dependency critical path, and aggregate worker work are different measurements."])
    if args.warm.is_dir():
        report["warm_action_cache"] = cache_observations(args.warm)
        report["warm_directory"] = str(args.warm.resolve())
        report["warm_metadata_sha256"] = baseline.sha256(args.warm / "remote-metadata.json")
    slowest = report["top_five_worker_compiles"][0]
    report["observation"] = f"Among all {args.expected_compiles} matched successful remote compiles, {slowest['source']} had the longest worker execution ({slowest['worker_execution_seconds']:.6f}s). This ranks actual compile cost and does not establish an optimization benefit."
    artifacts.write_new_json(args.output, report)
    print(json.dumps({"output": str(args.output), "matched_compiles": report["matched_successful_remote_compiles"],
        "bazel_reported_critical_path_seconds": report["bazel_reported_critical_path_seconds"], "observation": report["observation"]}, indent=2))


if __name__ == "__main__":
    main()
