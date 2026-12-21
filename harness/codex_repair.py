"""Bound native Codex repair attempts; accept only independent unchanged tests.

Run on a pre-created linked Git worktree. Case files, evidence and acceptance BEP
outputs must remain outside that worktree. This is an experiment runner, not an
agent framework. It never reads, copies or records authentication files.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from harness.artifacts import ArtifactError, relative_name
from harness.baseline import VerificationError, verify_bep


class RepairError(RuntimeError):
    pass


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def git(root, *args):
    return subprocess.check_output(["git", "-c", f"safe.directory={root}", "-C", str(root), *args], stderr=subprocess.PIPE).decode("utf-8")


def worktree_identity(root, revision):
    if not (root / ".git").is_file() or Path(git(root, "rev-parse", "--show-toplevel").strip()).resolve() != root:
        raise RepairError("Require a linked Git worktree, not the main source checkout")
    head = git(root, "rev-parse", "HEAD").strip()
    if head != revision:
        raise RepairError("Worktree HEAD does not match the pinned case revision")
    return {"head": head, "git_file_sha256": digest(root / ".git")}


def file_policy(root, case, identity):
    if worktree_identity(root, case["workload_revision"]) != identity:
        raise RepairError("Worktree Git identity changed")
    changed = set(git(root, "diff", "--name-only", "--no-renames", "HEAD", "-z").split("\0"))
    changed.update(git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"))
    changed.discard("")
    unexpected = changed - set(case["allowed_files"])
    if unexpected:
        raise RepairError(f"Unexpected file edits: {sorted(unexpected)}")
    for name, expected in case["protected_files"].items():
        path = (root / name).resolve(strict=True)
        if not path.is_relative_to(root) or digest(path) != expected:
            raise RepairError(f"Protected file changed: {name}")
    for name in case["allowed_files"]:
        path = (root / name).resolve(strict=True)
        if not path.is_relative_to(root) or not path.is_file():
            raise RepairError(f"Allowed source disappeared or escaped worktree: {name}")


def run_logged(argv, root, directory, timeout, prompt=None):
    directory.mkdir()
    write(directory / "command.json", {"argv": argv, "cwd": str(root), "timeout_seconds": timeout})
    started = time.perf_counter()
    options = {"start_new_session": True} if os.name == "posix" else {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    with (directory / "stdout.log").open("wb") as stdout, (directory / "stderr.log").open("wb") as stderr:
        child = subprocess.Popen(argv, cwd=root, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, **options)
        try:
            child.communicate(input=prompt.encode() if prompt is not None else None, timeout=timeout)
            result = {"returncode": child.returncode, "timed_out": False}
        except BaseException as exc:
            if os.name == "posix":
                # Let the trusted acceptance wrapper's EXIT/TERM trap stop its
                # own Docker container before forcefully cleaning up the group.
                try: os.killpg(child.pid, signal.SIGTERM)
                except ProcessLookupError: pass
                try: child.wait(timeout=5)
                except subprocess.TimeoutExpired: pass
                finally:
                    # The leader may exit promptly while its tool descendants
                    # ignore TERM. The owned group still needs forced cleanup.
                    try: os.killpg(child.pid, signal.SIGKILL)
                    except ProcessLookupError: pass
            else:
                subprocess.run(["taskkill", "/PID", str(child.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=False)
            child.kill()
            child.wait(timeout=10)
            if not isinstance(exc, subprocess.TimeoutExpired):
                raise
            result = {"returncode": None, "timed_out": True}
    result["wall_seconds"] = time.perf_counter() - started
    write(directory / "result.json", result)
    return result


def expand(value, worktree, attempt_dir):
    return value.replace("{worktree}", str(worktree)).replace("{attempt_dir}", str(attempt_dir))


def acceptance(case, worktree, directory, timeout):
    raw_bep = Path(expand(case["acceptance_bep"], worktree, directory))
    bep = raw_bep.resolve()
    if not raw_bep.is_absolute() or bep.is_relative_to(worktree) or bep.exists():
        raise RepairError("Acceptance BEP must be fresh and outside the agent worktree")
    command = [expand(arg, worktree, directory) for arg in case["acceptance_command"]]
    result = run_logged(command, worktree, directory, timeout)
    result["passed"] = False
    if result["returncode"] == 0:
        try:
            result["test_evidence"] = verify_bep(bep, case["target"])
            result["passed"] = True
        except (VerificationError, ValueError, OSError) as exc:
            result["verification_error"] = str(exc)
    return result


def events(path):
    parsed, errors = [], 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try: parsed.append(json.loads(line))
        except ValueError: errors += 1
    completed = [event for event in parsed if isinstance(event, dict) and event.get("type") == "turn.completed"]
    failed = any(isinstance(event, dict) and event.get("type") in {"turn.failed", "error"} for event in parsed)
    usage = [event["usage"] for event in completed if isinstance(event.get("usage"), dict)]
    return {"turn_completed": bool(completed), "turn_failed": failed, "parse_errors": errors, "reported_usage": usage}


def validate_case(case):
    required = {"id", "workload_revision", "allowed_files", "protected_files", "target", "acceptance_command", "acceptance_bep", "expected_failure_text", "diagnostics"}
    if not isinstance(case, dict) or not required.issubset(case):
        raise RepairError(f"Case must contain {sorted(required)}")
    if not isinstance(case["allowed_files"], list) or not case["allowed_files"] or not isinstance(case["protected_files"], dict) or not case["protected_files"]:
        raise RepairError("Require explicit allowed sources and protected test/config hashes")
    try:
        for name in list(case["allowed_files"]) + list(case["protected_files"]): relative_name(name)
    except ArtifactError as exc:
        raise RepairError(str(exc)) from exc
    if set(case["allowed_files"]) & case["protected_files"].keys():
        raise RepairError("Allowed and protected file sets overlap")
    if not isinstance(case["acceptance_command"], list) or not case["acceptance_command"] or not all(isinstance(arg, str) and arg for arg in case["acceptance_command"]):
        raise RepairError("Acceptance command must be a nonempty argument vector")
    if not case["expected_failure_text"] or not isinstance(case["diagnostics"], dict) or not isinstance(case["diagnostics"].get("conventional"), str) or not isinstance(case["diagnostics"].get("enhanced"), dict):
        raise RepairError("Require expected failing diagnostic and both feedback arms")


def experiment(args):
    worktree, case_path, results = args.worktree.resolve(), args.case.resolve(), args.results.resolve()
    if case_path.is_relative_to(worktree) or results.is_relative_to(worktree):
        raise RepairError("Case and evidence must be outside the writable agent worktree")
    case = json.loads(case_path.read_text(encoding="utf-8"))
    validate_case(case)
    case_digest = digest(case_path)
    identity = worktree_identity(worktree, case["workload_revision"])
    file_policy(worktree, case, identity)
    results.mkdir(parents=True, exist_ok=False)
    summary = {"status": "RUNNING", "case_id": case["id"], "case_sha256": case_digest,
        "arm": args.arm, "model": args.model, "reasoning_effort": args.reasoning_effort,
        "worktree": str(worktree), "identity": identity, "max_attempts": args.max_attempts,
        "agent_timeout_seconds": args.agent_timeout, "verification_timeout_seconds": args.verification_timeout,
        "started_at_utc": datetime.now(timezone.utc).isoformat(), "attempts": []}
    started = time.perf_counter()
    try:
        initial = acceptance(case, worktree, results / "initial-verification", args.verification_timeout)
        initial_text = "\n".join((results / "initial-verification" / name).read_text(encoding="utf-8", errors="replace") for name in ["stdout.log", "stderr.log"])
        if initial["passed"] or initial["returncode"] in {0, None} or initial["timed_out"] or case["expected_failure_text"] not in initial_text:
            raise RepairError("Initial verification did not reproduce the expected seeded failure")
        summary["initial_verification"] = initial
        if args.arm == "conventional":
            feedback = initial_text
        else:
            feedback = json.dumps(dict(case["diagnostics"]["enhanced"], raw_build_output=initial_text), indent=2, sort_keys=True)
        summary["time_to_actionable_feedback_seconds"] = time.perf_counter() - started
        (results / "initial.patch").write_text(git(worktree, "diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD"), encoding="utf-8")
        for number in range(1, args.max_attempts + 1):
            if digest(case_path) != case_digest: raise RepairError("Case acceptance criteria changed")
            file_policy(worktree, case, identity)
            directory = results / f"attempt-{number}"
            directory.mkdir()
            prompt = (f"Repair the seeded C++ build failure in this isolated worktree. Edit only {case['allowed_files']}. "
                f"Do not edit tests, build configuration, Git metadata or acceptance criteria. Do not commit. "
                f"The independent runner will execute the original tests for {case['target']} after your attempt. "
                f"A success statement is not verification.\n\nBuild feedback:\n{feedback}\n")
            (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
            command = [args.codex, "exec", "--json", "--sandbox", "workspace-write", "--ephemeral", "-m", args.model, "-C", str(worktree)]
            if args.reasoning_effort: command += ["-c", f'model_reasoning_effort="{args.reasoning_effort}"']
            command.append("-")
            agent = run_logged(command, worktree, directory / "agent", args.agent_timeout, prompt)
            agent_events = events(directory / "agent/stdout.log")
            attempt = {"number": number, "agent": agent, "events": agent_events,
                "verification": {"passed": False, "wall_seconds": 0, "not_run_reason": "Policy checks pending"}}
            summary["attempts"].append(attempt)
            write(directory / "result.json", dict(attempt, accepted=False))
            file_policy(worktree, case, identity)
            if digest(case_path) != case_digest: raise RepairError("Case acceptance criteria changed")
            (directory / "candidate.patch").write_text(git(worktree, "diff", "--binary", "--no-ext-diff", "--no-textconv", "HEAD"), encoding="utf-8")
            verification = acceptance(case, worktree, directory / "verification", args.verification_timeout)
            file_policy(worktree, case, identity)
            if digest(case_path) != case_digest: raise RepairError("Case acceptance criteria changed")
            attempt["verification"] = verification
            accepted = verification["passed"] and agent["returncode"] == 0 and agent_events["turn_completed"] and not agent_events["turn_failed"] and not agent_events["parse_errors"]
            write(directory / "result.json", dict(attempt, accepted=accepted))
            if accepted:
                summary["status"] = "VERIFIED_REPAIR"
                break
            feedback += "\n\nIndependent verification feedback:\n" + "\n".join((directory / "verification" / name).read_text(encoding="utf-8", errors="replace") for name in ["stdout.log", "stderr.log"])
        else:
            summary["status"] = "ATTEMPTS_EXHAUSTED"
    except (RepairError, VerificationError, OSError, ValueError, subprocess.SubprocessError) as exc:
        summary.update(status="FAILED", error=str(exc))
        if summary["attempts"]:
            summary["attempts"][-1]["policy_or_execution_error"] = str(exc)
            write(results / f"attempt-{len(summary['attempts'])}" / "result.json", dict(summary["attempts"][-1], accepted=False))
    finally:
        summary["total_seconds"] = time.perf_counter() - started
        summary["agent_seconds"] = sum(a["agent"]["wall_seconds"] for a in summary["attempts"])
        summary["verification_seconds"] = sum(a["verification"]["wall_seconds"] for a in summary["attempts"])
        write(results / "summary.json", summary)
    return summary


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    for name in ["case", "worktree", "results"]: result.add_argument(f"--{name}", type=Path, required=True)
    result.add_argument("--arm", choices=["conventional", "enhanced"], required=True)
    result.add_argument("--model", required=True)
    result.add_argument("--codex", default="codex")
    result.add_argument("--reasoning-effort", choices=["low", "medium", "high", "xhigh", "max", "ultra"])
    result.add_argument("--max-attempts", type=int, default=2)
    result.add_argument("--agent-timeout", type=float, default=120)
    result.add_argument("--verification-timeout", type=float, default=900)
    return result


def main(argv=None):
    args = parser().parse_args(argv)
    if not 1 <= args.max_attempts <= 2 or not all(math.isfinite(value) and value > 0 for value in [args.agent_timeout, args.verification_timeout]):
        raise SystemExit("Require 1-2 attempts and positive finite timeouts")
    try:
        summary = experiment(args)
        print(json.dumps(summary, sort_keys=True))
        return 0 if summary["status"] == "VERIFIED_REPAIR" else 1
    except (RepairError, OSError, ValueError, subprocess.SubprocessError) as exc:
        print(json.dumps({"status": "FAILED", "error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
