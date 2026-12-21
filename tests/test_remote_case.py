"""Acceptance-counterexample tests; fixture logs are not workload evidence."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from harness import baseline, remote_case

TARGET = "//test/core/gprpp:time_test"


class CaseVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.metadata = {"worker_successful_cpp_compile_counts": {}, "executed_action_count": 1,
                         "error_record_count": 0, "records": []}
        self.patch = patch.object(remote_case.remote_metadata, "summarize_remote_log", side_effect=lambda p: self.metadata)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.events = [
            {"id": {"testResult": {"label": TARGET}}, "testResult": {"status": "PASSED"}},
            {"id": {"testSummary": {"label": TARGET}}, "testSummary": {"overallStatus": "PASSED", "totalRunCount": 1}},
            {"finished": {"overallSuccess": True, "exitCode": {"code": 0}}},
        ]
        self.write_bep()
        (self.path / "stderr.log").write_text("UNAVAILABLE: connection refused\n")

    def write_bep(self):
        (self.path / "bep.jsonl").write_text("\n".join(map(json.dumps, self.events)))

    def execution(self, *entries):
        (self.path / "execution.json").write_text("\n".join(map(json.dumps, entries)))

    def test_warm_requires_actual_cache_reuse_and_no_uncached_cpp_work(self):
        self.execution({"mnemonic": "CppCompile", "runner": "remote cache hit", "cacheHit": True})
        self.assertEqual(remote_case.verify_case("warm", self.path, [TARGET], 0)["cpp_remote_cache_hits"], 1)
        self.execution({"mnemonic": "CppCompile", "runner": "remote", "cacheHit": False})
        with self.assertRaisesRegex(baseline.VerificationError, "Warm"):
            remote_case.verify_case("warm", self.path, [TARGET], 0)

    def test_uncached_requires_worker_metadata_and_remote_spawn_evidence(self):
        self.execution({"mnemonic": "CppCompile", "runner": "remote", "cacheHit": False})
        with self.assertRaisesRegex(baseline.VerificationError, "worker evidence"):
            remote_case.verify_case("uncached", self.path, [TARGET], 0)
        self.metadata["worker_successful_cpp_compile_counts"] = {"worker-a": 1}
        self.assertEqual(remote_case.verify_case("uncached", self.path, [TARGET], 0)["tests"][0]["status"], "PASSED")

    def test_local_cpp_fallback_is_rejected_even_when_tests_pass(self):
        self.execution({"mnemonic": "CppCompile", "runner": "linux-sandbox", "cacheHit": False})
        with self.assertRaisesRegex(baseline.VerificationError, "local runner"):
            remote_case.verify_case("uncached", self.path, [TARGET], 0)

    def test_recovered_rpc_failure_is_retained_beside_final_test_and_worker_evidence(self):
        self.execution({"mnemonic": "CppCompile", "runner": "remote", "cacheHit": False})
        self.metadata.update(worker_successful_cpp_compile_counts={"worker-b": 1}, error_record_count=1)
        result = remote_case.verify_case("uncached", self.path, [TARGET], 0)
        self.assertEqual(result["observed_remote_error_records"], 1)
        self.assertEqual(result["tests"][0]["status"], "PASSED")

    def test_cached_or_missing_acceptance_test_cannot_pass_warm_case(self):
        self.execution({"mnemonic": "CppCompile", "runner": "remote cache hit", "cacheHit": True})
        self.events[0]["testResult"]["cachedRemotely"] = True
        self.write_bep()
        with self.assertRaisesRegex(baseline.VerificationError, "cached"):
            remote_case.verify_case("warm", self.path, [TARGET], 0)
        self.events = self.events[1:]
        self.write_bep()
        with self.assertRaisesRegex(baseline.VerificationError, "Missing executed"):
            remote_case.verify_case("warm", self.path, [TARGET], 0)

    def test_unavailable_requires_failure_cause_and_zero_execution(self):
        self.metadata["executed_action_count"] = 0
        evidence = remote_case.verify_case("unavailable", self.path, [TARGET], 36)
        self.assertFalse(evidence["execution_log_present"])
        with self.assertRaisesRegex(baseline.VerificationError, "unexpectedly succeeded"):
            remote_case.verify_case("unavailable", self.path, [TARGET], 0)
        (self.path / "stderr.log").write_text("Syntax error in BUILD file")
        with self.assertRaisesRegex(baseline.VerificationError, "does not establish"):
            remote_case.verify_case("unavailable", self.path, [TARGET], 1)

    def test_reused_output_base_is_rejected_before_bazel_runs(self):
        output_base = self.path / "state"
        output_base.mkdir()
        (output_base / "old-action").touch()
        args = remote_case.argparse.Namespace(workload=self.path, results=self.path / "fresh-evidence",
            output_base=output_base, bazel="not-invoked", mode="warm", target=[TARGET],
            endpoint="grpc://storage:8980", image_id="sha256:" + "a" * 64, command_timeout_seconds=300)
        (self.path / ".bazelversion").write_text("6.4.0\n")
        with patch.object(baseline, "git", side_effect=lambda root, *args: remote_case.REVISION if args[0] == "rev-parse" else ""), \
             patch.object(baseline, "implementation_evidence", return_value={}), \
             patch.object(remote_case.CaseRunner, "command", side_effect=AssertionError("Bazel must not run")):
            self.assertEqual(remote_case.CaseRunner(args).run(), 1)
        summary = json.loads((args.results / "summary.json").read_text())
        self.assertIn("fresh path", summary["error"])


if __name__ == "__main__":
    unittest.main()
