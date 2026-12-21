import os
from pathlib import Path
import time

import pytest

from harness.accept_grpc import verify_gtest_xml
from harness.baseline import VerificationError


def document(path, *, count=10, child="", status="run", result="completed", declared=10):
    cases = ''.join(f'<testcase name="case{i}" status="{status}" result="{result}">{child}</testcase>' for i in range(count))
    path.write_text(f'<testsuites tests="{declared}" failures="0"><testsuite tests="{declared}" failures="0">{cases}</testsuite></testsuites>')
    return path


def test_original_testcases_are_counted_once_across_nested_suites(tmp_path):
    path = document(tmp_path / "test.xml")
    assert verify_gtest_xml(path, not_before_ns=time.time_ns())["testcases"] == 10


@pytest.mark.parametrize("child", ['<failure message="bad"/>', '<error/>', '<skipped/>'])
def test_failure_error_or_skipped_case_cannot_pass(tmp_path, child):
    with pytest.raises(VerificationError):
        verify_gtest_xml(document(tmp_path / "test.xml", child=child), not_before_ns=0)


def test_early_exit_fallback_missing_tests_and_stale_xml_are_rejected(tmp_path):
    path = tmp_path / "test.xml"
    for count in [0, 1, 9, 11]:
        with pytest.raises(VerificationError, match="original GoogleTest"):
            verify_gtest_xml(document(path, count=count), not_before_ns=0)
    document(path)
    os.utime(path, (1, 1))
    with pytest.raises(VerificationError, match="predates"):
        verify_gtest_xml(path, not_before_ns=time.time_ns())
    with pytest.raises(VerificationError, match="missing"):
        verify_gtest_xml(tmp_path / "missing.xml", not_before_ns=0)


@pytest.mark.parametrize("status,result", [("notrun", "suppressed"), ("run", "skipped")])
def test_suppressed_or_unexecuted_cases_are_rejected(tmp_path, status, result):
    with pytest.raises(VerificationError, match="not executed"):
        verify_gtest_xml(document(tmp_path / "test.xml", status=status, result=result), not_before_ns=0)


def test_root_totals_must_match_nodes_without_double_counting(tmp_path):
    with pytest.raises(VerificationError, match="count disagrees"):
        verify_gtest_xml(document(tmp_path / "test.xml", declared=11), not_before_ns=0)
