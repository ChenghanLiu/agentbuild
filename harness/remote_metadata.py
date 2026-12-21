"""Read worker execution evidence from Bazel 6.4.0 --remote_grpc_log.

This is a deliberately small, strict protobuf reader, not a general protobuf
implementation. No generated schemas or third-party Python packages are needed.
The supported messages/field numbers come from Bazel revision
50b61e38fb6eaa08a6c811a313824a59f1c2abbf (the 6.4.0 release):

* src/main/protobuf/remote_execution_log.proto
* third_party/remoteapis/build/bazel/remote/execution/v2/remote_execution.proto
* third_party/googleapis/google/longrunning/operations.proto

https://github.com/bazelbuild/bazel/tree/50b61e38fb6eaa08a6c811a313824a59f1c2abbf
Any uses type_url=1/value=2; Timestamp uses seconds=1/nanos=2, as specified in
https://github.com/protocolbuffers/protobuf/tree/v21.12/src/google/protobuf

Frames are varint-length-prefixed LogEntry messages, not a gRPC transport dump.
Unknown non-group fields are skipped. Truncation, invalid wire types, invalid
UTF-8, oversized frames, and ambiguous duplicate singular fields fail closed.
Cached ActionResults carry historical worker metadata and NEVER establish a
current worker execution. Only non-cached, completed Execute/WaitExecution
responses with RPC/REAPI OK status establish current execution here.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import BinaryIO, Iterator


BAZEL_REVISION = "50b61e38fb6eaa08a6c811a313824a59f1c2abbf"
EXECUTE_TYPE = "build.bazel.remote.execution.v2.ExecuteResponse"
EXECUTE_METHOD = "build.bazel.remote.execution.v2.Execution/Execute"
WAIT_METHOD = "build.bazel.remote.execution.v2.Execution/WaitExecution"
CACHE_METHOD = "build.bazel.remote.execution.v2.ActionCache/GetActionResult"
DEFAULT_MAX_ENTRY_BYTES = 16 * 1024 * 1024
FieldMap = dict[int, list[tuple[int, int | bytes]]]


class MetadataDecodeError(ValueError):
    """The retained log cannot safely establish the requested evidence."""


def _varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for index in range(10):
        if offset >= len(data):
            raise MetadataDecodeError("Truncated protobuf varint")
        byte = data[offset]
        offset += 1
        if index == 9 and byte > 1:
            raise MetadataDecodeError("Protobuf varint exceeds 64 bits")
        value |= (byte & 0x7f) << (index * 7)
        if byte < 0x80:
            if index and byte == 0:
                raise MetadataDecodeError("Non-canonical protobuf varint")
            return value, offset
    raise MetadataDecodeError("Protobuf varint exceeds 10 bytes")


def _fields(data: bytes) -> FieldMap:
    fields: FieldMap = {}
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        number, wire = tag >> 3, tag & 7
        if not 1 <= number <= 0x1fffffff:
            raise MetadataDecodeError("Invalid protobuf field number")
        if wire == 0:
            value, offset = _varint(data, offset)
        elif wire in (1, 2, 5):
            if wire == 2:
                length, offset = _varint(data, offset)
            else:
                length = 8 if wire == 1 else 4
            end = offset + length
            if end > len(data):
                raise MetadataDecodeError("Truncated protobuf field")
            value, offset = data[offset:end], end
        else:
            raise MetadataDecodeError(f"Unsupported protobuf wire type {wire}")
        fields.setdefault(number, []).append((wire, value))
    return fields


def _one(fields: FieldMap, number: int, wire: int, default=None):
    values = fields.get(number, [])
    if not values:
        return default
    if len(values) != 1:
        raise MetadataDecodeError(f"Ambiguous duplicate singular field {number}")
    actual_wire, value = values[0]
    if actual_wire != wire:
        raise MetadataDecodeError(f"Wrong wire type for field {number}")
    return value


def _many_messages(fields: FieldMap, number: int) -> list[bytes]:
    values = fields.get(number, [])
    if any(wire != 2 for wire, _ in values):
        raise MetadataDecodeError(f"Wrong wire type for repeated message {number}")
    return [value for _, value in values]


def _text(fields: FieldMap, number: int, default: str = "") -> str:
    raw = _one(fields, number, 2)
    if raw is None:
        return default
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MetadataDecodeError(f"Invalid UTF-8 in field {number}") from exc


def _signed(value: int, bits: int = 64) -> int:
    if value >= 1 << 63:
        value -= 1 << 64
    if not -(1 << (bits - 1)) <= value < (1 << (bits - 1)):
        raise MetadataDecodeError(f"Integer outside signed {bits}-bit range")
    return value


def _boolean(fields: FieldMap, number: int) -> bool:
    value = _one(fields, number, 0, 0)
    if value not in (0, 1):
        raise MetadataDecodeError(f"Invalid boolean in field {number}")
    return bool(value)


def _status(data: bytes | None) -> int:
    code = _signed(_one(_fields(data or b""), 1, 0, 0), 32)
    if not 0 <= code <= 16:
        raise MetadataDecodeError("Invalid google.rpc.Status code")
    return code


def _timestamp(data: bytes | None) -> dict[str, int | str] | None:
    if data is None:
        return None
    fields = _fields(data)
    seconds = _signed(_one(fields, 1, 0, 0))
    nanos = _signed(_one(fields, 2, 0, 0), 32)
    if not -62135596800 <= seconds <= 253402300799 or not 0 <= nanos < 1000000000:
        raise MetadataDecodeError("Invalid google.protobuf.Timestamp")
    instant = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=seconds)
    return {"seconds": seconds, "nanos": nanos, "unix_ns": seconds * 1000000000 + nanos,
            "rfc3339": f"{instant.year:04d}-{instant.month:02d}-{instant.day:02d}T"
                       f"{instant.hour:02d}:{instant.minute:02d}:{instant.second:02d}.{nanos:09d}Z"}


def _request_metadata(data: bytes | None) -> dict[str, str]:
    fields = _fields(data or b"")
    return {name: _text(fields, number) for number, name in (
        (2, "action_id"), (3, "tool_invocation_id"), (4, "correlated_invocations_id"),
        (5, "action_mnemonic"), (6, "target_id"), (7, "configuration_id"))}


def _digest(data: bytes | None) -> dict[str, str | int] | None:
    if data is None:
        return None
    fields = _fields(data)
    size = _signed(_one(fields, 2, 0, 0))
    if size < 0:
        raise MetadataDecodeError("Negative digest size")
    return {"hash": _text(fields, 1), "size_bytes": size}


def _action_result(data: bytes) -> dict[str, object]:
    fields = _fields(data)
    metadata = _fields(_one(fields, 9, 2, b""))
    result: dict[str, object] = {"exit_code": _signed(_one(fields, 4, 0, 0), 32),
                                "worker": _text(metadata, 1)}
    timestamps = {name: _timestamp(_one(metadata, number, 2)) for number, name in (
        (2, "queued"), (3, "worker_start"), (4, "worker_completed"),
        (5, "input_fetch_start"), (6, "input_fetch_completed"),
        (7, "execution_start"), (8, "execution_completed"),
        (9, "output_upload_start"), (10, "output_upload_completed"))}
    result["timestamps"] = {key: value for key, value in timestamps.items() if value is not None}
    start, end = timestamps["execution_start"], timestamps["execution_completed"]
    if start is not None and end is not None:
        duration = end["unix_ns"] - start["unix_ns"]
        if duration < 0:
            raise MetadataDecodeError("Execution completion precedes start")
        result["execution_duration_ns"] = duration
    return result


def _operation(data: bytes, base: dict[str, object]) -> dict[str, object] | None:
    fields = _fields(data)
    done = _boolean(fields, 3)
    error, response = _one(fields, 4, 2), _one(fields, 5, 2)
    if error is not None and response is not None:
        raise MetadataDecodeError("Operation has both error and response")
    if not done:
        if error is not None or response is not None:
            raise MetadataDecodeError("Unfinished operation carries a result")
        return None
    record = dict(base, operation_name=_text(fields, 1))
    if error is not None:
        return dict(record, kind="operation_error", operation_status=_status(error))
    if response is None:
        raise MetadataDecodeError("Completed operation has no result")
    wrapped = _fields(response)
    type_url = _text(wrapped, 1)
    if "/" not in type_url or type_url.rsplit("/", 1)[1] != EXECUTE_TYPE:
        raise MetadataDecodeError("Operation response is not an ExecuteResponse Any")
    payload = _one(wrapped, 2, 2)
    if payload is None:
        raise MetadataDecodeError("ExecuteResponse Any is missing its value")
    executed = _fields(payload)
    code = _status(_one(executed, 3, 2))
    cached = _boolean(executed, 2)
    result_bytes = _one(executed, 1, 2)
    if code != 0:
        record.update(kind="execution_error", execution_status=code)
        if result_bytes is not None:
            record.update(_action_result(result_bytes))
        return record
    if result_bytes is None:
        raise MetadataDecodeError("Successful ExecuteResponse has no ActionResult")
    record.update(_action_result(result_bytes))
    record.update(kind="cache_hit" if cached else "executed", execution_status=code)
    if record["rpc_status"] != 0:
        record["kind"] = "rpc_error"
    return record


def _entry(data: bytes, index: int) -> tuple[dict[str, object], list[dict[str, object]]]:
    fields = _fields(data)
    method = _text(fields, 3)
    if not method:
        raise MetadataDecodeError("LogEntry is missing method_name")
    base: dict[str, object] = dict(_request_metadata(_one(fields, 1, 2)))
    base.update(entry_index=index, method=method, rpc_status=_status(_one(fields, 2, 2)),
                rpc_start=_timestamp(_one(fields, 5, 2)), rpc_end=_timestamp(_one(fields, 6, 2)))
    records: list[dict[str, object]] = []
    details = _fields(_one(fields, 4, 2, b""))
    if method in (EXECUTE_METHOD, WAIT_METHOD):
        branch = 7 if method == EXECUTE_METHOD else 9
        call = _fields(_one(details, branch, 2, b""))
        request = _fields(_one(call, 1, 2, b""))
        if method == EXECUTE_METHOD:
            base["action_digest"] = _digest(_one(request, 6, 2))
        else:
            base["requested_operation_name"] = _text(request, 1)
        for operation in _many_messages(call, 2):
            record = _operation(operation, base)
            if record is not None:
                records.append(record)
        if base["rpc_status"] != 0 and not records:
            records.append(dict(base, kind="rpc_error"))
    elif method == CACHE_METHOD:
        call = _fields(_one(details, 8, 2, b""))
        request = _fields(_one(call, 1, 2, b""))
        base["action_digest"] = _digest(_one(request, 2, 2))
        response = _one(call, 2, 2)
        if base["rpc_status"] == 0 and response is not None:
            records.append(dict(base, **_action_result(response), kind="cache_hit"))
        elif base["rpc_status"] == 5:
            records.append(dict(base, kind="cache_miss"))
        elif base["rpc_status"] != 0:
            records.append(dict(base, kind="rpc_error"))
    return base, records


def _frames(stream: BinaryIO, max_entry_bytes: int) -> Iterator[bytes]:
    if max_entry_bytes < 1:
        raise ValueError("max_entry_bytes must be positive")
    while True:
        prefix = bytearray(stream.read(1))
        if not prefix:
            return
        while prefix[-1] >= 0x80:
            if len(prefix) >= 10:
                raise MetadataDecodeError("Frame length varint exceeds 10 bytes")
            byte = stream.read(1)
            if not byte:
                raise MetadataDecodeError("Truncated frame length")
            prefix.extend(byte)
        size, _ = _varint(bytes(prefix), 0)
        if size > max_entry_bytes:
            raise MetadataDecodeError(f"Log frame exceeds {max_entry_bytes} bytes")
        payload = bytearray()
        while len(payload) < size:
            chunk = stream.read(size - len(payload))
            if not chunk:
                raise MetadataDecodeError("Truncated LogEntry frame")
            payload.extend(chunk)
        yield bytes(payload)


def summarize_stream(stream: BinaryIO, *, max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES) -> dict[str, object]:
    """Return records and current-execution counts; malformed input raises."""
    methods: Counter[str] = Counter()
    records: list[dict[str, object]] = []
    entries = 0
    for entries, payload in enumerate(_frames(stream, max_entry_bytes), 1):
        try:
            base, observed = _entry(payload, entries)
        except MetadataDecodeError as exc:
            raise MetadataDecodeError(f"LogEntry {entries}: {exc}") from exc
        methods[str(base["method"])] += 1
        records.extend(observed)
    # Execute/Wait retries can repeat a completed Operation. Preserve raw records
    # but credit a named completed operation only once. Different worker/time
    # metadata is not collapsed; that may represent an actual retry execution.
    executions = []
    seen = set()
    for record in records:
        if record["kind"] != "executed":
            continue
        identity = record.get("operation_name") or {
            "action_id": record.get("action_id"), "action_digest": record.get("action_digest")}
        key = json.dumps({"operation": identity, **{key: record.get(key) for key in (
            "worker", "timestamps", "exit_code")}}, sort_keys=True)
        if key not in seen:
            seen.add(key)
            executions.append(record)
    workers = Counter(str(record["worker"]) for record in executions if record.get("worker"))
    compiles = Counter(str(record["worker"]) for record in executions
                       if record.get("worker") and record.get("action_mnemonic") == "CppCompile"
                       and record.get("exit_code") == 0)
    return {
        "schema_bazel_revision": BAZEL_REVISION,
        "log_entry_count": entries,
        "rpc_method_counts": dict(sorted(methods.items())),
        "executed_action_count": len(executions),
        "worker_execution_counts": dict(sorted(workers.items())),
        "worker_successful_cpp_compile_counts": dict(sorted(compiles.items())),
        "executions_without_worker": sum(not record.get("worker") for record in executions),
        "cache_result_record_count": sum(record["kind"] == "cache_hit" for record in records),
        "cache_miss_record_count": sum(record["kind"] == "cache_miss" for record in records),
        "error_record_count": sum(str(record["kind"]).endswith("error") for record in records),
        "records": records,
    }


def summarize_remote_log(path: str | Path, *, max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES) -> dict[str, object]:
    with Path(path).open("rb") as stream:
        return summarize_stream(stream, max_entry_bytes=max_entry_bytes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        summary = summarize_remote_log(args.log)
    except (OSError, MetadataDecodeError) as exc:
        parser.exit(2, f"Cannot verify remote metadata: {exc}\n")
    rendered = json.dumps(summary, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")


if __name__ == "__main__":
    main()
