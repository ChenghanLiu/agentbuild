import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from harness import impact_snapshot as snapshot


@pytest.fixture
def setup(tmp_path, monkeypatch):
    workload = tmp_path / "grpc"
    workload.mkdir()
    (workload / "WORKSPACE").write_text('workspace(name="fixture")\n')
    (workload / "BUILD.bazel").write_text("# fixture build definition\n")
    subprocess.run(["git", "init", str(workload)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(workload), "add", "."], check=True)
    subprocess.run(["git", "-C", str(workload), "-c", "user.name=AgentBuild Test", "-c", "user.email=test@example.invalid",
                    "commit", "-m", "test fixture"], check=True, capture_output=True)
    args = SimpleNamespace(workload=workload, snapshot=tmp_path / "snapshot", target=["//:test"],
                           bazel_arg=["--enable_bzlmod=false"], toolchain_id="image-a", bazel="fake-bazel",
                           output_base=None, impact_bin="fake-impact", changed=["input.cc"])
    monkeypatch.setattr(snapshot, "tool_context", lambda a: {"toolchain_id": a.toolchain_id, "versions": "fake fixture tools"})
    calls = []

    def command(argv, cwd, timeout=300):
        calls.append(argv)
        if "aquery" in argv:
            return subprocess.CompletedProcess(argv, 0, b'{"actions":[{"fixture":true}]}', b"fixture query")
        assert argv[0] == "fake-impact"
        graph_path = Path(argv[argv.index("--graph") + 1])
        assert graph_path.parent != args.snapshot
        assert graph_path.read_bytes() == (args.snapshot / "graph.json").read_bytes()
        expected = json.loads(Path(argv[argv.index("--expected-metadata") + 1]).read_text())
        assert "graph_sha256" not in expected  # Freshly recomputed, not cached manifest.
        result = {"selection_mode": "candidate_impact", "full_validation_required": False,
                  "validation_targets": ["//:test"]}
        return subprocess.CompletedProcess(argv, 0, json.dumps(result).encode(), b"")

    monkeypatch.setattr(snapshot, "command", command)
    return args, calls


def test_capture_analyze_recomputes_context_and_isolates_bytes(setup):
    args, calls = setup
    capture = snapshot.capture(args)
    result, code = snapshot.analyze(args)
    assert code == 0
    assert result["validation_targets"] == ["//:test"]
    assert result["snapshot_capture_wall_seconds"] == capture["capture_wall_seconds"]
    assert result["current_context_wall_seconds"] >= 0
    assert result["impact_cli_wall_seconds"] >= 0
    assert (args.snapshot / "aquery.stderr.log").read_text() == "fixture query"
    assert "--remote_executor=" in calls[0] and "--remote_cache=" in calls[0]


def test_wrong_graph_digest_forces_full_without_invoking_cli(setup):
    args, calls = setup
    snapshot.capture(args)
    (args.snapshot / "graph.json").write_text('{"actions":[{"different":true}]}')
    result, code = snapshot.analyze(args)
    assert code == 3 and result["validation_targets"] == ["//:test"]
    assert result["reasons"] == ["graph_digest_mismatch"]
    assert len(calls) == 1


@pytest.mark.parametrize("change", ["tracked_config", "untracked_config", "toolchain", "targets", "revision"])
def test_changed_current_context_forces_full(setup, change):
    args, calls = setup
    snapshot.capture(args)
    if change == "tracked_config":
        (args.workload / "BUILD.bazel").write_text("# changed\n")
    elif change == "untracked_config":
        (args.workload / "new.bzl").write_text("# new\n")
    elif change == "toolchain":
        args.toolchain_id = "image-b"
    elif change == "targets":
        args.target.append("//:another_test")
    else:
        subprocess.run(["git", "-C", str(args.workload), "-c", "user.name=AgentBuild Test",
                        "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-m", "new fixture revision"],
                       check=True, capture_output=True)
    result, code = snapshot.analyze(args)
    assert code == 3 and result["full_validation_required"]
    assert result["reasons"] == ["current_metadata_mismatch"]
    assert len(calls) == 1


def test_capture_does_not_publish_if_config_changes_during_aquery(setup, monkeypatch):
    args, _ = setup
    original = snapshot.command

    def mutate(argv, cwd, timeout=300):
        result = original(argv, cwd, timeout)
        (args.workload / "BUILD.bazel").write_text("# changed during query\n")
        return result

    monkeypatch.setattr(snapshot, "command", mutate)
    with pytest.raises(ValueError, match="changed during capture"):
        snapshot.capture(args)
    assert not args.snapshot.exists()


def test_capture_refuses_existing_destination(setup):
    args, _ = setup
    args.snapshot.mkdir()
    with pytest.raises(ValueError, match="already exists"):
        snapshot.capture(args)


def test_context_unavailable_does_not_become_empty_success(setup, monkeypatch):
    args, _ = setup
    snapshot.capture(args)
    monkeypatch.setattr(snapshot, "tool_context", lambda _: (_ for _ in ()).throw(OSError("missing compiler")))
    result, code = snapshot.analyze(args)
    assert code == 3 and result["validation_targets"]


def test_transport_removed_but_execution_properties_retained(setup):
    args, _ = setup
    args.bazel_arg += ["--remote_executor=grpc://private.invalid", "--remote_header=authorization=secret",
                       "--spawn_strategy=remote", "--remote_default_exec_properties=OSFamily=linux"]
    flags = snapshot.effective_args(args)
    assert flags == ["--enable_bzlmod=false", "--remote_default_exec_properties=OSFamily=linux"]


def test_cli_failure_forces_full_validation(setup, monkeypatch):
    args, _ = setup
    snapshot.capture(args)
    monkeypatch.setattr(snapshot, "command", lambda argv, cwd, timeout=300: subprocess.CompletedProcess(argv, 2, b'{}', b"refused"))
    result, code = snapshot.analyze(args)
    assert code == 3 and result["reasons"] == ["impact_cli_refused_or_failed"]
