import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from harness import baseline


TARGET = "//test/core/gprpp:time_test"


def events(status="PASSED", cached=False):
    return [
        {"id":{"testResult":{"label":TARGET}},"testResult":{"status":status,"cachedLocally":cached}},
        {"id":{"testSummary":{"label":TARGET}},"testSummary":{"overallStatus":status,"totalRunCount":1}},
        {"id":{"buildFinished":{}},"finished":{"overallSuccess":True,"exitCode":{"code":0}}},
    ]


def bep(tmp_path, entries):
    path=tmp_path/"events.jsonl"
    path.write_text("\n".join(json.dumps(e) for e in entries),encoding="utf-8")
    return path


def test_bep_requires_actual_uncached_passing_attempt(tmp_path):
    assert baseline.verify_bep(bep(tmp_path,events()),TARGET)["status"]=="PASSED"
    for status in ["FAILED","INCOMPLETE","NO_STATUS","FAILED_TO_BUILD","SKIPPED"]:
        with pytest.raises(baseline.VerificationError):
            baseline.verify_bep(bep(tmp_path,events(status)),TARGET)
    with pytest.raises(baseline.VerificationError,match="cached"):
        baseline.verify_bep(bep(tmp_path,events(cached=True)),TARGET)


def test_exit_success_cannot_hide_missing_or_wrong_tests(tmp_path):
    for entries in [events()[1:],events()[:-1],events()+[events()[-1]]]:
        with pytest.raises(baseline.VerificationError):
            baseline.verify_bep(bep(tmp_path,entries),TARGET)
    with pytest.raises(baseline.VerificationError):
        baseline.verify_bep(bep(tmp_path,events()),"//another:test")
    failed_build=events()
    failed_build[-1]["finished"]["overallSuccess"]=False
    with pytest.raises(baseline.VerificationError):
        baseline.verify_bep(bep(tmp_path,failed_build),TARGET)
    missing_attempt=events()
    missing_attempt[1]["testSummary"]["totalRunCount"]=2
    with pytest.raises(baseline.VerificationError,match="count"):
        baseline.verify_bep(bep(tmp_path,missing_attempt),TARGET)


def test_mutation_restores_bytes_after_failure(tmp_path):
    path=tmp_path/"input.cc"
    original=b"// Windows line endings\r\nint example;\r\n"
    path.write_bytes(original)
    with pytest.raises(RuntimeError,match="compile failed"):
        with baseline.comment_mutation(path,"source") as metadata:
            assert path.read_bytes().startswith(original)
            assert metadata["mutated_sha256"]!=metadata["before_sha256"]
            raise RuntimeError("compile failed")
    assert path.read_bytes()==original


def test_spawn_stream_and_metrics(tmp_path):
    path=tmp_path/"execution.json"
    path.write_text(json.dumps({"mnemonic":"CppCompile","runner":"linux-sandbox"},indent=2)+"\n"+
        json.dumps({"mnemonic":"TestRunner","runner":"linux-sandbox","exitCode":1}),encoding="utf-8")
    assert len(baseline.read_json_stream(path))==2
    metrics=baseline.execution_metrics(path)
    assert metrics["mnemonics"]=={"CppCompile":1,"TestRunner":1}
    assert metrics["failed_spawn_entries"]==1


def graph():
    return dict(pathFragments=[dict(id=1,label="src"),dict(id=2,label="test.cc",parentId=1),dict(id=3,label="test.h",parentId=1)],
        artifacts=[dict(id=1,pathFragmentId=2),dict(id=2,pathFragmentId=3)],
        depSetOfFiles=[dict(id=1,directArtifactIds=[1]),dict(id=2,directArtifactIds=[2],transitiveDepSetIds=[1])],
        actions=[dict(mnemonic="CppCompile",inputDepSetIds=[2],arguments=["clang","-c","src/test.cc"]),dict(mnemonic="CppLink",arguments=["clang","-o","test"])])


def test_graph_requires_real_mutation_inputs_and_compile_link_actions(tmp_path):
    path=tmp_path/"graph.json"
    path.write_text(json.dumps(graph()),encoding="utf-8")
    assert baseline.summarize_aquery(path,["src/test.cc","src/test.h"])["cpp_compile_count"]==1
    with pytest.raises(baseline.VerificationError,match="not in"):
        baseline.summarize_aquery(path,["other.h"])
    data=graph()
    data["actions"]=data["actions"][:1]
    path.write_text(json.dumps(data),encoding="utf-8")
    with pytest.raises(baseline.VerificationError,match="CppLink"):
        baseline.summarize_aquery(path,["src/test.cc"])
    data=graph()
    data["actions"][0]["inputDepSetIds"]=[1]
    path.write_text(json.dumps(data),encoding="utf-8")
    with pytest.raises(baseline.VerificationError,match="transitive CppCompile"):
        baseline.summarize_aquery(path,["src/test.h"])


def test_middleman_producer_edges_preserve_header_consumers(tmp_path):
    data=graph()
    data["artifacts"].append(dict(id=3,execPath="middleman"))
    data["depSetOfFiles"].append(dict(id=3,directArtifactIds=[3]))
    data["actions"].append(dict(mnemonic="Middleman",inputDepSetIds=[2],outputIds=[3]))
    data["actions"][0]["inputDepSetIds"]=[3]
    path=tmp_path/"graph.json"
    path.write_text(json.dumps(data),encoding="utf-8")
    assert baseline.summarize_aquery(path,["src/test.h"])["mutation_input_compile_consumers"]=={"src/test.h":1}


@pytest.fixture
def checkout(tmp_path):
    path=tmp_path/"grpc"
    path.mkdir()
    (path/"src").mkdir()
    (path/".bazelversion").write_text("6.4.0\n")
    (path/"src/test.cc").write_text("int unused;\n")
    (path/"src/test.h").write_text("#pragma once\n")
    def git(*args):
        return subprocess.check_output(["git","-C",str(path),*args],text=True).strip()
    git("init","-q")
    git("config","user.name","Test")
    git("config","user.email","test@example.invalid")
    git("add",".")
    git("commit","-qm","fixture")
    return path,git("rev-parse","HEAD")


def fake_bazel(monkeypatch, *, failing_step=None, no_compile_step=None):
    def run(argv,**kwargs):
        assert argv[0]=="fake-bazel"
        if "version" in argv:
            kwargs["stdout"].write(b"bazel 6.4.0\n")
        elif "aquery" in argv:
            kwargs["stdout"].write(json.dumps(graph()).encode())
        elif "test" in argv:
            options={arg.split("=",1)[0]:arg.split("=",1)[1] for arg in argv if "=" in arg}
            step=Path(options["--build_event_json_file"]).parent.name
            Path(options["--build_event_json_file"]).write_text("\n".join(json.dumps(e) for e in events()))
            spawns=[dict(mnemonic="TestRunner")]
            if step!=no_compile_step:
                spawns.append(dict(mnemonic="CppCompile"))
            Path(options["--execution_log_json_file"]).write_text("\n".join(map(json.dumps,spawns))+"\n")
            if failing_step==step:
                return 1
        return 0
    monkeypatch.setattr(baseline,"execute_logged",run)


def arguments(checkout,tmp_path):
    path,revision=checkout
    return ["--workload",str(path),"--results",str(tmp_path/"results"),"--target",TARGET,
        "--source","src/test.cc","--header","src/test.h","--expected-revision",revision,"--bazel","fake-bazel"]


def test_end_to_end_failures_restore_external_checkout(monkeypatch,checkout,tmp_path):
    fake_bazel(monkeypatch,failing_step="header_change")
    assert baseline.main(arguments(checkout,tmp_path))==1
    summary=json.loads((tmp_path/"results/summary.json").read_text())
    assert summary["status"]=="FAILED"
    assert summary["tracked_status_after"]==""
    assert (checkout[0]/"src/test.h").read_text()=="#pragma once\n"
    assert [r["name"] for r in summary["runs"]]==["cold","no_change","source_change","source_restored"]


def test_new_output_base_and_successful_measurement(monkeypatch,checkout,tmp_path):
    fake_bazel(monkeypatch)
    assert baseline.main(arguments(checkout,tmp_path))==0
    summary=json.loads((tmp_path/"results/summary.json").read_text())
    assert summary["status"]=="VERIFIED"
    assert len(summary["runs"])==6
    assert summary["revision"]==summary["revision_after"]


def test_dirty_workload_is_rejected_before_any_bazel(monkeypatch,checkout,tmp_path):
    fake_bazel(monkeypatch)
    (checkout[0]/"src/test.cc").write_text("changed\n")
    assert baseline.main(arguments(checkout,tmp_path))==1
    assert not (tmp_path/"results/version").exists()
    summary=json.loads((tmp_path/"results/summary.json").read_text())
    assert "modified tracked files" in summary["error"]


def test_bazel6_remote_cache_hit_field_is_counted(tmp_path):
    path=tmp_path/'execution.json'
    # Field name observed in the real Bazel 6.4 warm-cache log.
    path.write_text(json.dumps(dict(mnemonic='CppCompile',runner='remote',remoteCacheHit=True)))
    metrics=baseline.execution_metrics(path,remote_only=True)
    assert metrics['reported_cache_hits']==1
    assert metrics['remote_cpp_uncached_entries']==0


def test_mutation_requires_observed_compilation_and_restores_on_rejection(monkeypatch,checkout,tmp_path):
    fake_bazel(monkeypatch,no_compile_step="source_change")
    assert baseline.main(arguments(checkout,tmp_path))==1
    summary=json.loads((tmp_path/"results/summary.json").read_text())
    assert "no observed CppCompile" in summary["error"]
    assert summary["tracked_status_after"]==""


def test_remote_only_rejects_local_fallback_even_when_cache_hit(tmp_path):
    path=tmp_path/"execution.json"
    path.write_text(json.dumps(dict(mnemonic="CppCompile",runner="linux-sandbox",cacheHit=True)))
    with pytest.raises(baseline.VerificationError,match="local runner"):
        baseline.execution_metrics(path,remote_only=True)
    path.write_text(json.dumps(dict(mnemonic="CppCompile",runner="remote"))+"\n"+json.dumps(dict(mnemonic="CppLink",runner="remote cache hit",cacheHit=True)))
    metrics=baseline.execution_metrics(path,remote_only=True)
    assert metrics["remote_cpp_spawn_entries"]==2
    assert metrics["remote_cpp_uncached_entries"]==1


def test_implementation_evidence_keeps_source_digest_when_git_unavailable(monkeypatch):
    def fail(*args,**kwargs):
        raise OSError("git unavailable")
    monkeypatch.setattr(baseline.subprocess,"check_output",fail)
    evidence=baseline.implementation_evidence()
    assert len(evidence["source_sha256"])==64
    assert evidence["git_error"]=="git unavailable"


def test_command_timeout_is_retained_and_bounded(checkout,tmp_path):
    args=baseline.parser().parse_args(arguments(checkout,tmp_path)+["--command-timeout-seconds","0.15"])
    runner=baseline.Runner(args)
    runner.results.mkdir()
    with pytest.raises(baseline.VerificationError,match="process tree terminated"):
        runner.command("hang",[sys.executable,"-c","import time; time.sleep(30)"])
    retained=json.loads((runner.results/"hang/command.json").read_text())
    assert retained["status"]=="TIMEOUT"
    assert retained["wall_seconds"]<10


def test_fetch_never_receives_execution_only_flags_and_graph_retains_configuration():
    options=["--repository_cache=/cache/repos","--repo_env=CC=clang",
        "--remote_executor=grpc://storage:8980","--spawn_strategy=remote","--noremote_local_fallback",
        "--remote_default_exec_properties=OSFamily=linux","--copt=-O2"]
    assert baseline.fetch_options(options)==options[:2]
    filtered=baseline.graph_options(options)
    assert "--remote_executor=grpc://storage:8980" not in filtered
    assert "--spawn_strategy=remote" not in filtered
    assert "--remote_default_exec_properties=OSFamily=linux" in filtered
    assert "--copt=-O2" in filtered
