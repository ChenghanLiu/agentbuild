"""Trusted acceptance for the pinned real gRPC time_test repair workload.

BEP success is necessary but insufficient: the original ten GoogleTest cases
must execute without failed, skipped, suppressed or missing cases. Evidence is
written outside the agent-editable worktree.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from harness.baseline import VerificationError, execute_logged, execution_metrics, verify_bep


TARGET = "//test/core/gprpp:time_test"
REVISION = "96f984744fe728e196c11d33b91b022566c0d40f"
IMAGE = "agentbuild/baseline:grpc-1.62.2-bazel-6.4.0"


def verify_gtest_xml(path: Path, *, not_before_ns: int, expected_cases: int = 10) -> dict:
    if not path.is_file():
        raise VerificationError("GoogleTest XML is missing")
    if path.stat().st_mtime_ns < not_before_ns - 1_000_000_000:
        raise VerificationError("GoogleTest XML predates this acceptance run")
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise VerificationError(f"Invalid GoogleTest XML: {exc}") from exc
    tag = lambda node: node.tag.rsplit("}", 1)[-1]
    cases = [node for node in root.iter() if tag(node) == "testcase"]
    if len(cases) != expected_cases:
        raise VerificationError(f"Expected {expected_cases} original GoogleTest cases, found {len(cases)}")
    for node in root.iter():
        if tag(node) in {"failure", "error", "skipped"}:
            raise VerificationError(f"GoogleTest XML contains {tag(node)}")
        for field in ["failures", "errors", "skipped", "disabled"]:
            if field in node.attrib and int(node.attrib[field]) != 0:
                raise VerificationError(f"GoogleTest XML reports nonzero {field}")
        if tag(node) in {"testsuite", "testsuites"} and "tests" in node.attrib:
            nested = sum(tag(child) == "testcase" for child in node.iter())
            if int(node.attrib["tests"]) != nested:
                raise VerificationError("GoogleTest suite count disagrees with its actual testcase nodes")
    for case in cases:
        if case.get("status", "run") != "run" or case.get("result", "completed") != "completed":
            raise VerificationError("GoogleTest case was not executed to completion")
    return {"testcases": len(cases), "failures": 0, "errors": 0, "skipped": 0,
            "xml_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--output-base", type=Path, required=True)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args(argv)
    evidence = args.evidence.resolve()
    workload = args.workload.resolve()
    report = {"status": "FAILED", "target": TARGET, "workload_revision": REVISION,
              "image_id": args.image_id, "module_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    may_write_report = evidence.is_dir() and not (evidence / "acceptance.json").exists()
    started = time.time_ns()
    try:
        if not evidence.is_dir() or evidence.is_relative_to(workload):
            raise VerificationError("Require an existing evidence directory outside the worktree")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_id):
            raise VerificationError("Require the exact inspected Docker image ID")
        revision = subprocess.check_output(["git", "-c", f"safe.directory={workload}", "-C", str(workload), "rev-parse", "HEAD"], text=True).strip()
        if revision != REVISION:
            raise VerificationError("Acceptance workload is not the pinned gRPC revision")
        for name in ["bep.json", "execution.json", "profile.json.gz", "remote-grpc.bin", "gtest.xml", "acceptance.json", "accept-command.json"]:
            if (evidence / name).exists():
                raise VerificationError(f"Acceptance evidence already exists: {name}")
        command = ["bazel", "--batch", "--host_jvm_args=-Xmx512m", f"--output_base={args.output_base}", "test",
            "--enable_bzlmod=false", "--jobs=2", "--local_cpu_resources=2", "--local_ram_resources=1600",
            "--color=no", "--curses=no", "--repository_cache=/work/repository-cache",
            "--remote_executor=grpc://storage:8980", "--remote_instance_name=agentbuild",
            "--remote_default_exec_properties=OSFamily=linux",
            f"--remote_default_exec_properties=agentbuild-image-id={args.image_id}",
            f"--remote_default_exec_properties=container-image=docker://{IMAGE}",
            "--spawn_strategy=remote", "--noremote_local_fallback", "--remote_timeout=120s",
            "--remote_download_outputs=all", "--nocache_test_results", "--test_output=all",
            f"--build_event_json_file={evidence / 'bep.json'}", f"--execution_log_json_file={evidence / 'execution.json'}",
            f"--profile={evidence / 'profile.json.gz'}", f"--remote_grpc_log={evidence / 'remote-grpc.bin'}", TARGET]
        (evidence / "accept-command.json").write_text(json.dumps({"argv": command, "cwd": str(workload), "timeout_seconds": 840}, indent=2) + "\n")
        report["returncode"] = execute_logged(command, cwd=workload, stdout=None, stderr=None, timeout=840)
        if report["returncode"] != 0:
            raise VerificationError(f"Original gRPC build/test failed with exit {report['returncode']}")
        report["bep"] = verify_bep(evidence / "bep.json", TARGET)
        report["execution"] = execution_metrics(evidence / "execution.json", remote_only=True)
        xml = args.output_base / "execroot/com_github_grpc_grpc/bazel-out/k8-fastbuild/testlogs/test/core/gprpp/time_test/test.xml"
        report["gtest"] = verify_gtest_xml(xml, not_before_ns=started)
        shutil.copyfile(xml, evidence / "gtest.xml")
        report["status"] = "PASSED"
        return 0
    except (VerificationError, OSError, ValueError, subprocess.SubprocessError) as exc:
        report["error"] = str(exc)
        print(f"Acceptance FAILED: {exc}", file=sys.stderr)
        return 1
    finally:
        report["wall_seconds"] = (time.time_ns() - started) / 1e9
        if may_write_report:
            with (evidence / "acceptance.json").open("x", encoding="utf-8") as stream:
                stream.write(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
