"""Capture real aquery snapshots and recompute context before advisory selection.

The graph digest detects accidental mismatched files; this is not an authenticated
manifest. Bazel remains responsible for action invalidation and execution.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import baseline

FIELDS = ("workload_revision", "query_targets", "configuration_fingerprint", "toolchain_fingerprint")
CONFIG_NAMES = {"BUILD", "BUILD.bazel", "WORKSPACE", "WORKSPACE.bazel", "MODULE.bazel",
                "MODULE.bazel.lock", ".bazelrc", ".bazelversion", ".bazelignore", "requirements.bazel.txt"}
TRANSPORT = {"--remote_header", "--remote_cache_header", "--remote_exec_header",
             "--bes_header", "--google_credentials", "--credential_helper"}
INHERITED_ENV = {"--action_env", "--repo_env", "--host_action_env", "--test_env"}


def require_bound_environment(tokens: list[str]) -> None:
    for index, token in enumerate(tokens):
        option, separator, value = token.partition("=")
        if option not in INHERITED_ENV:
            continue
        if not separator:
            value = tokens[index + 1] if index + 1 < len(tokens) else ""
        if "=" not in value or not value.split("=", 1)[0]:
            raise ValueError(f"Inherited environment option is unsupported; bind NAME=VALUE explicitly: {option}")


def rc_configuration(workload: Path) -> dict[str, str]:
    """Fingerprint active internal imports; refuse hidden machine RC inputs."""
    root = workload.resolve()
    result, active, visited = {}, set(), set()

    def visit(path: Path, optional: bool = False) -> None:
        try:
            path = path.resolve()
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Unresolvable RC import: {path}") from exc
        if not path.is_relative_to(root):
            raise ValueError(f"External RC import is unsupported: {path}")
        name = path.relative_to(root).as_posix()
        if not path.exists():
            if optional:
                result[name] = "MISSING_OPTIONAL_RC"
                return
            raise ValueError(f"Required RC import is missing: {name}")
        if not path.is_file() or path in active:
            raise ValueError(f"Invalid or cyclic RC import: {name}")
        if path in visited:
            return
        contents = path.read_bytes()
        result[name] = digest(contents)
        active.add(path)
        for line in contents.decode("utf-8").replace("\\\r\n", "").replace("\\\n", "").splitlines():
            tokens = shlex.split(line, comments=True, posix=True)
            require_bound_environment(tokens)
            if not tokens or tokens[0] not in {"import", "try-import"}:
                continue
            if len(tokens) != 2:
                raise ValueError(f"Malformed RC import in {name}")
            imported = tokens[1]
            if imported.startswith("%workspace%/"):
                imported_path = root / imported[len("%workspace%/"):]
            elif Path(imported).is_absolute():
                imported_path = Path(imported)
            else:
                raise ValueError(f"Relative/unsupported RC import in {name}: {imported}")
            visit(imported_path, tokens[0] == "try-import")
        active.remove(path)
        visited.add(path)

    visit(root / ".bazelrc", optional=True)
    return result


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def command(argv: list[str], workload: Path, timeout: float = 300) -> subprocess.CompletedProcess:
    """Use the existing bounded process-group cleanup, without a shell."""
    with tempfile.TemporaryDirectory(prefix="agentbuild-command-") as directory:
        out, err = Path(directory) / "stdout", Path(directory) / "stderr"
        with out.open("wb") as stdout, err.open("wb") as stderr:
            code = baseline.execute_logged(argv, cwd=workload, stdout=stdout, stderr=stderr, timeout=timeout)
        return subprocess.CompletedProcess(argv, code, out.read_bytes(), err.read_bytes())


def startup(args) -> list[str]:
    # Ignore implicit machine/user rc files; workspace rc and tracked imports are
    # fingerprinted. Output-base location is recorded but not a semantic input.
    result = [args.bazel, "--batch", "--host_jvm_args=-Xmx512m", "--nosystem_rc", "--nohome_rc"]
    if args.output_base:
        result.append(f"--output_base={args.output_base.resolve()}")
    return result


def effective_args(args) -> list[str]:
    if any(not re.fullmatch(r"--[A-Za-z0-9_]+(?:=.*)?", value) for value in args.bazel_arg):
        raise ValueError("Each --bazel-arg must be one complete option; pass option values with =")
    require_bound_environment(args.bazel_arg)
    return [value for value in baseline.graph_options(args.bazel_arg)
            if value.split("=", 1)[0] not in TRANSPORT]


def tracked_config(workload: Path) -> dict[str, str]:
    # Include untracked build definitions as well as modified tracked files.
    paths = subprocess.check_output(["git", "-C", str(workload), "ls-files", "-z", "--cached",
                                     "--others", "--exclude-standard"]).decode("utf-8").split("\0")
    result = {}
    for relative in sorted(set(filter(None, paths))):
        path = workload / relative
        if path.name not in CONFIG_NAMES and not path.name.endswith((".bzl", ".bazelrc", ".rc")):
            continue
        if not path.resolve().is_relative_to(workload.resolve()) or not path.is_file():
            raise ValueError(f"Unavailable or external build definition: {relative}")
        result[relative] = digest(path.read_bytes())
    result.update(rc_configuration(workload))
    return result


def tool_context(args) -> dict:
    environment = {key: os.environ.get(key, "") for key in ("CC", "CXX", "BAZEL_COMPILER")}
    candidates = {"bazel": args.bazel, "clang": environment["CC"] or "clang",
                  "clang++": environment["CXX"] or "clang++",
                  "linker": shutil.which("ld.lld-14") or "ld.lld"}
    observed = {}
    for name, executable in candidates.items():
        resolved = shutil.which(executable)
        if not resolved:
            raise ValueError(f"Tool unavailable: {executable}")
        argv = startup(args) + ["version", "--gnu_format"] if name == "bazel" else [resolved, "--version"]
        run = command(argv, args.workload, timeout=60)
        if run.returncode:
            raise ValueError(f"Cannot identify {name}: exit {run.returncode}")
        observed[name] = {"path": str(Path(resolved).resolve()), "sha256": digest(Path(resolved).read_bytes()),
                          "version": run.stdout.decode("utf-8", errors="strict").strip()}
    return {"tools": observed, "environment": environment, "toolchain_id": args.toolchain_id}


def current_metadata(args) -> dict:
    if not args.toolchain_id:
        raise ValueError("Current immutable toolchain identity is required")
    targets = sorted(set(args.target))
    if not targets or any(not re.fullmatch(r"(?:@{1,2}[A-Za-z0-9_.+~-]+)?//[A-Za-z0-9_./+~=,@%-]*:[A-Za-z0-9_./+~=,@%-]+", t) for t in targets):
        raise ValueError("Explicit, unambiguous Bazel target labels are required")
    revision = baseline.git(args.workload, "rev-parse", "HEAD")
    config = {"build_definitions": tracked_config(args.workload), "bazel_arguments": effective_args(args),
              "rc_policy": "workspace-only; system/home rc disabled", "query_targets": targets}
    tools = tool_context(args)
    return {"workload_revision": revision, "query_targets": targets,
            "configuration_fingerprint": digest(canonical(config)),
            "toolchain_fingerprint": digest(canonical(tools)),
            "context": {"configuration": config, "toolchain": tools}}


def capture(args) -> dict:
    started = time.perf_counter()
    args.workload = args.workload.resolve()
    destination = args.snapshot.resolve()
    if destination.exists():
        raise ValueError("Snapshot destination already exists; choose a new directory")
    before = current_metadata(args)
    context_seconds = time.perf_counter() - started
    expression = "deps(set(" + " ".join(before["query_targets"]) + "))"
    argv = startup(args) + ["aquery", *effective_args(args), "--remote_executor=", "--remote_cache=",
                           "--output=jsonproto", "--include_artifacts=true", "--include_commandline=true", expression]
    query_start = time.perf_counter()
    run = command(argv, args.workload)
    query_seconds = time.perf_counter() - query_start
    if run.returncode:
        raise ValueError(f"aquery failed: exit {run.returncode}: {run.stderr.decode('utf-8', errors='replace')[-2000:]}")
    graph = json.loads(run.stdout)
    if not isinstance(graph, dict) or not isinstance(graph.get("actions"), list) or not graph["actions"]:
        raise ValueError("aquery did not return a nonempty action graph")
    after = current_metadata(args)
    if any(before[field] != after[field] for field in FIELDS):
        raise ValueError("Workload/configuration/toolchain changed during capture")
    metadata = dict(after, graph_sha256=digest(run.stdout), aquery_command=argv,
                    aquery_wall_seconds=query_seconds, initial_context_wall_seconds=context_seconds,
                    capture_wall_seconds=time.perf_counter() - started)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".impact-snapshot-", dir=destination.parent) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        (stage / "graph.json").write_bytes(run.stdout)
        (stage / "aquery.stderr.log").write_bytes(run.stderr)
        (stage / "metadata.json").write_bytes(canonical(metadata) + b"\n")
        stage.rename(destination)
    return {"status": "CAPTURED", "snapshot": str(destination), "graph_sha256": metadata["graph_sha256"],
            "aquery_wall_seconds": query_seconds, "capture_wall_seconds": metadata["capture_wall_seconds"]}


def fallback(args, reason: str, started: float) -> tuple[dict, int]:
    return ({"schema_version": 1, "selection_mode": "full_validation", "full_validation_required": True,
             "validation_targets": sorted(set(args.target)), "reasons": [reason],
             "analysis_wall_seconds": time.perf_counter() - started}, 3)


def analyze(args) -> tuple[dict, int]:
    started = time.perf_counter()
    try:
        # Read once, then hash and copy those exact bytes into a private snapshot.
        graph = (args.snapshot / "graph.json").read_bytes()
        metadata = json.loads((args.snapshot / "metadata.json").read_bytes())
        if digest(graph) != metadata["graph_sha256"]:
            return fallback(args, "graph_digest_mismatch", started)
        context_start = time.perf_counter()
        expected = current_metadata(args)
        context_seconds = time.perf_counter() - context_start
        if any(metadata[field] != expected[field] for field in FIELDS):
            return fallback(args, "current_metadata_mismatch", started)
        with tempfile.TemporaryDirectory(prefix="agentbuild-impact-") as temp:
            directory = Path(temp)
            (directory / "graph.json").write_bytes(graph)
            (directory / "metadata.json").write_bytes(canonical(metadata))
            (directory / "expected.json").write_bytes(canonical(expected))
            argv = [args.impact_bin, "--graph", str(directory / "graph.json"), "--metadata", str(directory / "metadata.json"),
                    "--expected-metadata", str(directory / "expected.json")]
            for path in args.changed:
                argv.extend(["--changed", path])
            cli_start = time.perf_counter()
            run = command(argv, args.workload, timeout=60)
            cli_seconds = time.perf_counter() - cli_start
        result = json.loads(run.stdout)
        if run.returncode not in (0, 3) or not isinstance(result, dict):
            return fallback(args, "impact_cli_refused_or_failed", started)
        if result.get("full_validation_required") is not (run.returncode == 3):
            return fallback(args, "impact_cli_status_mismatch", started)
        if not result.get("validation_targets"):
            return fallback(args, "impact_cli_has_no_validation_targets", started)
        result.update(current_context_wall_seconds=context_seconds, impact_cli_wall_seconds=cli_seconds,
                      analysis_wall_seconds=time.perf_counter() - started,
                      snapshot_capture_wall_seconds=metadata["capture_wall_seconds"],
                      cost_scope="Snapshot enrichment is a separate measured cost; current context checks and CLI time are included in analysis wall time.")
        return result, run.returncode
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        return fallback(args, f"snapshot_or_context_unavailable:{type(exc).__name__}:{exc}", started)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    for name in ("capture", "analyze"):
        part = sub.add_parser(name)
        part.add_argument("--workload", type=Path, required=True)
        part.add_argument("--snapshot", type=Path, required=True)
        part.add_argument("--target", action="append", required=True)
        part.add_argument("--bazel-arg", action="append", default=[])
        part.add_argument("--toolchain-id", required=True, help="Current immutable Docker image ID or equivalent toolchain identity")
        part.add_argument("--bazel", default="bazel")
        part.add_argument("--output-base", type=Path)
        if name == "analyze":
            part.add_argument("--impact-bin", required=True)
            part.add_argument("--changed", action="append", required=True)
    args = parser.parse_args(argv)
    if args.operation == "analyze":
        result, code = analyze(args)
    else:
        started = time.perf_counter()
        try:
            result, code = capture(args), 0
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            result, code = fallback(args, f"capture_failed:{exc}", started)
    print(json.dumps(result, indent=2, sort_keys=True))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
