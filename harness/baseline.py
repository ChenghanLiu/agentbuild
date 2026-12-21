"""Run and retain a real Bazel C++ incremental-build experiment.

The workload checkout and Bazel output base are external to AgentBuild's source.
No result is accepted without successful, non-cached test evidence in the BEP.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import sys
import time
from typing import Iterator


class VerificationError(RuntimeError):
    """Retained evidence does not establish successful execution."""


FETCH_OPTIONS = {
    "--repository_cache", "--distdir", "--override_repository", "--repo_env",
    "--experimental_repository_cache_hardlinks", "--experimental_repository_downloader_retries",
    "--experimental_downloader_config", "--repository_disable_download",
}


def fetch_options(options: list[str]) -> list[str]:
    """Fetch has its own option set and must never initialize a remote executor."""
    return [option for option in options if option.split("=", 1)[0] in FETCH_OPTIONS]


def graph_options(options: list[str]) -> list[str]:
    """Keep configuration/toolchain options while avoiding execution connections."""
    runtime_options = {
        "--remote_executor", "--remote_cache", "--remote_grpc_log", "--remote_bytestream_uri_prefix",
        "--spawn_strategy", "--strategy", "--strategy_regexp", "--remote_local_fallback", "--noremote_local_fallback",
    }
    return [option for option in options if option.split("=", 1)[0] not in runtime_options]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def git(workload: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(workload), *args], text=True, encoding="utf-8"
    ).strip()


def implementation_evidence() -> dict:
    """Identify the actual executing source, even in an uncommitted checkout."""
    source = Path(__file__).resolve()
    root = source.parents[1]
    evidence = {"source": str(source), "source_sha256": sha256(source), "repository": str(root)}
    try:
        # Docker's bind-mounted checkout can have another numeric owner. Trust
        # this exact path for these read-only calls, never a global wildcard.
        command = ["git", "-c", f"safe.directory={root}", "-C", str(root)]
        evidence["git_head"] = subprocess.check_output(command + ["rev-parse", "HEAD"], text=True, stderr=subprocess.PIPE).strip()
        evidence["git_status_porcelain"] = subprocess.check_output(command + ["status", "--porcelain", "--untracked-files=all"], text=True, stderr=subprocess.PIPE).strip()
        evidence["git_dirty"] = bool(evidence["git_status_porcelain"])
    except (OSError, subprocess.SubprocessError) as exc:
        evidence["git_error"] = str(exc)
    return evidence


def execute_logged(argv: list[str], *, cwd: Path, stdout, stderr, timeout: float) -> int:
    """Bound a command and reap its process group on failure or cancellation."""
    options = {"start_new_session": True} if os.name == "posix" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    process = subprocess.Popen(argv, cwd=cwd, stdout=stdout, stderr=stderr, **options)

    def kill_tree() -> None:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif process.poll() is None:
            # No shell interpolation: /T limits cleanup to this command's tree.
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)

    try:
        return process.wait(timeout=timeout)
    except BaseException:
        kill_tree()
        raise


def workload_file(workload: Path, relative: str) -> Path:
    candidate = (workload / relative).resolve()
    if not candidate.is_relative_to(workload.resolve()) or not candidate.is_file():
        raise VerificationError(f"Mutation input is not a file inside the workload: {relative}")
    git(workload, "ls-files", "--error-unmatch", "--", relative)
    return candidate


@contextmanager
def comment_mutation(path: Path, description: str) -> Iterator[dict[str, str]]:
    """Restore exact bytes even when compilation or evidence validation fails."""
    before = path.read_bytes()
    original_hash = hashlib.sha256(before).hexdigest()
    marker = f"\n// AgentBuild {description} incremental-build probe; no semantic change.\n"
    try:
        path.write_bytes(before + marker.encode("utf-8"))
        yield {"before_sha256": original_hash, "mutated_sha256": sha256(path)}
    finally:
        path.write_bytes(before)
        if sha256(path) != original_hash:
            raise VerificationError(f"Could not restore mutation input: {path}")


def verify_bep(path: Path, target: str) -> dict[str, object]:
    if not path.is_file():
        raise VerificationError("Bazel did not produce a build event file")
    events = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                events.append(json.loads(line))
    except (ValueError, OSError) as exc:
        raise VerificationError(f"Invalid build event JSON: {exc}") from exc
    finished = [e["finished"] for e in events if "finished" in e]
    if len(finished) != 1:
        raise VerificationError("Expected exactly one buildFinished event")
    end = finished[0]
    if end.get("overallSuccess") is not True or end.get("exitCode", {}).get("code", 0) != 0:
        raise VerificationError("Build event stream does not report a successful build")
    summaries = [
        e["testSummary"] for e in events
        if e.get("id", {}).get("testSummary", {}).get("label") == target
        and "testSummary" in e
    ]
    results = [
        e["testResult"] for e in events
        if e.get("id", {}).get("testResult", {}).get("label") == target
        and "testResult" in e
    ]
    if len(summaries) != 1 or not results:
        raise VerificationError(f"Missing executed test result/summary for {target}")
    for summary in summaries:
        if summary.get("overallStatus") != "PASSED" or int(summary.get("totalRunCount", 0)) < 1:
            raise VerificationError(f"Test summary did not pass: {summary}")
    for result in results:
        if result.get("status") != "PASSED":
            raise VerificationError(f"Test attempt did not pass: {result.get('status')}")
        if result.get("cachedLocally") or result.get("cachedRemotely"):
            raise VerificationError("Test result was cached despite --nocache_test_results")
    if int(summaries[0]["totalRunCount"]) != len(results):
        raise VerificationError("Test summary count does not match retained test attempts")
    return {
        "target": target, "test_attempts": len(results),
        "test_summary_count": len(summaries), "status": "PASSED",
        "test_results_cached": False,
    }


def read_json_stream(path: Path) -> list[dict]:
    """Bazel 6 spawn logs contain concatenated JSON messages, not one array."""
    decoder = json.JSONDecoder()
    text = path.read_text(encoding="utf-8")
    offset = 0
    items = []
    while offset < len(text):
        while offset < len(text) and text[offset].isspace():
            offset += 1
        if offset == len(text):
            break
        value, offset = decoder.raw_decode(text, offset)
        items.extend(value if isinstance(value, list) else [value])
    if any(not isinstance(item, dict) for item in items):
        raise VerificationError("Execution log contains a non-object message")
    return items


def execution_metrics(path: Path, *, remote_only: bool = False) -> dict[str, object]:
    if not path.is_file():
        raise VerificationError("Bazel did not produce an execution log")
    entries = read_json_stream(path)
    cpp_entries = [entry for entry in entries if entry.get("mnemonic") in {"CppCompile", "CppLink"}]
    remote_cpp = [entry for entry in cpp_entries if entry.get("runner") in {"remote", "remote cache hit"}]
    if remote_only and len(remote_cpp) != len(cpp_entries):
        rejected = Counter(entry.get("runner", "unknown") for entry in cpp_entries if entry not in remote_cpp)
        raise VerificationError(f"Remote-only C++ execution used an unverified/local runner: {dict(rejected)}")
    return {
        "spawn_entries": len(entries),
        "mnemonics": dict(Counter(e.get("mnemonic", "unknown") for e in entries)),
        "runners": dict(Counter(e.get("runner", "unknown") for e in entries)),
        "reported_cache_hits": sum(bool(e.get("remoteCacheHit") or e.get("cacheHit")) for e in entries),
        "failed_spawn_entries": sum(int(e.get("exitCode", 0)) != 0 for e in entries),
        "remote_cpp_spawn_entries": len(remote_cpp),
        "remote_cpp_uncached_entries": sum(not (entry.get("remoteCacheHit") or entry.get("cacheHit")) and entry.get("runner") == "remote" for entry in remote_cpp),
        "remote_only_enforced": remote_only,
        "scope": "Bazel spawn execution log; not all analysis/cache decisions are spawn entries",
    }


def artifact_paths(graph: dict) -> dict[str, str]:
    fragments = {str(f["id"]): f for f in graph.get("pathFragments", [])}
    resolved: dict[str, str] = {}

    def resolve(fragment_id: str, active: set[str]) -> str:
        if fragment_id in resolved:
            return resolved[fragment_id]
        if fragment_id in active or fragment_id not in fragments:
            raise VerificationError("Malformed/cyclic aquery path fragments")
        fragment = fragments[fragment_id]
        parent = str(fragment.get("parentId", "0"))
        prefix = resolve(parent, active | {fragment_id}) + "/" if parent != "0" else ""
        resolved[fragment_id] = prefix + fragment["label"]
        return resolved[fragment_id]

    paths = {}
    for artifact in graph.get("artifacts", []):
        key = str(artifact["id"])
        if "pathFragmentId" in artifact:
            paths[key] = resolve(str(artifact["pathFragmentId"]), set())
        elif "execPath" in artifact:
            paths[key] = artifact["execPath"]
    return paths


def summarize_aquery(path: Path, required_inputs: list[str]) -> dict:
    graph = json.loads(path.read_text(encoding="utf-8"))
    paths = artifact_paths(graph)
    missing = sorted(set(required_inputs) - set(paths.values()))
    if missing:
        raise VerificationError(f"Mutation inputs not in the observed action graph: {missing}")
    actions = graph.get("actions", [])
    compile_actions = [a for a in actions if a.get("mnemonic") == "CppCompile"]
    link_actions = [a for a in actions if a.get("mnemonic") == "CppLink"]
    if not compile_actions or not link_actions:
        raise VerificationError("Action graph must contain actual CppCompile and CppLink actions")
    dependency_sets = {str(item["id"]): item for item in graph.get("depSetOfFiles", [])}
    resolved: dict[str, set[str]] = {}

    def inputs(set_id: str, active: set[str]) -> set[str]:
        if set_id in resolved:
            return resolved[set_id]
        if set_id in active or set_id not in dependency_sets:
            raise VerificationError("Malformed/cyclic aquery input dependency sets")
        item = dependency_sets[set_id]
        artifact_ids = set(map(str, item.get("directArtifactIds", [])))
        if artifact_ids - paths.keys():
            raise VerificationError("Aquery dependency references a missing artifact")
        for child in item.get("transitiveDepSetIds", []):
            artifact_ids.update(inputs(str(child), active | {set_id}))
        resolved[set_id] = artifact_ids
        return artifact_ids

    producers = {}
    for action in actions:
        for artifact_id in action.get("outputIds", []):
            producers[str(artifact_id)] = action
    expanded: dict[str, set[str]] = {}

    def expand(artifact_id: str, active: set[str]) -> set[str]:
        # Bazel 6 uses Middleman artifacts to compress header dependencies.
        # Their input dependencies are producer-action edges, not nested dep sets.
        if artifact_id in expanded:
            return expanded[artifact_id]
        if artifact_id in active:
            raise VerificationError("Cyclic aquery producer dependencies")
        result = {artifact_id}
        producer = producers.get(artifact_id, {})
        for set_id in producer.get("inputDepSetIds", []):
            for parent_id in inputs(str(set_id), set()):
                result.update(expand(parent_id, active | {artifact_id}))
        expanded[artifact_id] = result
        return result

    consumers = {name: 0 for name in required_inputs}
    for action in compile_actions:
        used = set()
        for set_id in action.get("inputDepSetIds", []):
            for artifact_id in inputs(str(set_id), set()):
                used.update(expand(artifact_id, set()))
        input_paths = {paths[artifact_id] for artifact_id in used}
        for name in required_inputs:
            consumers[name] += name in input_paths
    if any(count == 0 for count in consumers.values()):
        raise VerificationError(f"Mutation inputs must be transitive CppCompile inputs: {consumers}")
    return {
        "action_count": len(actions), "artifact_count": len(paths),
        "dependency_set_count": len(graph.get("depSetOfFiles", [])),
        "mnemonics": dict(Counter(a.get("mnemonic", "unknown") for a in actions)),
        "cpp_compile_count": len(compile_actions), "cpp_link_count": len(link_actions),
        "sample_compile_command": compile_actions[0].get("arguments", []),
        "sample_link_command": link_actions[0].get("arguments", []),
        "mutation_inputs_present": required_inputs,
        "mutation_input_compile_consumers": consumers,
    }


class Runner:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.workload = args.workload.resolve()
        self.results = args.results.resolve()
        self.output_base = (args.output_base or self.workload.parent / "bazel-state" / self.results.name).resolve()
        self.startup = [args.bazel, "--batch", "--host_jvm_args=-Xmx512m", f"--output_base={self.output_base}"]
        self.common = [
            "--enable_bzlmod=false", f"--jobs={args.jobs}",
            f"--local_cpu_resources={args.jobs}", f"--local_ram_resources={args.ram_mb}",
            "--color=no", "--curses=no", *args.bazel_arg,
        ]
        self.graph_common = [
            "--enable_bzlmod=false", f"--jobs={args.jobs}",
            f"--local_cpu_resources={args.jobs}", f"--local_ram_resources={args.ram_mb}",
            "--color=no", "--curses=no", *graph_options(args.bazel_arg),
        ]
        self.summary: dict = {"status": "RUNNING", "runs": []}

    def command(self, name: str, argv: list[str], *, stdout_path: Path | None = None) -> dict:
        directory = self.results / name
        directory.mkdir(exist_ok=False)
        stdout_path = stdout_path or directory / "stdout.log"
        stderr_path = directory / "stderr.log"
        info = {
            "argv": argv, "cwd": str(self.workload),
            "started_at_utc": datetime.now(timezone.utc).isoformat(),
            "stdout": str(stdout_path.relative_to(self.results)),
            "stderr": str(stderr_path.relative_to(self.results)),
            "timeout_seconds": self.args.command_timeout_seconds,
        }
        write_json(directory / "command.json", info)
        started = time.perf_counter()
        try:
            with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
                returncode = execute_logged(argv, cwd=self.workload, stdout=stdout, stderr=stderr, timeout=self.args.command_timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            info.update(status="TIMEOUT", wall_seconds=time.perf_counter()-started)
            write_json(directory / "command.json", info)
            raise VerificationError(f"{name} exceeded {self.args.command_timeout_seconds}s; process tree terminated") from exc
        info.update(returncode=returncode, wall_seconds=time.perf_counter()-started)
        write_json(directory / "command.json", info)
        if returncode:
            raise VerificationError(f"{name} failed with exit {returncode}; inspect {stderr_path}")
        return info

    def test(self, name: str, mutation: dict | None = None) -> dict:
        directory = self.results / name
        command = self.startup + ["test", *self.common,
            "--nocache_test_results", "--test_output=all",
            f"--build_event_json_file={directory / 'bep.jsonl'}",
            f"--execution_log_json_file={directory / 'execution.json'}",
            f"--profile={directory / 'profile.json.gz'}", self.args.target]
        if self.args.remote_only:
            command.insert(-1, f"--remote_grpc_log={directory / 'remote-grpc.bin'}")
        info = self.command(name, command)
        evidence = verify_bep(directory / "bep.jsonl", self.args.target)
        metrics = execution_metrics(directory / "execution.json", remote_only=self.args.remote_only)
        if mutation and metrics["mnemonics"].get("CppCompile", 0) == 0:
            raise VerificationError(f"{name}: mutation caused no observed CppCompile spawn")
        if self.args.remote_only and name == "cold" and metrics["remote_cpp_uncached_entries"] == 0:
            raise VerificationError("Remote-only cold run has no observed uncached remote C++ execution")
        info.update(test_evidence=evidence, execution=metrics, mutation=mutation)
        write_json(directory / "verified.json", info)
        self.summary["runs"].append(dict(name=name, **info))
        write_json(self.results / "summary.json", self.summary)
        print(f"{name}: PASSED, {info['wall_seconds']:.3f}s, {metrics['mnemonics']}", flush=True)
        return info

    def run(self) -> int:
        self.results.mkdir(parents=True, exist_ok=False)
        revision = git(self.workload, "rev-parse", "HEAD")
        dirty = git(self.workload, "status", "--porcelain", "--untracked-files=no")
        self.summary.update(workload=str(self.workload), revision=revision, target=self.args.target,
            source=self.args.source, header=self.args.header, output_base=str(self.output_base),
            jobs=self.args.jobs, local_ram_mb=self.args.ram_mb,
            remote_only=self.args.remote_only,
            measurement_scope="Fetch and action-query setup excluded; each build includes batch-mode Bazel startup. Cold means fresh local action/output state, not a cold OS page cache.",
            environment=dict(platform=platform.platform(), python=sys.version, logical_cpus=os.cpu_count(),
                implementation=implementation_evidence()))
        write_json(self.results / "summary.json", self.summary)
        try:
            if dirty:
                raise VerificationError(f"Workload has modified tracked files: {dirty}")
            if self.args.expected_revision and revision != self.args.expected_revision:
                raise VerificationError(f"Expected revision {self.args.expected_revision}, got {revision}")
            expected_bazel = (self.workload / ".bazelversion").read_text().strip()
            if expected_bazel != self.args.expected_bazel_version:
                raise VerificationError(f"Workload requests Bazel {expected_bazel}, expected {self.args.expected_bazel_version}")
            if self.output_base.exists() and any(self.output_base.iterdir()):
                raise VerificationError("Cold-build output base already contains state; choose a new --output-base")
            source = workload_file(self.workload, self.args.source)
            header = workload_file(self.workload, self.args.header)
            if source == header:
                raise VerificationError("Source and header must be different files")
            self.summary["original_input_sha256"]={self.args.source:sha256(source),self.args.header:sha256(header)}
            version=self.command("version",self.startup+["version","--gnu_format"])
            if not re.search(r"\bbazel\s+"+re.escape(expected_bazel)+r"\b",(self.results/"version"/"stdout.log").read_text()):
                raise VerificationError("Executed Bazel version does not match pinned workload version")
            self.command("fetch",self.startup+["fetch","--enable_bzlmod=false",*fetch_options(self.args.bazel_arg),self.args.target])
            graph_path=self.results/"aquery"/"graph.json"
            self.command("aquery",self.startup+["aquery",*self.graph_common,"--output=jsonproto","--include_artifacts=true","--include_commandline=true",f"deps({self.args.target})"],stdout_path=graph_path)
            self.summary["graph"]=summarize_aquery(graph_path,[self.args.source,self.args.header])
            write_json(self.results/"aquery"/"summary.json",self.summary["graph"])
            self.test("cold")
            self.test("no_change")
            with comment_mutation(source,"source") as mutation:
                self.test("source_change",dict(path=self.args.source,**mutation))
            # Restore/rebuild before measuring the header change, so that it is a
            # single-variable experiment rather than a simultaneous source revert.
            self.test("source_restored")
            with comment_mutation(header,"header") as mutation:
                self.test("header_change",dict(path=self.args.header,**mutation))
            self.test("header_restored")
            self.summary["status"]="VERIFIED"
            return 0
        except (VerificationError, OSError, subprocess.SubprocessError, ValueError) as exc:
            self.summary.update(status="FAILED",error=str(exc))
            print(f"FAILED: {exc}",file=sys.stderr,flush=True)
            return 1
        finally:
            after=git(self.workload,"rev-parse","HEAD")
            status=git(self.workload,"status","--porcelain","--untracked-files=no")
            self.summary.update(revision_after=after,tracked_status_after=status)
            if status != dirty or after != revision:
                self.summary.update(status="FAILED",restoration_error="Workload revision/status changed during experiment")
            write_json(self.results/"summary.json",self.summary)


def parser() -> argparse.ArgumentParser:
    result=argparse.ArgumentParser(description=__doc__)
    result.add_argument("--workload",type=Path,required=True)
    result.add_argument("--results",type=Path,required=True)
    result.add_argument("--target",required=True)
    result.add_argument("--source",required=True)
    result.add_argument("--header",required=True)
    result.add_argument("--jobs",type=int,default=2)
    result.add_argument("--ram-mb",type=int,default=1600)
    result.add_argument("--output-base",type=Path)
    result.add_argument("--bazel",default="bazel")
    result.add_argument("--bazel-arg",action="append",default=[])
    result.add_argument("--command-timeout-seconds",type=float,default=900)
    result.add_argument("--remote-only",action="store_true",help="Reject non-remote C++ spawns and record gRPC traces")
    result.add_argument("--expected-revision",default="96f984744fe728e196c11d33b91b022566c0d40f")
    result.add_argument("--expected-bazel-version",default="6.4.0")
    return result


def main(argv: list[str] | None = None) -> int:
    args=parser().parse_args(argv)
    if args.jobs<1 or args.ram_mb<256 or args.command_timeout_seconds <= 0:
        raise SystemExit("--jobs/--command-timeout-seconds must be positive and --ram-mb at least 256")
    if not re.fullmatch(r"//[^\s():]*:[^\s():]+",args.target):
        raise SystemExit("--target must be one explicit Bazel test label")
    runner=Runner(args)
    exit_code=runner.run()
    return exit_code if runner.summary.get("status")=="VERIFIED" else 1


if __name__=="__main__":
    raise SystemExit(main())
