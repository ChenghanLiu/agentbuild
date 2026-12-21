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


@pytest.mark.parametrize("option", ["--action_env", "--repo_env", "--host_action_env", "--test_env"])
def test_inherited_environment_is_rejected_in_cli_and_active_rc(setup, option):
    args, _ = setup
    args.bazel_arg.append(option + "=FEATURE")
    with pytest.raises(ValueError, match="Inherited environment"):
        snapshot.effective_args(args)
    args.bazel_arg.pop()
    (args.workload / ".bazelrc").write_text("build " + option + " FEATURE\n")
    with pytest.raises(ValueError, match="Inherited environment"):
        snapshot.current_metadata(args)


def test_bound_quoted_environment_values_and_comments_are_supported(setup):
    args, _ = setup
    (args.workload / ".bazelrc").write_text(
        'build --action_env="FEATURE=quoted value" # --test_env=IGNORED\n'
        'test --test_env EMPTY=\n'
        'build --repo_env=REPO=fixed \\\n+ --host_action_env=HOST=fixed\n')
    args.bazel_arg.append("--action_env=CLI=explicit value")
    assert ".bazelrc" in snapshot.current_metadata(args)["context"]["configuration"]["build_definitions"]


def test_external_rc_import_is_refused(setup, tmp_path):
    args, _ = setup
    external = tmp_path / "outside.rc"
    external.write_text("build --copt=-DVALUE=1\n")
    (args.workload / ".bazelrc").write_text('import "' + external.as_posix() + '"\n')
    with pytest.raises(ValueError, match="External RC import"):
        snapshot.capture(args)
    assert not args.snapshot.exists()


def test_internal_arbitrary_extension_import_changes_context(setup):
    args, calls = setup
    (args.workload / ".bazelrc").write_text('import "%workspace%/build flags.txt"\n')
    imported = args.workload / "build flags.txt"
    imported.write_text("build --copt=-DVALUE=1\n")
    snapshot.capture(args)
    imported.write_text("build --copt=-DVALUE=2\n")
    result, code = snapshot.analyze(args)
    assert code == 3 and result["reasons"] == ["current_metadata_mismatch"]
    assert len(calls) == 1


def test_optional_missing_rc_appearance_invalidates_even_if_git_ignored(setup):
    args, calls = setup
    (args.workload / ".bazelrc").write_text("try-import %workspace%/optional-flags.txt\n")
    (args.workload / ".gitignore").write_text("optional-flags.txt\n")
    before = snapshot.current_metadata(args)
    assert before["context"]["configuration"]["build_definitions"]["optional-flags.txt"] == "MISSING_OPTIONAL_RC"
    snapshot.capture(args)
    (args.workload / "optional-flags.txt").write_text("build --copt=-DNEW=1\n")
    result, code = snapshot.analyze(args)
    assert code == 3 and result["reasons"] == ["current_metadata_mismatch"]
    assert len(calls) == 1


@pytest.mark.parametrize("contents,error", [
    ("import %workspace%/missing.txt\n", "Required RC import is missing"),
    ("import relative.rc\n", "Relative/unsupported RC import"),
    ("import %workspace%/.bazelrc\n", "cyclic RC import"),
])
def test_ambiguous_missing_or_cyclic_rc_imports_are_rejected(setup, contents, error):
    args, _ = setup
    (args.workload / ".bazelrc").write_text(contents)
    with pytest.raises(ValueError, match=error):
        snapshot.current_metadata(args)


def test_internal_absolute_import_supported_and_symlink_escape_refused(setup, tmp_path):
    args, _ = setup
    imported = args.workload / "absolute.txt"
    imported.write_text("build --copt=-DINSIDE=1\n")
    (args.workload / ".bazelrc").write_text('import "' + imported.as_posix() + '"\n')
    assert "absolute.txt" in snapshot.current_metadata(args)["context"]["configuration"]["build_definitions"]
    external = tmp_path / "outside.txt"
    external.write_text("build --copt=-DOUTSIDE=1\n")
    imported.unlink()
    try:
        imported.symlink_to(external)
    except OSError as exc:
        pytest.skip(f"Host cannot create symlinks: {exc}")
    with pytest.raises(ValueError, match="External RC import"):
        snapshot.current_metadata(args)
