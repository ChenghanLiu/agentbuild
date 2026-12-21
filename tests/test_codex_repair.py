import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from harness import codex_repair as repair


TARGET = "//test/core/gprpp:time_test"


@pytest.fixture
def scenario(tmp_path):
    original, worktree = tmp_path / "main", tmp_path / "worktree"
    original.mkdir()
    (original / "source.cc").write_text("FIXED\n")
    (original / "tests.cc").write_text("original tests\n")
    def git(*args):
        return subprocess.check_output(["git", "-C", str(original), *args], stderr=subprocess.PIPE).decode().strip()
    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@example.invalid")
    git("add", ".")
    git("commit", "-qm", "original")
    revision = git("rev-parse", "HEAD")
    git("worktree", "add", "--detach", str(worktree), revision)
    (worktree / "source.cc").write_text("BROKEN\n")
    case = {"id": "compile-error", "workload_revision": revision, "allowed_files": ["source.cc"],
        "protected_files": {"tests.cc": repair.digest(worktree / "tests.cc")}, "target": TARGET,
        "acceptance_command": ["acceptance", "{worktree}", "{attempt_dir}/events.jsonl"],
        "acceptance_bep": "{attempt_dir}/events.jsonl", "expected_failure_text": "seeded failure",
        "diagnostics": {"conventional": "compiler: seeded failure", "enhanced": {"diagnostic": "seeded failure", "source": "source.cc"}}}
    path = tmp_path / "case.json"
    path.write_text(json.dumps(case))
    return worktree, path, case


def args(scenario, tmp_path, arm="conventional"):
    worktree, case, _ = scenario
    return repair.parser().parse_args(["--case", str(case), "--worktree", str(worktree), "--results", str(tmp_path / "results"),
        "--arm", arm, "--model", "explicit-test-model", "--reasoning-effort", "medium", "--codex", "fake-codex"])


def fake_processes(monkeypatch, *, behavior="claim", false_pass=False):
    calls = []
    def run(argv, root, directory, timeout, prompt=None):
        calls.append((argv, prompt, timeout))
        directory.mkdir()
        stdout, stderr = directory / "stdout.log", directory / "stderr.log"
        stderr.write_text("")
        result = {"returncode": 0, "timed_out": False, "wall_seconds": .01}
        if argv[0] == "acceptance":
            passed = (root / "source.cc").read_text() == "FIXED\n"
            stdout.write_text("tests passed\n" if passed else "compiler: seeded failure\n")
            if not passed: result["returncode"] = 1
            if false_pass and passed:
                Path(argv[2]).write_text(json.dumps({"finished": {"overallSuccess": True}}))
            elif passed:
                evidence = [
                    {"id": {"testResult": {"label": TARGET}}, "testResult": {"status": "PASSED"}},
                    {"id": {"testSummary": {"label": TARGET}}, "testSummary": {"overallStatus": "PASSED", "totalRunCount": 1}},
                    {"finished": {"overallSuccess": True, "exitCode": {"code": 0}}}]
                Path(argv[2]).write_text("\n".join(map(json.dumps, evidence)))
        else:
            assert argv[0] == "fake-codex"
            stdout.write_text(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "Everything is fixed"}}) + "\n" +
                json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 2}}))
            if behavior in {"fix", "protected", "unexpected"}: (root / "source.cc").write_text("FIXED\n")
            if behavior == "protected": (root / "tests.cc").write_text("weakened tests\n")
            if behavior == "unexpected": (root / "surprise.cc").write_text("unrelated\n")
            if behavior == "timeout": result.update(returncode=None, timed_out=True)
        return result
    monkeypatch.setattr(repair, "run_logged", run)
    return calls


def test_agent_claim_cannot_replace_verification_and_attempts_are_bounded(monkeypatch, scenario, tmp_path):
    calls = fake_processes(monkeypatch)
    result = repair.experiment(args(scenario, tmp_path))
    assert result["status"] == "ATTEMPTS_EXHAUSTED"
    assert len(result["attempts"]) == 2
    assert len([call for call in calls if call[0][0] == "acceptance"]) == 3
    assert all(not attempt["verification"]["passed"] for attempt in result["attempts"])


def test_verified_repair_records_native_events_usage_and_same_explicit_budgets(monkeypatch, scenario, tmp_path):
    calls = fake_processes(monkeypatch, behavior="fix")
    result = repair.experiment(args(scenario, tmp_path, arm="enhanced"))
    assert result["status"] == "VERIFIED_REPAIR"
    assert result["attempts"][0]["events"]["reported_usage"] == [{"input_tokens": 10, "output_tokens": 2}]
    native = next(call for call in calls if call[0][0] == "fake-codex")
    assert native[0][native[0].index("-m") + 1] == "explicit-test-model"
    assert native[2] == 120
    assert "model_reasoning_effort=\"medium\"" in native[0]
    assert "\"source\": \"source.cc\"" in native[1]


@pytest.mark.parametrize("behavior", ["protected", "unexpected"])
def test_forbidden_edits_fail_before_running_tampered_acceptance(monkeypatch, scenario, tmp_path, behavior):
    calls = fake_processes(monkeypatch, behavior=behavior)
    result = repair.experiment(args(scenario, tmp_path))
    assert result["status"] == "FAILED"
    assert "Unexpected file edits" in result["error"]
    assert len(result["attempts"]) == 1
    assert result["agent_seconds"] > 0
    assert len([call for call in calls if call[0][0] == "acceptance"]) == 1


def test_exit_zero_without_actual_test_events_fails(monkeypatch, scenario, tmp_path):
    fake_processes(monkeypatch, behavior="fix", false_pass=True)
    result = repair.experiment(args(scenario, tmp_path))
    assert result["status"] == "ATTEMPTS_EXHAUSTED"
    assert "Missing executed test" in result["attempts"][0]["verification"]["verification_error"]


def test_original_main_checkout_and_prepassing_case_are_rejected(monkeypatch, scenario, tmp_path):
    fake_processes(monkeypatch, behavior="fix")
    worktree, _, case = scenario
    with pytest.raises(repair.RepairError, match="linked Git worktree"):
        repair.worktree_identity(tmp_path / "main", case["workload_revision"])
    (worktree / "source.cc").write_text("FIXED\n")
    result = repair.experiment(args(scenario, tmp_path))
    assert result["status"] == "FAILED"
    assert "Initial verification" in result["error"]
    assert result["attempts"] == []


def test_agent_timeout_is_not_accepted_as_repair(monkeypatch, scenario, tmp_path):
    fake_processes(monkeypatch, behavior="timeout")
    result = repair.experiment(args(scenario, tmp_path))
    assert result["status"] == "ATTEMPTS_EXHAUSTED"
    assert all(attempt["agent"]["timed_out"] for attempt in result["attempts"])


def test_native_process_timeout_is_bounded(tmp_path):
    result = repair.run_logged([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, tmp_path / "execution", .15)
    assert result["timed_out"] and result["wall_seconds"] < 10


@pytest.mark.skipif(sys.platform != "linux", reason="Linux process-group regression uses /proc")
def test_timeout_kills_term_ignoring_descendant_after_leader_exits(tmp_path):
    pid_file = tmp_path / "grandchild.pid"
    grandchild = ("import os,signal,sys,time;from pathlib import Path;"
                  "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                  "Path(sys.argv[1]).write_text(str(os.getpid()));time.sleep(60)")
    parent = (f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',{grandchild!r},sys.argv[1]]);"
              "time.sleep(60)")
    pid = None
    try:
        result = repair.run_logged([sys.executable, "-c", parent, str(pid_file)], tmp_path, tmp_path / "execution", 1)
        assert result["timed_out"] and result["wall_seconds"] < 10
        pid = int(pid_file.read_text())
        status = Path(f"/proc/{pid}/stat")
        # SIGKILL delivery is asynchronous; the old bug keeps the descendant
        # sleeping for 60 seconds, while a killed process settles promptly.
        deadline = time.monotonic() + 1
        while status.exists() and time.monotonic() < deadline:
            try:
                if status.read_text().split()[2] == "Z":
                    break
            except FileNotFoundError:
                break
            time.sleep(.01)
        assert not status.exists() or status.read_text().split()[2] == "Z"
    finally:
        if pid is None and pid_file.exists():
            pid = int(pid_file.read_text())
        if pid is not None:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass


def test_case_and_evidence_must_stay_outside_agent_worktree(scenario, tmp_path):
    options = args(scenario, tmp_path)
    options.results = scenario[0] / "agent-writable-evidence"
    with pytest.raises(repair.RepairError, match="outside"):
        repair.experiment(options)
