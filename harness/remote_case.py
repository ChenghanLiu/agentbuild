"""Measure one real remote test case with fresh local Bazel action state.

Warm means a primed shared action cache, not a repeated local output directory.
Uncached bypasses remote action-result acceptance, not shared input-blob reuse.
Unavailable is an explicit failed-endpoint control; failure evidence is retained.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import baseline, remote_metadata

IMAGE = "agentbuild/baseline:grpc-1.62.2-bazel-6.4.0"
REVISION = "96f984744fe728e196c11d33b91b022566c0d40f"


def verify_case(mode: str, directory: Path, targets: list[str], returncode: int) -> dict:
    execution_path = directory / "execution.json"
    metrics = baseline.execution_metrics(execution_path, remote_only=True) if execution_path.is_file() else None
    metadata = remote_metadata.summarize_remote_log(directory / "remote-grpc.bin")
    baseline.write_json(directory / "remote-metadata.json", metadata)
    if mode == "unavailable":
        if returncode == 0:
            raise baseline.VerificationError("Unavailable executor unexpectedly succeeded")
        diagnostics = (directory / "stderr.log").read_text(encoding="utf-8", errors="replace")
        if not re.search(r"\bUNAVAILABLE\b|[Cc]onnection refused|[Ff]ailed to connect", diagnostics):
            raise baseline.VerificationError("Failure does not establish an unavailable executor")
        if metadata["executed_action_count"] or (metrics and metrics["remote_cpp_uncached_entries"]):
            raise baseline.VerificationError("Unavailable-endpoint control unexpectedly executed actions")
        return {"negative_control": "EXPECTED_REMOTE_UNAVAILABLE", "execution": metrics,
                "execution_log_present": execution_path.is_file(), "metadata": metadata,
                "scope": "Failed endpoint control; an absent execution log is retained as absent, not synthesized."}
    if returncode != 0:
        raise baseline.VerificationError(f"Remote test failed with exit {returncode}")
    if metrics is None:
        raise baseline.VerificationError("Successful run has no execution log")
    tests = [baseline.verify_bep(directory / "bep.jsonl", target) for target in targets]
    entries = baseline.read_json_stream(execution_path)
    cpp = [entry for entry in entries if entry.get("mnemonic") in {"CppCompile", "CppLink"}]
    cache_hits = sum(bool(entry.get("cacheHit")) or entry.get("runner") == "remote cache hit" for entry in cpp)
    compile_workers = metadata["worker_successful_cpp_compile_counts"]
    if mode == "warm":
        if cache_hits == 0 or metrics["remote_cpp_uncached_entries"] != 0 or compile_workers:
            raise baseline.VerificationError("Warm case requires C++ cache hits and zero uncached C++ executions")
    elif mode == "uncached":
        if not compile_workers or metrics["remote_cpp_uncached_entries"] == 0:
            raise baseline.VerificationError("Uncached case has no actual remote compilation worker evidence")
    else:
        raise ValueError(f"Unknown case mode: {mode}")
    return {"tests": tests, "execution": metrics, "cpp_remote_cache_hits": cache_hits, "metadata": metadata,
            "observed_remote_error_records": metadata["error_record_count"],
            "scope": "Passing original tests establish the final outcome; retained transient RPC failures remain visible, including during recovery experiments."}


class CaseRunner:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.workload, self.results = args.workload.resolve(), args.results.resolve()
        self.output_base = (args.output_base or self.workload.parent / "bazel-state" / self.results.name).resolve()
        self.startup = [args.bazel, "--batch", "--host_jvm_args=-Xmx512m", f"--output_base={self.output_base}"]
        self.summary = {"status": "RUNNING", "mode": args.mode, "targets": args.target,
                        "endpoint": args.endpoint, "image": IMAGE, "image_id": args.image_id,
                        "output_base": str(self.output_base), "results": str(self.results),
                        "measurement_scope": "Test wall time includes batch Bazel startup; version/fetch setup excluded. Fresh local output state; shared CAS/AC and OS page caches may be warm."}

    def command(self, name: str, argv: list[str]) -> dict:
        directory = self.results / name
        directory.mkdir()
        info = {"argv": argv, "cwd": str(self.workload), "started_at_utc": datetime.now(timezone.utc).isoformat(),
                "timeout_seconds": self.args.command_timeout_seconds}
        baseline.write_json(directory / "command.json", info)
        started = time.perf_counter()
        try:
            with (directory / "stdout.log").open("wb") as out, (directory / "stderr.log").open("wb") as err:
                code = baseline.execute_logged(argv, cwd=self.workload, stdout=out, stderr=err,
                                               timeout=self.args.command_timeout_seconds)
            info.update(returncode=code, wall_seconds=time.perf_counter() - started,
                        completed_at_utc=datetime.now(timezone.utc).isoformat())
        except BaseException as exc:
            info.update(status="COMMAND_ERROR", wall_seconds=time.perf_counter() - started, error=str(exc))
            baseline.write_json(directory / "command.json", info)
            raise
        baseline.write_json(directory / "command.json", info)
        return info

    def run(self) -> int:
        self.results.mkdir(parents=True, exist_ok=False)
        revision = baseline.git(self.workload, "rev-parse", "HEAD")
        dirty = baseline.git(self.workload, "status", "--porcelain", "--untracked-files=no")
        self.summary.update(workload=str(self.workload), revision=revision, tracked_status_before=dirty,
                            implementation=baseline.implementation_evidence(), python=sys.version,
                            logical_cpus=os.cpu_count(), source_sha256=baseline.sha256(Path(__file__)),
                            metadata_reader_sha256=baseline.sha256(Path(remote_metadata.__file__)))
        try:
            if dirty or revision != REVISION:
                raise baseline.VerificationError("Workload must be clean at the pinned gRPC revision")
            if (self.workload / ".bazelversion").read_text().strip() != "6.4.0":
                raise baseline.VerificationError("Workload Bazel version is not pinned 6.4.0")
            if self.output_base.exists() and any(self.output_base.iterdir()):
                raise baseline.VerificationError("Output base contains state; use a fresh path")
            version = self.command("version", self.startup + ["version", "--gnu_format"])
            if version["returncode"] or not re.search(r"\bbazel\s+6\.4\.0\b", (self.results / "version/stdout.log").read_text()):
                raise baseline.VerificationError("Executed Bazel version differs from pin")
            fetch = self.command("fetch", self.startup + ["fetch", "--enable_bzlmod=false",
                "--repository_cache=/work/repository-cache", *self.args.target])
            if fetch["returncode"]:
                raise baseline.VerificationError("Repository-only prefetch failed")
            directory = self.results / "test"
            flags = ["--enable_bzlmod=false", "--jobs=2", "--local_cpu_resources=2", "--local_ram_resources=1600",
                "--repository_cache=/work/repository-cache", "--color=no", "--curses=no",
                f"--remote_executor={self.args.endpoint}", "--remote_instance_name=agentbuild",
                "--remote_default_exec_properties=OSFamily=linux",
                f"--remote_default_exec_properties=agentbuild-image-id={self.args.image_id}",
                f"--remote_default_exec_properties=container-image=docker://{IMAGE}",
                "--spawn_strategy=remote", "--noremote_local_fallback", "--remote_download_outputs=all",
                ("--remote_timeout=10s" if self.args.mode == "unavailable" else "--remote_timeout=120s"), "--nocache_test_results", "--test_output=all",
                f"--build_event_json_file={directory / 'bep.jsonl'}", f"--execution_log_json_file={directory / 'execution.json'}",
                f"--remote_grpc_log={directory / 'remote-grpc.bin'}", f"--profile={directory / 'profile.json.gz'}"]
            if self.args.mode == "uncached":
                flags.append("--noremote_accept_cached")
            if self.args.mode == "unavailable":
                flags.append("--remote_retries=0")
            measured = self.command("test", self.startup + ["test", *flags, *self.args.target])
            self.summary["measured_command"] = measured
            self.summary["evidence"] = verify_case(self.args.mode, directory, self.args.target, measured["returncode"])
            self.summary["status"] = "VERIFIED"
        except (OSError, ValueError, baseline.VerificationError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            self.summary.update(status="FAILED", error=str(exc) or type(exc).__name__)
        finally:
            after = baseline.git(self.workload, "rev-parse", "HEAD")
            after_status = baseline.git(self.workload, "status", "--porcelain", "--untracked-files=no")
            self.summary.update(revision_after=after, tracked_status_after=after_status)
            if after != revision or after_status != dirty:
                self.summary.update(status="FAILED", error="Workload changed during remote case")
            baseline.write_json(self.results / "summary.json", self.summary)
        print(f"{self.args.mode}: {self.summary['status']}", flush=True)
        if self.summary.get("error"):
            print(self.summary["error"], file=sys.stderr)
        return 0 if self.summary["status"] == "VERIFIED" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["warm", "uncached", "unavailable"], required=True)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--output-base", type=Path)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--endpoint")
    parser.add_argument("--target", action="append", required=True)
    parser.add_argument("--bazel", default="bazel")
    parser.add_argument("--command-timeout-seconds", type=float, default=300)
    args = parser.parse_args(argv)
    args.endpoint = args.endpoint or ("grpc://127.0.0.1:1" if args.mode == "unavailable" else "grpc://storage:8980")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_id):
        parser.error("--image-id must be the actual Docker sha256 image ID")
    if args.command_timeout_seconds <= 0 or any(not re.fullmatch(r"//[^\s():]*:[^\s():]+", t) for t in args.target):
        parser.error("Provide explicit Bazel target labels and a positive timeout")
    if args.mode == "unavailable" and args.endpoint != "grpc://127.0.0.1:1":
        parser.error("Unavailable control must target grpc://127.0.0.1:1")
    if len(set(args.target)) != len(args.target):
        parser.error("Duplicate targets are not independent tests")
    return CaseRunner(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
