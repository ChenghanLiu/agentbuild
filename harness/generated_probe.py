"""Execute real gRPC generated-input and compiler-flag correctness probes.

The generated-message library and original ten time_test cases are upstream
workloads. Exact artifact comparison is independent of cache/agent assertions.
This module never modifies build rules/tests or normalizes differing artifacts.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import difflib
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import accept_grpc, artifacts, baseline, remote_metadata
from harness.remote_case import CaseRunner, IMAGE, REVISION

PROTO = "src/proto/grpc/testing/messages.proto"
GENERATED_TARGET = "//src/proto/grpc/testing:messages_gen_proto"
TEST_TARGET = "//test/core/gprpp:time_test"
FLAG = "-DAGENTBUILD_FLAG_PROBE=1"


def mutate_proto(original: bytes) -> bytes:
    matches = list(re.finditer(rb"(?ms)^message SimpleRequest\s*\{\r?\n(?P<body>.*?)^\}", original))
    if len(matches) != 1 or b"agentbuild_probe" in original:
        raise baseline.VerificationError("Require exactly one unmodified SimpleRequest")
    match = matches[0]
    body = match.group("body")
    if re.search(rb"=\s*50000\b", body) or re.search(rb"\breserved\b", body) or b"{" in body:
        raise baseline.VerificationError("Cannot establish that field tag 50000 is unused/unreserved")
    closing = match.end() - 1
    newline = b"\r\n" if b"\r\n" in original else b"\n"
    return original[:closing] + b"  int32 agentbuild_probe = 50000;" + newline + original[closing:]


def snapshot_outputs(output_base: Path, directory: Path, provenance: dict) -> dict:
    source_root = artifacts.artifact_root(output_base / "execroot/com_github_grpc_grpc/bazel-out")
    selected = {}
    # Names come from actual SpawnExec outputs, including Bazel's nested
    # _virtual_imports layout. Existing/globbed files are never output evidence.
    for entry in baseline.read_json_stream(directory / "execution.json"):
        for output in entry.get("actualOutputs", []):
            path = output.get("path", "")
            if not isinstance(path, str):
                raise baseline.VerificationError("Execution output path is not text")
            name = path.rsplit("/", 1)[-1]
            if "messages_gen" not in name or not name.endswith((".pb.h", ".pb.cc", ".a", ".so")):
                continue
            parts = artifacts.relative_name(path).split("/")
            if len(parts) < 8 or parts[0] != "bazel-out" or parts[2:7] != ["bin", "src", "proto", "grpc", "testing"]:
                continue
            relative = "/".join(parts[1:])
            digest = output.get("digest", {})
            expected_hash = digest.get("hash", "")
            if not re.fullmatch(r"[0-9a-f]{64}", expected_hash) or digest.get("hashFunctionName") != "SHA-256":
                raise baseline.VerificationError("Require recorded SHA-256 for generated output")
            expected = {"path": relative, "sha256": expected_hash, "size": int(digest["sizeBytes"])}
            if relative in selected and selected[relative] != expected:
                raise baseline.VerificationError("Conflicting recorded output identities")
            selected[relative] = expected
    if not any(name.endswith(".pb.h") for name in selected) or not any(name.endswith(".pb.cc") for name in selected):
        raise baseline.VerificationError("Actual generated messages_gen C++ header/source outputs missing")
    if not any(name.endswith((".a", ".so")) for name in selected):
        raise baseline.VerificationError("Compiled generated-message library output missing")
    root = directory / "artifacts"
    root.mkdir()
    for name in sorted(selected):
        before = artifacts.fingerprint_file(source_root, name)
        if before != selected[name]:
            raise baseline.VerificationError("Generated output differs from recorded execution digest/size")
        destination = root / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        with (source_root / name).open("rb") as src, destination.open("xb") as dst:
            shutil.copyfileobj(src, dst)
        if artifacts.fingerprint_file(source_root, name) != before or artifacts.fingerprint_file(root, name) != before:
            raise baseline.VerificationError("Generated artifact changed while being snapshotted")
        destination.chmod(0o444)
    manifest = artifacts.create_manifest(root, list(selected), provenance)
    manifest_path = directory / "artifacts.manifest.json"
    digest = artifacts.write_new_json(manifest_path, manifest)
    return {"root": str(root), "manifest": str(manifest_path), "manifest_sha256": digest,
            "files": manifest["files"], "source_root": str(source_root)}


class GeneratedProbe(CaseRunner):
    def common(self, flag: bool = False) -> list[str]:
        return ["--enable_bzlmod=false", "--jobs=2", "--local_cpu_resources=2", "--local_ram_resources=1600",
            "--repository_cache=/work/repository-cache", "--color=no", "--curses=no",
            f"--remote_executor={self.args.endpoint}", "--remote_instance_name=agentbuild",
            "--remote_default_exec_properties=OSFamily=linux",
            f"--remote_default_exec_properties=agentbuild-image-id={self.args.image_id}",
            f"--remote_default_exec_properties=container-image=docker://{IMAGE}",
            "--spawn_strategy=remote", "--noremote_local_fallback", "--remote_timeout=120s",
            "--remote_download_outputs=all", "--nocache_test_results", "--test_output=all",
            *([f"--copt={FLAG}"] if flag else [])]

    def startup_for(self, output_base: Path) -> list[str]:
        return [self.args.bazel, "--batch", "--host_jvm_args=-Xmx512m", f"--output_base={output_base}"]

    def test(self, name: str, output_base: Path, *, uncached: bool = False, flag: bool = False) -> dict:
        directory = self.results / name
        source_hash = baseline.sha256(self.workload / PROTO)
        changed_inputs = baseline.git(self.workload, "diff", "--name-only", "HEAD").splitlines()
        expected_changes = [PROTO] if source_hash != self.summary["original_sha256"] else []
        if changed_inputs != expected_changes:
            raise baseline.VerificationError("Unexpected tracked input changes during controlled probe")
        flags = self.common(flag)
        command = self.startup_for(output_base) + ["test", *flags,
            f"--build_event_json_file={directory / 'bep.jsonl'}", f"--execution_log_json_file={directory / 'execution.json'}",
            f"--remote_grpc_log={directory / 'remote-grpc.bin'}", f"--profile={directory / 'profile.json.gz'}",
            *(["--noremote_accept_cached"] if uncached else []), *self.args.target]
        started_ns = time.time_ns()
        info = self.command(name, command)
        if info["returncode"]:
            raise baseline.VerificationError(f"{name}: real gRPC build/test failed")
        info["bep"] = baseline.verify_bep(directory / "bep.jsonl", TEST_TARGET)
        info["execution"] = baseline.execution_metrics(directory / "execution.json", remote_only=True)
        xml = output_base / "execroot/com_github_grpc_grpc/bazel-out/k8-fastbuild/testlogs/test/core/gprpp/time_test/test.xml"
        info["gtest"] = accept_grpc.verify_gtest_xml(xml, not_before_ns=started_ns, expected_cases=10)
        shutil.copyfile(xml, directory / "gtest.xml")
        metadata = remote_metadata.summarize_remote_log(directory / "remote-grpc.bin")
        baseline.write_json(directory / "remote-metadata.json", metadata)
        info["worker_successful_cpp_compile_counts"] = metadata["worker_successful_cpp_compile_counts"]
        info["observed_remote_error_records"] = metadata["error_record_count"]
        entries = baseline.read_json_stream(directory / "execution.json")
        actual = [entry for entry in entries if entry.get("runner") == "remote" and not (entry.get("remoteCacheHit") or entry.get("cacheHit"))]
        args_text = lambda entry: " ".join(entry.get("commandArgs", []))
        generated = [entry for entry in actual if "messages_gen" in args_text(entry)]
        info["generated_executed_mnemonics"] = sorted({entry.get("mnemonic", "") for entry in generated})
        if name == "generated_change":
            required = {"Genrule", "GenProto", "CppCompile"}
            if not required.issubset(info["generated_executed_mnemonics"]):
                raise baseline.VerificationError(f"Generated invalidation did not actually execute {required}")
        if uncached and (not metadata["worker_successful_cpp_compile_counts"] or not info["execution"]["remote_cpp_uncached_entries"]):
            raise baseline.VerificationError(f"{name}: no actual remote C++ execution in uncached build")
        if flag and not any(entry.get("mnemonic") == "CppCompile" and FLAG in entry.get("commandArgs", []) for entry in actual):
            raise baseline.VerificationError("Compiler-flag change missing from actual remote compile command")
        if baseline.sha256(self.workload / PROTO) != source_hash:
            raise baseline.VerificationError("Input changed during build; experiment is not controlled")
        config = {"actual_common_test_flags": flags, "targets": self.args.target,
                  "workspace_bazelrc_sha256": baseline.sha256(self.workload / ".bazelrc")}
        fingerprint = hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()
        info.update(status="VERIFIED", input_sha256=source_hash,
                    configuration=config, configuration_fingerprint=fingerprint, remote_accept_cached=not uncached)
        baseline.write_json(directory / "verified.json", info)
        self.summary["runs"].append(dict(name=name, **info))
        baseline.write_json(self.results / "summary.json", self.summary)
        print(f"{name}: VERIFIED {info['wall_seconds']:.3f}s", flush=True)
        return info

    def snapshot(self, name: str, output_base: Path, run: dict) -> dict:
        return snapshot_outputs(output_base, self.results / name, {
            "workload_revision": REVISION, "configuration_fingerprint": run["configuration_fingerprint"],
            "toolchain_fingerprint": self.args.image_id})

    def run(self) -> int:
        self.results.mkdir(parents=True, exist_ok=False)
        source = self.workload / PROTO
        original = source.read_bytes()
        clean_base = self.output_base.with_name(self.output_base.name + "-clean")
        self.summary.update(status="RUNNING", runs=[], source_path=PROTO, original_sha256=hashlib.sha256(original).hexdigest(),
            source_sha256=baseline.sha256(Path(__file__)), implementation=baseline.implementation_evidence(),
            started_at_utc=datetime.now(timezone.utc).isoformat(), clean_output_base=str(clean_base))
        mutated = False
        try:
            if baseline.git(self.workload, "rev-parse", "HEAD") != REVISION or baseline.git(self.workload, "status", "--porcelain", "--untracked-files=no"):
                raise baseline.VerificationError("Require clean pinned gRPC checkout before probe")
            if (self.workload / ".bazelversion").read_text().strip() != "6.4.0":
                raise baseline.VerificationError("Unexpected workload Bazel version")
            for base in (self.output_base, clean_base):
                if base.exists() and any(base.iterdir()):
                    raise baseline.VerificationError("Probe output bases must be fresh")
            replacement = mutate_proto(original)
            evidence = self.results / "source"
            evidence.mkdir()
            (evidence / "messages.proto.original").write_bytes(original)
            diff = "".join(difflib.unified_diff(original.decode().splitlines(True), replacement.decode().splitlines(True), fromfile=PROTO, tofile=PROTO))
            (evidence / "mutation.diff").write_text(diff, encoding="utf-8")
            version = self.command("version", self.startup + ["version", "--gnu_format"])
            if version["returncode"] or not re.search(r"\bbazel\s+6\.4\.0\b", (self.results / "version/stdout.log").read_text()):
                raise baseline.VerificationError("Executed Bazel is not pinned 6.4.0")
            fetch = self.command("fetch", self.startup + ["fetch", "--enable_bzlmod=false", "--repository_cache=/work/repository-cache", *self.args.target])
            if fetch["returncode"]:
                raise baseline.VerificationError("Repository-only prefetch failed")
            initial = self.test("baseline", self.output_base)
            initial_snapshot = self.snapshot("baseline", self.output_base, initial)
            mutated = True
            source.write_bytes(replacement)
            self.summary["mutated_sha256"] = baseline.sha256(source)
            incremental = self.test("generated_change", self.output_base)
            candidate = self.snapshot("generated_change", self.output_base, incremental)
            before = {f["path"]: f["sha256"] for f in initial_snapshot["files"]}
            changed = [f["path"] for f in candidate["files"] if before.get(f["path"]) != f["sha256"]]
            if not any(p.endswith(".pb.h") for p in changed) or not any(p.endswith(".pb.cc") for p in changed):
                raise baseline.VerificationError("Semantic proto mutation did not change generated C++ header/source")
            self.summary["generated_changed_artifacts"] = changed
            clean = self.test("independent_clean", clean_base, uncached=True)
            reference = self.snapshot("independent_clean", clean_base, clean)
            if incremental["input_sha256"] != clean["input_sha256"]:
                raise baseline.VerificationError("Incremental and clean inputs differ")
            self.summary["artifact_comparison"] = artifacts.compare_manifests(Path(reference["manifest"]), Path(candidate["manifest"]),
                reference_root=Path(reference["root"]), candidate_root=Path(candidate["root"]), reference_sha256=reference["manifest_sha256"])
            baseline.write_json(self.results / "artifact-comparison.json", self.summary["artifact_comparison"])
            # Keep normal cache behavior: the flag must cause new action keys,
            # rather than forcing recompilation by disabling cache reads.
            self.test("compiler_flag_change", self.output_base, flag=True)
            source.write_bytes(original)
            mutated = False
            self.test("restored_control", self.output_base)
            self.summary["status"] = "VERIFIED"
        except (OSError, ValueError, baseline.VerificationError, artifacts.ArtifactError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            self.summary.update(status="FAILED", error=str(exc) or type(exc).__name__)
        finally:
            if mutated:
                source.write_bytes(original)
            restored = baseline.sha256(source)
            self.summary.update(restored_sha256=restored, revision_after=baseline.git(self.workload, "rev-parse", "HEAD"),
                tracked_status_after=baseline.git(self.workload, "status", "--porcelain", "--untracked-files=no"))
            if restored != self.summary["original_sha256"] or self.summary["tracked_status_after"] or self.summary["revision_after"] != REVISION:
                self.summary.update(status="FAILED", restoration_error="Workload source/revision/status not restored")
            baseline.write_json(self.results / "summary.json", self.summary)
        print(f"generated probe: {self.summary['status']}", flush=True)
        if self.summary.get("error"):
            print(self.summary["error"], file=sys.stderr)
        return 0 if self.summary["status"] == "VERIFIED" else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--output-base", type=Path)
    parser.add_argument("--image-id", required=True)
    parser.add_argument("--endpoint", default="grpc://storage:8980")
    parser.add_argument("--bazel", default="bazel")
    parser.add_argument("--command-timeout-seconds", type=float, default=900)
    args = parser.parse_args(argv)
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_id) or args.command_timeout_seconds <= 0:
        parser.error("Require exact Docker image ID and positive timeout")
    args.mode, args.target = "generated-probe", [GENERATED_TARGET, TEST_TARGET]
    return GeneratedProbe(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
