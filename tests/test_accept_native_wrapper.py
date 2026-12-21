"""Exercise trusted root validation and Docker arguments without services."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux/WSL Bash wrapper")
SCRIPT = Path(__file__).resolve().parents[1] / "scripts/accept-native.sh"
IMAGE = "sha256:" + "a" * 64


@pytest.fixture
def experiment(tmp_path):
    root = tmp_path / "fresh-experiment-root"
    worktree, evidence = root / "worktree", root / "evidence"
    worktree.mkdir(parents=True)
    evidence.mkdir()
    (worktree / ".git").write_text("gitdir: fixture; Docker is mocked\n")
    binary = tmp_path / "bin"
    binary.mkdir()
    docker = binary / "docker"
    docker.write_text("#!/usr/bin/env python3\nimport json,os,sys\n"
                      "with open(os.environ['MOCK_DOCKER_LOG'],'a') as f:f.write(json.dumps(sys.argv[1:])+'\\n')\n"
                      "if sys.argv[1:3]==['image','inspect']:print(os.environ['MOCK_IMAGE_ID'])\n"
                      "elif sys.argv[1]=='inspect':print('0')\n")
    docker.chmod(0o755)
    log = tmp_path / "docker.jsonl"
    env = dict(os.environ, PATH=str(binary) + os.pathsep + os.environ["PATH"],
               MOCK_DOCKER_LOG=str(log), MOCK_IMAGE_ID=IMAGE)
    return root, worktree, evidence, log, env


def run_wrapper(experiment, root=None, worktree=None, evidence=None):
    default_root, default_worktree, default_evidence, _, env = experiment
    return subprocess.run(["bash", str(SCRIPT), str(worktree or default_worktree), str(evidence or default_evidence),
                           "fixture-case", IMAGE, str(root or default_root)], env=env, capture_output=True, text=True, timeout=15)


def test_explicit_new_root_is_mounted_and_uses_worktree_scoped_state(experiment):
    root, worktree, _, log, _ = experiment
    result = run_wrapper(experiment)
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    create = next(args for args in calls if args[0] == "create")
    assert f"type=bind,source={root},target={root}" in create
    assert str(worktree) in create
    output_base = create[create.index("--output-base") + 1]
    assert output_base.startswith("/work/native-state/fixture-case-")
    assert any(args[0] == "rm" for args in calls)


def test_filesystem_root_is_rejected_before_docker(experiment):
    result = run_wrapper(experiment, root=Path("/"))
    assert result.returncode == 2 and "scoped existing experiment root" in result.stderr
    assert not experiment[3].exists()


def test_escaped_worktree_and_nested_evidence_are_rejected(experiment, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / ".git").write_text("fixture\n")
    result = run_wrapper(experiment, worktree=outside)
    assert result.returncode == 2 and "worktree escapes" in result.stderr
    nested = experiment[1] / "evidence"
    nested.mkdir()
    result = run_wrapper(experiment, evidence=nested)
    assert result.returncode == 2 and "outside writable worktree" in result.stderr
    assert not experiment[3].exists()
