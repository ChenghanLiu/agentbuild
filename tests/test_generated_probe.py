"""Regression fixtures use the nested layout observed in generated-001."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from harness import artifacts, baseline, generated_probe

PREFIX = "bazel-out/k8-fastbuild/bin/src/proto/grpc/testing/"
NESTED = "_virtual_imports/_messages_gen_proto_only/src/proto/grpc/testing/"
NAMES = [NESTED + "messages_gen.pb.h", NESTED + "messages_gen.pb.cc",
         "lib_messages_gen_proto_only.a", "lib_messages_gen_proto_only.so"]


class GeneratedOutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.output_base = self.directory / "state"
        self.source_root = self.output_base / "execroot/com_github_grpc_grpc/bazel-out"
        self.stage = self.directory / "stage"
        self.stage.mkdir()
        self.entries = []
        for index, name in enumerate(NAMES):
            path = PREFIX + name
            content = f"public generated fixture {index}\n".encode()
            actual = self.source_root / path.removeprefix("bazel-out/")
            actual.parent.mkdir(parents=True, exist_ok=True)
            actual.write_bytes(content)
            self.entries.append({"mnemonic": "GenProto" if index < 2 else "CppLink",
                "actualOutputs": [{"path": path, "digest": {"hash": hashlib.sha256(content).hexdigest(),
                    "sizeBytes": str(len(content)), "hashFunctionName": "SHA-256"}}]})
        self.provenance = {"workload_revision": generated_probe.REVISION,
            "configuration_fingerprint": "fixture-config", "toolchain_fingerprint": "fixture-toolchain"}
        self.write_log()

    def tearDown(self):
        for path in self.directory.rglob("*"):
            if path.is_file():
                path.chmod(0o644)
        self.temp.cleanup()

    def write_log(self):
        (self.stage / "execution.json").write_text("\n".join(map(json.dumps, self.entries)))

    def snapshot(self):
        return generated_probe.snapshot_outputs(self.output_base, self.stage, self.provenance)

    def test_captured_nested_outputs_and_compiled_libraries_are_snapshotted(self):
        result = self.snapshot()
        expected = {"k8-fastbuild/bin/src/proto/grpc/testing/" + name for name in NAMES}
        self.assertEqual({record["path"] for record in result["files"]}, expected)
        artifacts.verify_live(json.loads(Path(result["manifest"]).read_text()), Path(result["root"]), "Snapshot")

    def test_files_without_actual_output_records_are_not_evidence(self):
        self.entries = []
        self.write_log()
        with self.assertRaisesRegex(baseline.VerificationError, "header/source outputs missing"):
            self.snapshot()

    def test_unknown_output_prefix_cannot_substitute_for_recorded_header(self):
        self.entries[0]["actualOutputs"][0]["path"] = "bazel-out/k8-fastbuild/bin/external/unrelated/messages_gen.pb.h"
        self.write_log()
        with self.assertRaisesRegex(baseline.VerificationError, "header/source outputs missing"):
            self.snapshot()

    def test_missing_live_recorded_output_fails(self):
        (self.source_root / (PREFIX + NAMES[0]).removeprefix("bazel-out/")).unlink()
        with self.assertRaisesRegex(artifacts.ArtifactError, "missing"):
            self.snapshot()

    def test_recorded_digest_disagreement_and_path_traversal_fail(self):
        self.entries[0]["actualOutputs"][0]["digest"]["hash"] = "0" * 64
        self.write_log()
        with self.assertRaisesRegex(baseline.VerificationError, "recorded execution digest"):
            self.snapshot()
        self.entries[0]["actualOutputs"][0]["path"] = PREFIX + "../../messages_gen.pb.h"
        self.write_log()
        with self.assertRaisesRegex(artifacts.ArtifactError, "canonical"):
            self.snapshot()

    def test_missing_compiled_library_cannot_pass_header_source_only(self):
        self.entries = self.entries[:2]
        self.write_log()
        with self.assertRaisesRegex(baseline.VerificationError, "library output missing"):
            self.snapshot()


class ProtoMutationTests(unittest.TestCase):
    def test_mutation_preserves_original_bytes_and_uses_unused_tag(self):
        source = b"message SimpleRequest {\r\n  int32 old_field = 1;\r\n}\r\n"
        updated = generated_probe.mutate_proto(source)
        self.assertEqual(updated.replace(b"  int32 agentbuild_probe = 50000;\r\n", b""), source)
        for unsafe in [source.replace(b"= 1", b"= 50000"), source.replace(b"old_field", b"agentbuild_probe"),
                       source.replace(b"  int32", b"  reserved 50000;\r\n  int32")]:
            with self.subTest(unsafe=unsafe), self.assertRaises(baseline.VerificationError):
                generated_probe.mutate_proto(unsafe)


if __name__ == "__main__":
    unittest.main()
