"""Compare restored real gRPC outputs; mutate only copied negative controls."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from harness import artifacts, baseline
from harness.accept_grpc import verify_gtest_xml


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    return artifacts.write_new_json(path, value)


def recipes(path):
    result, outputs = {}, []
    for entry in baseline.read_json_stream(path):
        if entry.get("mnemonic") not in {"CppCompile", "CppLink"}:
            continue
        names = tuple(sorted(artifacts.relative_name(x) for x in entry["listedOutputs"]))
        key = entry["mnemonic"] + ":" + "|".join(names)
        if not names or key in result or entry.get("exitCode", 0):
            raise ValueError("Ambiguous, failed or missing C++ action outputs")
        inputs = {item["path"]: item for item in entry["inputs"]}
        response = {}
        for argument in entry["commandArgs"]:
            if argument.startswith("@"):
                # Parameter-file contents are part of the recipe, even when the
                # remote client's virtual input was never written to local disk.
                name = artifacts.relative_name(argument[1:])
                item = inputs[name]["digest"]
                if item.get("hashFunctionName") != "SHA-256":
                    raise ValueError("Unidentified response-file digest function")
                response[name] = item
        result[key] = {"arguments": entry["commandArgs"], "environment": sorted(entry["environmentVariables"], key=lambda x: x["name"]),
                       "response_file_digests": response}
        if entry["mnemonic"] == "CppLink":
            outputs.extend(names)
    return result, sorted(outputs)


def inspect_run(name, raw, work):
    directory = raw / name
    summary = json.loads((directory / "summary.json").read_bytes())
    if summary["status"] != "VERIFIED" or summary["revision"] != summary["revision_after"] or summary["tracked_status_after"]:
        raise ValueError(f"{name}: build is not verified/restored")
    last = summary["runs"][-1]
    if last["name"] != "header_restored" or last["returncode"] or last["mutation"] is not None:
        raise ValueError(f"{name}: last build is not successful restored control")
    bep = directory / "header_restored/bep.jsonl"
    evidence = baseline.verify_bep(bep, summary["target"])
    root = work / "bazel-state" / name / "execroot/com_github_grpc_grpc"
    xml = root / "bazel-out/k8-fastbuild/testlogs/test/core/gprpp/time_test/test.xml"
    tests = verify_gtest_xml(xml, not_before_ns=0)
    results = [json.loads(line)["testResult"] for line in bep.read_text().splitlines() if "testResult" in json.loads(line)]
    if len(results) != 1:
        raise ValueError("Ambiguous final BEP test attempt")
    outputs = [x for x in results[0]["testActionOutput"] if x["name"] == "test.xml"]
    if len(outputs) != 1:
        raise ValueError("BEP does not identify one XML output")
    uri = urlparse(outputs[0]["uri"])
    if uri.scheme == "bytestream":
        digest, size = uri.path.rsplit("/", 2)[-2:]
        if tests["xml_sha256"] != digest or xml.stat().st_size != int(size):
            raise ValueError("Current XML differs from final BEP blob")
    elif uri.scheme == "file":
        if Path(unquote(uri.path)).resolve() != xml.resolve() or xml.stat().st_mtime_ns < int(results[0]["testAttemptStartMillisEpoch"]) * 1_000_000 - 1_000_000_000:
            raise ValueError("Current XML does not match final BEP location/time")
    else:
        raise ValueError("Unsupported BEP XML URI")
    cold, linked = recipes(directory / "cold/execution.json")
    restored, _ = recipes(directory / "header_restored/execution.json")
    if any(key not in cold or value != cold[key] for key, value in restored.items()):
        raise ValueError("Restored compilation/link recipes differ from cold baseline")
    return summary, root, cold, linked, {"bep": evidence, "gtest": tests, "xml_uri": outputs[0]["uri"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True)
    parser.add_argument("--work", type=Path, default=Path("/work"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--image-id", required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    report = {"status": "FAILED", "scope": "Restored original source/header: local clean-state build versus remote incremental-restored outputs. Not a semantic-mutant clean-build comparison or all invalidations."}
    try:
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", args.image_id):
            raise ValueError("Require actual inspected immutable image ID")
        local, local_root, local_recipes, local_paths, local_evidence = inspect_run("baseline-002", args.raw, args.work)
        remote, remote_root, remote_recipes, remote_paths, remote_evidence = inspect_run("remote-002", args.raw, args.work)
        if local_recipes != remote_recipes:
            write(args.output / "recipe-mismatch.json", {"different_keys": sorted(k for k in local_recipes.keys() | remote_recipes.keys() if local_recipes.get(k) != remote_recipes.get(k))})
            raise ValueError("Local/remote semantic recipes differ; comparison stopped")
        if len(local_paths) != 71 or local_paths != remote_paths or len(set(local_paths)) != 71:
            raise ValueError("Expected exactly the same 71 explicit CppLink outputs")
        revision = baseline.git(args.work / "grpc", "rev-parse", "HEAD")
        if revision != local["revision"] or revision != remote["revision"] or baseline.git(args.work / "grpc", "status", "--porcelain", "--untracked-files=no"):
            raise ValueError("Current source is not clean at both recorded revisions")
        for relative, expected in local["original_input_sha256"].items():
            if sha((args.work / "grpc" / relative).read_bytes()) != expected or remote["original_input_sha256"][relative] != expected:
                raise ValueError("Mutation input was not restored")
        config = sha(json.dumps(local_recipes, sort_keys=True, separators=(",", ":")).encode())
        provenance = {"workload_revision": revision, "configuration_fingerprint": config, "toolchain_fingerprint": args.image_id}
        write(args.output / "semantic-recipes.json", local_recipes)
        for label, source in [("reference", local_root), ("candidate", remote_root)]:
            live = artifacts.create_manifest(source, local_paths, provenance)
            destination = args.output / label
            destination.mkdir()
            for relative in local_paths:
                target = destination / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                # Preserve exact bytes, not Bazel's read-only output mode: only
                # these evidence copies must remain writable for negative cases.
                shutil.copyfile(source / relative, target)
            copied = artifacts.create_manifest(destination, local_paths, provenance)
            if copied["files"] != live["files"]:
                raise ValueError("Artifact changed during evidence copy")
            write(args.output / f"{label}.json", copied)
        pin = sha((args.output / "reference.json").read_bytes())
        compare = lambda: artifacts.compare_manifests(args.output / "reference.json", args.output / "candidate.json", reference_root=args.output / "reference", candidate_root=args.output / "candidate", reference_sha256=pin)
        positive = compare()
        controls = []
        binary = next(p for p in local_paths if p.endswith("/time_test"))
        library = next(p for p in local_paths if p.endswith(".so"))
        for kind, relative in [("corrupt_copied_binary", binary), ("missing_copied_library", library)]:
            target = args.output / "candidate" / relative
            try:
                if kind.startswith("corrupt"):
                    with target.open("ab") as stream:
                        stream.write(b"AgentBuild deliberately incorrect copied artifact\n")
                else:
                    target.unlink()
                try:
                    compare()
                except artifacts.ArtifactError as exc:
                    controls.append({"case": kind, "status": "REJECTED_AS_REQUIRED", "reason": str(exc), "path": relative})
                else:
                    raise ValueError(f"Oracle accepted {kind}")
            finally:
                shutil.copyfile(args.output / "reference" / relative, target)
        final = compare()
        report.update(status="VERIFIED", image_id=args.image_id, semantic_recipe_count=len(local_recipes),
                      linked_artifact_count=len(local_paths), local_test_evidence=local_evidence, remote_test_evidence=remote_evidence,
                      reference_manifest_sha256=pin, positive=positive, negative_controls=controls, restored_comparison=final,
                      script_sha256=sha(Path(__file__).read_bytes()))
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    write(args.output / "report.json", report)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
