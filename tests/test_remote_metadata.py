"""Independent wire fixtures for the pinned Bazel/REAPI schema field numbers."""
import io
import unittest

from harness.remote_metadata import MetadataDecodeError, summarize_stream


def varint(number):
    number &= (1 << 64) - 1
    encoded = bytearray()
    while number > 127:
        encoded.append((number & 127) | 128)
        number >>= 7
    return bytes(encoded + bytes([number]))


def scalar(number, value):
    return varint(number << 3) + varint(value)


def message(number, value):
    if isinstance(value, str):
        value = value.encode()
    return varint((number << 3) | 2) + varint(len(value)) + value


def frame(payload):
    return varint(len(payload)) + payload


def timestamp(seconds, nanos=0):
    return scalar(1, seconds) + scalar(2, nanos)


def action_result(worker="worker-a", exit_code=0):
    metadata = message(1, worker) + message(7, timestamp(1700000000, 12)) + message(8, timestamp(1700000001, 34))
    return scalar(4, exit_code) + message(9, metadata)


def operation(worker="worker-a", cached=False, name="op-1", response_status=0, done=True):
    response = message(1, action_result(worker)) + scalar(2, int(cached)) + message(3, scalar(1, response_status))
    any_response = message(1, "type.googleapis.com/build.bazel.remote.execution.v2.ExecuteResponse") + message(2, response)
    return message(1, name) + scalar(3, int(done)) + message(5, any_response)


def log_entry(ops=(), *, method="Execute", rpc_status=0, request_metadata=True):
    method_name = "build.bazel.remote.execution.v2.Execution/" + method
    request = message(6, message(1, "abc123") + scalar(2, 42)) if method == "Execute" else message(1, "op-1")
    details = message(1, request) + b"".join(message(2, op) for op in ops)
    payload = message(3, method_name) + message(4, message(7 if method == "Execute" else 9, details))
    payload += message(2, scalar(1, rpc_status)) + message(5, timestamp(1700000000)) + message(6, timestamp(1700000002))
    if request_metadata:
        payload += message(1, message(2, "action-1") + message(3, "invocation-1") + message(5, "CppCompile") + message(6, "//grpc:target"))
    return frame(payload)


class RemoteMetadataTests(unittest.TestCase):
    def test_distinct_workers_with_successful_compilation_and_exact_timestamps(self):
        raw = log_entry([operation("worker-a", name="one")]) + log_entry([operation("worker-b", name="two")])
        summary = summarize_stream(io.BytesIO(raw))
        self.assertEqual(summary["worker_execution_counts"], {"worker-a": 1, "worker-b": 1})
        self.assertEqual(summary["worker_successful_cpp_compile_counts"], {"worker-a": 1, "worker-b": 1})
        self.assertEqual(summary["executed_action_count"], 2)
        record = summary["records"][0]
        self.assertEqual(record["action_digest"], {"hash": "abc123", "size_bytes": 42})
        self.assertEqual(record["execution_duration_ns"], 1000000022)
        self.assertEqual(record["timestamps"]["execution_start"]["unix_ns"], 1700000000000000012)
        self.assertEqual(record["rpc_start"]["rfc3339"], "2023-11-14T22:13:20.000000000Z")

    def test_cached_execute_metadata_is_historical_not_current_worker_evidence(self):
        summary = summarize_stream(io.BytesIO(log_entry([operation("old-worker", cached=True)])))
        self.assertEqual(summary["executed_action_count"], 0)
        self.assertEqual(summary["worker_execution_counts"], {})
        self.assertEqual(summary["cache_result_record_count"], 1)

    def test_action_cache_result_and_miss_do_not_establish_current_execution(self):
        name = message(3, "build.bazel.remote.execution.v2.ActionCache/GetActionResult")
        request = message(1, message(2, message(1, "cached-action") + scalar(2, 12)))
        hit = name + message(4, message(8, request + message(2, action_result("historic-worker"))))
        miss = name + message(2, scalar(1, 5)) + message(4, message(8, request))
        summary = summarize_stream(io.BytesIO(frame(hit) + frame(miss)))
        self.assertEqual(summary["worker_execution_counts"], {})
        self.assertEqual(summary["cache_result_record_count"], 1)
        self.assertEqual(summary["cache_miss_record_count"], 1)

    def test_wait_execution_credits_completion_but_duplicate_operation_is_not_double_counted(self):
        raw = log_entry([operation()]) + log_entry([operation()], method="WaitExecution", request_metadata=False)
        summary = summarize_stream(io.BytesIO(raw))
        self.assertEqual(len(summary["records"]), 2)
        self.assertEqual(summary["executed_action_count"], 1)

    def test_progress_operation_has_no_execution_evidence(self):
        progress = message(1, "op-1")
        self.assertEqual(summarize_stream(io.BytesIO(log_entry([progress])))["executed_action_count"], 0)

    def test_rpc_or_execution_error_never_credits_worker(self):
        for raw in (log_entry([], rpc_status=14), log_entry([operation()], rpc_status=14),
                    log_entry([operation(response_status=4)])):
            with self.subTest(raw=raw):
                summary = summarize_stream(io.BytesIO(raw))
                self.assertEqual(summary["worker_execution_counts"], {})
                self.assertEqual(summary["error_record_count"], 1)

    def test_failed_action_is_execution_but_not_successful_compile(self):
        response = message(1, action_result(exit_code=-1))
        wrapped = message(1, "type.googleapis.com/build.bazel.remote.execution.v2.ExecuteResponse") + message(2, response)
        op = message(1, "failed") + scalar(3, 1) + message(5, wrapped)
        summary = summarize_stream(io.BytesIO(log_entry([op])))
        self.assertEqual(summary["worker_execution_counts"], {"worker-a": 1})
        self.assertEqual(summary["worker_successful_cpp_compile_counts"], {})
        self.assertEqual(summary["records"][0]["exit_code"], -1)

    def test_unknown_fixed_and_length_fields_are_skipped(self):
        raw = message(3, "unrelated.Service/Read") + varint((50 << 3) | 1) + bytes(8)
        raw += varint((51 << 3) | 5) + bytes(4) + message(52, b"not a nested schema")
        summary = summarize_stream(io.BytesIO(frame(raw)))
        self.assertEqual(summary["log_entry_count"], 1)
        self.assertEqual(summary["records"], [])

    def test_empty_log_is_valid_but_has_no_evidence(self):
        summary = summarize_stream(io.BytesIO(b""))
        self.assertEqual(summary["log_entry_count"], 0)
        self.assertEqual(summary["executed_action_count"], 0)

    def test_truncated_or_oversized_frames_rejected(self):
        for raw in (b"\x80", b"\x05ab", b"\x80" * 11, b"\x80\x00", b"\xff" * 9 + b"\x02"):
            with self.subTest(raw=raw), self.assertRaises(MetadataDecodeError):
                summarize_stream(io.BytesIO(raw))
        with self.assertRaises(MetadataDecodeError):
            summarize_stream(io.BytesIO(varint(1025)), max_entry_bytes=1024)

    def test_invalid_wire_tag_length_utf8_and_singular_duplicate_rejected(self):
        for payload in (b"\x00", b"\x1b", b"\x1a\x02x", message(3, b"\xff"),
                        message(3, "one") + message(3, "two"), scalar(3, 1)):
            with self.subTest(payload=payload), self.assertRaises(MetadataDecodeError):
                summarize_stream(io.BytesIO(frame(payload)))

    def test_wrong_any_type_and_incomplete_operation_rejected(self):
        invalid = [
            message(1, "op") + scalar(3, 1),
            message(1, "op") + scalar(3, 2),
            operation(done=False),
            message(1, "op") + scalar(3, 1) + message(5, message(1, "wrong.Type") + message(2, b"")),
            message(1, "op") + scalar(3, 1) + message(4, scalar(1, 1)) + message(5, b""),
        ]
        for op in invalid:
            with self.subTest(op=op), self.assertRaises(MetadataDecodeError):
                summarize_stream(io.BytesIO(log_entry([op])))

    def test_invalid_timestamp_or_reversed_execution_rejected(self):
        invalid_metadata = [
            message(7, timestamp(1700000000, 1000000000)),
            message(7, timestamp(253402300800)),
            message(7, timestamp(100)) + message(8, timestamp(99)),
        ]
        for metadata in invalid_metadata:
            result = message(9, message(1, "worker-a") + metadata)
            response = message(1, result)
            wrapped = message(1, "type.googleapis.com/build.bazel.remote.execution.v2.ExecuteResponse") + message(2, response)
            op = scalar(3, 1) + message(5, wrapped)
            with self.subTest(metadata=metadata), self.assertRaises(MetadataDecodeError):
                summarize_stream(io.BytesIO(log_entry([op])))

    def test_short_read_stream_is_supported(self):
        class ShortReads(io.BytesIO):
            def read(self, size=-1):
                return super().read(min(size, 3))
        summary = summarize_stream(ShortReads(log_entry([operation()])))
        self.assertEqual(summary["worker_execution_counts"], {"worker-a": 1})


if __name__ == "__main__":
    unittest.main()
