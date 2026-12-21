import copy
import hashlib
import json
import os
from pathlib import Path

import pytest

from harness import artifacts


PROVENANCE = dict(workload_revision="a" * 40, configuration_fingerprint="configuration-v1", toolchain_fingerprint="clang14-image-digest")
NAMES = ["bazel-out/bin/time_test", "bazel-out/bin/libgrpc_support.so"]


@pytest.fixture
def builds(tmp_path):
    roots = [tmp_path / "clean-execroot", tmp_path / "incremental-execroot"]
    for root in roots:
        (root / "bazel-out/bin").mkdir(parents=True)
        for name in NAMES:
            (root / name).write_bytes((name + ":same deterministic bytes\n").encode())
    return roots


def manifests(tmp_path, roots, *, candidate_names=None, provenance=None):
    paths = [tmp_path / "clean.json", tmp_path / "incremental.json"]
    ref = artifacts.create_manifest(roots[0], NAMES, PROVENANCE)
    candidate = artifacts.create_manifest(roots[1], candidate_names or NAMES, provenance or PROVENANCE)
    pin = artifacts.write_new_json(paths[0], ref)
    artifacts.write_new_json(paths[1], candidate)
    return paths, pin


def compare(paths, roots, pin):
    return artifacts.compare_manifests(paths[0], paths[1], reference_root=roots[0], candidate_root=roots[1], reference_sha256=pin)


def test_equal_explicit_outputs_require_live_roots_and_pinned_reference(tmp_path, builds):
    paths, pin = manifests(tmp_path, builds)
    result = compare(paths, builds, pin)
    assert result["status"] == "ARTIFACT_EQUIVALENT"
    assert result["artifact_count"] == 2
    assert "not build freshness" in result["scope"]
    with pytest.raises(artifacts.ArtifactError, match="pinned"):
        compare(paths, builds, "b" * 64)


def test_wrong_or_stale_bytes_cannot_be_hidden_by_candidate_manifest(tmp_path, builds):
    paths, pin = manifests(tmp_path, builds)
    (builds[1] / NAMES[0]).write_bytes(b"wrong output")
    with pytest.raises(artifacts.ArtifactError, match="live artifact"):
        compare(paths, builds, pin)
    # A freshly generated self-consistent manifest still cannot make wrong bytes
    # equivalent to the independently pinned reference.
    paths[1].unlink()
    artifacts.write_new_json(paths[1], artifacts.create_manifest(builds[1], NAMES, PROVENANCE))
    with pytest.raises(artifacts.ArtifactError, match="bytes/size differ"):
        compare(paths, builds, pin)


def test_missing_and_extra_artifact_keys_are_rejected(tmp_path, builds):
    paths, pin = manifests(tmp_path, builds, candidate_names=NAMES[:1])
    with pytest.raises(artifacts.ArtifactError, match="missing"):
        compare(paths, builds, pin)
    (builds[1] / "extra.so").write_bytes(b"extra")
    paths[1].unlink()
    artifacts.write_new_json(paths[1], artifacts.create_manifest(builds[1], NAMES + ["extra.so"], PROVENANCE))
    with pytest.raises(artifacts.ArtifactError, match="extra"):
        compare(paths, builds, pin)


def test_provenance_and_reference_tampering_fail_closed(tmp_path, builds):
    changed = dict(PROVENANCE, toolchain_fingerprint="different-toolchain")
    paths, pin = manifests(tmp_path, builds, provenance=changed)
    with pytest.raises(artifacts.ArtifactError, match="provenance"):
        compare(paths, builds, pin)
    original = paths[0].read_text()
    data = json.loads(original)
    data["files"][0]["sha256"] = "0" * 64
    paths[0].write_text(json.dumps(data))
    with pytest.raises(artifacts.ArtifactError, match="pinned"):
        compare(paths, builds, pin)


def test_candidate_cannot_redirect_comparison_to_clean_root(tmp_path, builds):
    paths, pin = manifests(tmp_path, builds)
    data = json.loads(paths[1].read_text())
    data["root"] = str(builds[0].resolve())
    paths[1].write_text(json.dumps(data))
    with pytest.raises(artifacts.ArtifactError, match="explicit root"):
        compare(paths, builds, pin)


def test_same_resolved_roots_cannot_establish_independent_candidate(tmp_path, builds):
    paths, pin = manifests(tmp_path, [builds[0], builds[0]])
    with pytest.raises(artifacts.ArtifactError, match="must be distinct"):
        compare(paths, [builds[0], builds[0]], pin)
    alias = tmp_path / "clean-alias"
    symlink_or_skip(builds[0], alias)
    with pytest.raises(artifacts.ArtifactError, match="must be distinct"):
        compare(paths, [builds[0], alias], pin)


def test_manifest_schema_rejects_ambiguous_records(tmp_path, builds):
    valid = artifacts.create_manifest(builds[0], NAMES, PROVENANCE)
    path = tmp_path / "bad.json"
    for mutate in [
        lambda d: d.update(unrecognized="PASS"),
        lambda d: d["files"].append(copy.deepcopy(d["files"][0])),
        lambda d: d["files"][0].update(size=True),
        lambda d: d["files"][0].update(sha256="not-a-digest"),
        lambda d: d["files"][0].update(path="../secret"),
    ]:
        bad = copy.deepcopy(valid)
        mutate(bad)
        path.write_text(json.dumps(bad))
        with pytest.raises(artifacts.ArtifactError):
            artifacts.load_manifest(path)
    path.write_text('{"schema":"first","schema":"second"}')
    with pytest.raises(artifacts.ArtifactError, match="Duplicate JSON"):
        artifacts.load_manifest(path)


def test_paths_and_explicit_selection_cannot_escape_root(tmp_path, builds):
    for name in ["../secret", "/absolute", "./relative", "nested//file", "C:/secret", "windows\\file"]:
        with pytest.raises(artifacts.ArtifactError):
            artifacts.create_manifest(builds[0], [name], PROVENANCE)
    for names in [[], [NAMES[0], NAMES[0]], ["missing"]]:
        with pytest.raises(artifacts.ArtifactError):
            artifacts.create_manifest(builds[0], names, PROVENANCE)
    with pytest.raises(artifacts.ArtifactError, match="regular file"):
        artifacts.create_manifest(builds[0], ["bazel-out/bin"], PROVENANCE)


def symlink_or_skip(source, destination):
    try:
        destination.symlink_to(source)
    except OSError as exc:
        pytest.skip(f"Host cannot create symlinks: {exc}")


def test_runfile_symlink_inside_root_is_allowed_but_escape_is_rejected(tmp_path, builds):
    inside = builds[0] / "runfile"
    symlink_or_skip(builds[0] / NAMES[0], inside)
    manifest = artifacts.create_manifest(builds[0], ["runfile"], PROVENANCE)
    assert manifest["files"][0]["sha256"] == hashlib.sha256((builds[0] / NAMES[0]).read_bytes()).hexdigest()
    outside = tmp_path / "outside"
    outside.write_bytes(b"not a build artifact")
    symlink_or_skip(outside, builds[0] / "escape")
    with pytest.raises(artifacts.ArtifactError, match="escapes"):
        artifacts.create_manifest(builds[0], ["escape"], PROVENANCE)


def test_missing_live_file_and_changed_reference_are_rejected(tmp_path, builds):
    paths, pin = manifests(tmp_path, builds)
    (builds[1] / NAMES[0]).unlink()
    with pytest.raises(artifacts.ArtifactError, match="missing"):
        compare(paths, builds, pin)
    (builds[1] / NAMES[0]).write_bytes(b"restored wrong")
    (builds[0] / NAMES[0]).write_bytes(b"reference changed after snapshot")
    with pytest.raises(artifacts.ArtifactError, match="Reference live"):
        compare(paths, builds, pin)


def test_cli_manifest_creation_and_comparison(tmp_path, builds, capsys):
    paths = [tmp_path / "clean.json", tmp_path / "candidate.json"]
    listing = tmp_path / "files.txt"
    listing.write_text("\n".join(NAMES))
    for root, output in zip(builds, paths):
        assert artifacts.main(["create", "--root", str(root), "--files-from", str(listing),
            "--workload-revision", PROVENANCE["workload_revision"],
            "--configuration-fingerprint", PROVENANCE["configuration_fingerprint"],
            "--toolchain-fingerprint", PROVENANCE["toolchain_fingerprint"], "--output", str(output)]) == 0
    pin = hashlib.sha256(paths[0].read_bytes()).hexdigest()
    assert artifacts.main(["compare", "--reference", str(paths[0]), "--candidate", str(paths[1]),
        "--reference-root", str(builds[0]), "--candidate-root", str(builds[1]), "--reference-sha256", pin]) == 0
    assert '"status": "ARTIFACT_EQUIVALENT"' in capsys.readouterr().out
