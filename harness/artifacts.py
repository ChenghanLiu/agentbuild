"""Compare explicit build artifacts against a pinned independent clean reference.

This checks byte equivalence of the named outputs. It does not establish that a
build was fresh, that tests ran, or that the named outputs are semantically correct.
Callers must independently establish successful builds/tests and their provenance.
Nondeterministic outputs are reported as different; no blind normalization occurs.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
from typing import Any


SCHEMA = "agentbuild.artifacts.v1"
PROVENANCE_KEYS = {"workload_revision", "configuration_fingerprint", "toolchain_fingerprint"}
MANIFEST_KEYS = {"schema", "root", "created_at_utc", "provenance", "files"}
FILE_KEYS = {"path", "size", "sha256"}
DIGEST = re.compile(r"[0-9a-f]{64}\Z")


class ArtifactError(RuntimeError):
    """Artifact evidence is incomplete, unsafe to read, or not equivalent."""


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def relative_name(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ArtifactError(f"Artifact path must be a canonical relative POSIX path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {".", ".."} for part in path.parts) or str(path) != value or value == ".":
        raise ArtifactError(f"Artifact path must be a canonical relative POSIX path: {value!r}")
    # Prevent Windows drive/UNC reinterpretation when evidence is inspected there.
    if ":" in path.parts[0] or "\n" in value or "\r" in value:
        raise ArtifactError(f"Unsupported artifact path: {value!r}")
    return value


def artifact_root(root: Path) -> Path:
    try:
        resolved = root.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ArtifactError(f"Artifact root is unavailable: {root}") from exc
    if not resolved.is_dir():
        raise ArtifactError(f"Artifact root is not a directory: {resolved}")
    return resolved


def fingerprint_file(root: Path, relative: str) -> dict[str, Any]:
    """Hash one regular file and reject symlink escape or concurrent replacement."""
    relative = relative_name(relative)
    original = root / relative
    try:
        resolved = original.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ArtifactError(f"Artifact is missing or a symlink is broken: {relative}") from exc
    if not resolved.is_relative_to(root):
        raise ArtifactError(f"Artifact symlink escapes its explicit root: {relative}")
    try:
        if not stat.S_ISREG(resolved.stat().st_mode):
            raise ArtifactError(f"Artifact is not a regular file: {relative}")
        with resolved.open("rb") as stream:
            # fstat binds metadata to the opened file, not a replaceable pathname.
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise ArtifactError(f"Artifact is not a regular file: {relative}")
            digest = hashlib.sha256()
            size = 0
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
            after = os.fstat(stream.fileno())
        current = original.resolve(strict=True)
        current_stat = current.stat()
    except ArtifactError:
        raise
    except (OSError, RuntimeError) as exc:
        raise ArtifactError(f"Cannot read artifact: {relative}: {exc}") from exc
    # On Windows, Python 3.12's path stat and fstat can disagree about ctime
    # (creation time versus change time). mtime and file identity remain useful;
    # POSIX ctime is additionally checked for changes during hashing.
    identity = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns,
        info.st_ctime_ns if os.name == "posix" else None)
    if current != resolved or identity(before) != identity(after) or identity(after) != identity(current_stat) or size != after.st_size:
        raise ArtifactError(f"Artifact changed while being read: {relative}")
    return {"path": relative, "size": size, "sha256": digest.hexdigest()}


def validate_provenance(provenance: Any) -> dict[str, str]:
    if not isinstance(provenance, dict) or set(provenance) != PROVENANCE_KEYS:
        raise ArtifactError(f"Provenance must contain exactly {sorted(PROVENANCE_KEYS)}")
    for key, value in provenance.items():
        if not isinstance(value, str) or not value.strip() or len(value) > 1024 or any(c in value for c in "\r\n\x00"):
            raise ArtifactError(f"Invalid provenance field: {key}")
    if not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", provenance["workload_revision"]):
        raise ArtifactError("workload_revision must be an immutable full Git commit ID")
    return provenance


def create_manifest(root: Path, files: list[str], provenance: dict[str, str]) -> dict:
    resolved = artifact_root(root)
    validate_provenance(provenance)
    names = [relative_name(name) for name in files]
    if not names or len(set(names)) != len(names):
        raise ArtifactError("Specify at least one artifact without duplicate paths")
    return {
        "schema": SCHEMA, "root": str(resolved),
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "provenance": dict(provenance),
        "files": [fingerprint_file(resolved, name) for name in sorted(names)],
    }


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ArtifactError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def load_manifest(path: Path) -> tuple[dict, str]:
    try:
        raw = path.read_bytes()
        data = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    except ArtifactError:
        raise
    except (OSError, ValueError, UnicodeError) as exc:
        raise ArtifactError(f"Cannot read manifest {path}: {exc}") from exc
    if not isinstance(data, dict) or set(data) != MANIFEST_KEYS or data.get("schema") != SCHEMA:
        raise ArtifactError(f"Invalid artifact manifest schema: {path}")
    validate_provenance(data["provenance"])
    if not isinstance(data["root"], str) or not Path(data["root"]).is_absolute():
        raise ArtifactError("Manifest root must be absolute")
    if not isinstance(data["created_at_utc"], str):
        raise ArtifactError("Manifest creation timestamp must be a string")
    files = data["files"]
    if not isinstance(files, list) or not files:
        raise ArtifactError("Manifest must contain explicit artifact records")
    names = set()
    for entry in files:
        if not isinstance(entry, dict) or set(entry) != FILE_KEYS:
            raise ArtifactError("Invalid artifact record schema")
        name = relative_name(entry["path"])
        if name in names:
            raise ArtifactError(f"Duplicate artifact record: {name}")
        names.add(name)
        if type(entry["size"]) is not int or entry["size"] < 0:
            raise ArtifactError(f"Invalid artifact size: {name}")
        if not isinstance(entry["sha256"], str) or not DIGEST.fullmatch(entry["sha256"]):
            raise ArtifactError(f"Invalid artifact digest: {name}")
    return data, digest_bytes(raw)


def verify_live(manifest: dict, root: Path, label: str) -> None:
    resolved = artifact_root(root)
    if str(resolved) != manifest["root"]:
        raise ArtifactError(f"{label} explicit root differs from manifest root")
    for record in manifest["files"]:
        actual = fingerprint_file(resolved, record["path"])
        if actual != record:
            raise ArtifactError(f"{label} live artifact differs from its manifest: {record['path']}")


def compare_manifests(reference_path: Path, candidate_path: Path, *, reference_root: Path,
                      candidate_root: Path, reference_sha256: str) -> dict:
    if not DIGEST.fullmatch(reference_sha256):
        raise ArtifactError("A pinned reference manifest SHA-256 is required")
    if artifact_root(reference_root) == artifact_root(candidate_root):
        raise ArtifactError("Reference and candidate roots must be distinct")
    reference, reference_digest = load_manifest(reference_path)
    candidate, candidate_digest = load_manifest(candidate_path)
    if reference_digest != reference_sha256:
        raise ArtifactError("Reference manifest does not match its independently pinned SHA-256")
    if reference["provenance"] != candidate["provenance"]:
        raise ArtifactError("Build provenance mismatch")
    reference_files = {entry["path"]: entry for entry in reference["files"]}
    candidate_files = {entry["path"]: entry for entry in candidate["files"]}
    missing = sorted(reference_files.keys() - candidate_files.keys())
    extra = sorted(candidate_files.keys() - reference_files.keys())
    if missing or extra:
        raise ArtifactError(f"Artifact path-set mismatch: missing={missing}, extra={extra}")
    # Rehash both explicit roots; a candidate cannot succeed by copying a trusted
    # manifest or by pointing its manifest to the clean build's root.
    verify_live(reference, reference_root, "Reference")
    verify_live(candidate, candidate_root, "Candidate")
    mismatches = [name for name in sorted(reference_files) if reference_files[name] != candidate_files[name]]
    if mismatches:
        raise ArtifactError(f"Artifact bytes/size differ: {mismatches}; nondeterminism requires investigation")
    return {
        "status": "ARTIFACT_EQUIVALENT", "artifact_count": len(reference_files),
        "reference_manifest_sha256": reference_digest, "candidate_manifest_sha256": candidate_digest,
        "provenance": reference["provenance"], "paths": sorted(reference_files),
        "scope": "Exact bytes of explicit artifacts, rehashed from both roots; not build freshness or semantic correctness",
    }


def write_new_json(path: Path, data: dict) -> str:
    raw = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(raw)
    return digest_bytes(raw)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    commands = result.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Hash explicit outputs after an independently verified build")
    create.add_argument("--root", type=Path, required=True)
    create.add_argument("--file", action="append", default=[], help="Relative POSIX artifact path; repeatable")
    create.add_argument("--files-from", type=Path, help="UTF-8 file with one relative artifact path per line")
    create.add_argument("--workload-revision", required=True)
    create.add_argument("--configuration-fingerprint", required=True)
    create.add_argument("--toolchain-fingerprint", required=True)
    create.add_argument("--output", type=Path, required=True)
    compare = commands.add_parser("compare", help="Rehash live artifacts and compare with a pinned clean reference")
    compare.add_argument("--reference", type=Path, required=True)
    compare.add_argument("--candidate", type=Path, required=True)
    compare.add_argument("--reference-root", type=Path, required=True)
    compare.add_argument("--candidate-root", type=Path, required=True)
    compare.add_argument("--reference-sha256", required=True)
    compare.add_argument("--report", type=Path)
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "create":
            files = list(args.file)
            if args.files_from:
                files.extend(name for name in args.files_from.read_text(encoding="utf-8").splitlines() if name)
            provenance = {key: getattr(args, key) for key in PROVENANCE_KEYS}
            manifest = create_manifest(args.root, files, provenance)
            digest = write_new_json(args.output, manifest)
            report = {"status": "MANIFEST_CREATED", "path": str(args.output), "manifest_sha256": digest,
                      "artifact_count": len(manifest["files"]), "scope": "Named artifact snapshot only"}
        else:
            report = compare_manifests(args.reference, args.candidate, reference_root=args.reference_root,
                candidate_root=args.candidate_root, reference_sha256=args.reference_sha256)
            if args.report:
                write_new_json(args.report, report)
        print(json.dumps(report, sort_keys=True))
        return 0
    except (ArtifactError, OSError, ValueError) as exc:
        print(json.dumps({"status": "FAILED", "reason": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
