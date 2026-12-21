"""Publish compact executed correctness evidence; retain raw artifacts locally."""
import hashlib
import json
from pathlib import Path

root=Path(__file__).resolve().parents[1]
raw=root/'results/raw'
read=lambda name:json.loads((raw/name).read_text(encoding='utf-8-sig'))
data=read('generated-002/summary.json')
assert data['status']=='VERIFIED' and data['original_sha256']==data['restored_sha256'] and not data['tracked_status_after']
bootstrap=read('generated-001/summary.json')
report=dict(status=data['status'],scope='Real pinned gRPC generated-message library plus the original time_test; two worker containers on one machine. Latencies are single observations, not a claimed speedup.',
    workload_revision=data['revision_after'],source=data['source_path'],original_sha256=data['original_sha256'],mutated_sha256=data['mutated_sha256'],restored_sha256=data['restored_sha256'],
    mutation='An experimental int32 field with unused tag 50000 in SimpleRequest; not a discovered upstream bug.',
    first_bootstrap=dict(build_status=bootstrap['runs'][0]['status'],wall_seconds=bootstrap['runs'][0]['wall_seconds'],
        executed_cpp_compiles=sum(bootstrap['runs'][0]['worker_successful_cpp_compile_counts'].values()),
        collector_status=bootstrap['status'],collector_error=bootstrap['error'],scope='Build/test passed; collector rejected an assumed flat generated-file layout. Failed evidence retained, selector corrected against actual GenProto outputs.'),
    runs=[dict(name=r['name'],wall_seconds=r['wall_seconds'],observed_spawn_mnemonics=r['execution']['mnemonics'],
        executed_cpp_compiles=sum(r['worker_successful_cpp_compile_counts'].values()),
        all_spawn_cache_hits=r['execution']['reported_cache_hits'],remote_accept_cached=r['remote_accept_cached'],
        original_google_test_cases=r['gtest']['testcases'],skipped=r['gtest']['skipped'],input_sha256=r['input_sha256']) for r in data['runs']],
    artifact_comparison={k:data['artifact_comparison'][k] for k in ['status','artifact_count','reference_manifest_sha256','candidate_manifest_sha256','paths','scope']},
    generated_changed_artifacts=data['generated_changed_artifacts'],
    compiler_flag='-DAGENTBUILD_FLAG_PROBE=1',flag_probe_cache_policy='Normal caching retained; actual remote compile commands contain the added flag. The independent reference alone disables remote result reuse.',
    independent_reference_scope='Fresh output base and real remote compilation with action-result reuse disabled; shared input CAS and OS page cache may remain warm.',
    raw_summary_sha256=hashlib.sha256((raw/'generated-002/summary.json').read_bytes()).hexdigest())
(root/'results/generated-002.json').write_text(json.dumps(report,indent=2)+'\n')
negative=read('negative-acceptance-001/summary.json')
assert negative['status']=='VERIFIED_NEGATIVE_CONTROLS' and not negative['tracked_status_after']
neg=dict(status=negative['status'],scope='Real upstream source/test mutations for rejection controls; all original bytes restored. Original acceptance criteria remain fixed.',revision=negative['revision'],
    cases=[{k:c.get(k) for k in ['case','status','returncode','wrapper_exit_code','error','wall_seconds','gtest','bep']} for c in negative['cases']],
    restored_sha256=negative['restored_sha256'],raw_summary_sha256=hashlib.sha256((raw/'negative-acceptance-001/summary.json').read_bytes()).hexdigest())
(root/'results/negative-acceptance-001.json').write_text(json.dumps(neg,indent=2)+'\n')
snapshot={label:read(f'impact-002-{label}.json') for label in ['capture','time','header']}
assert snapshot['capture']['status']=='CAPTURED'
impact=dict(scope='Refreshed under the strict RC/import/environment policy; conservative advisory results.',snapshot_capture_seconds=snapshot['capture']['capture_wall_seconds'],
    graph_sha256=hashlib.sha256((raw/'impact-002/graph.json').read_bytes()).hexdigest(),
    records={label:{k:d[k] for k in ['candidate_action_count','candidate_compile_count','validation_targets','analysis_wall_seconds','current_context_wall_seconds','impact_cli_wall_seconds']} for label,d in snapshot.items() if label!='capture'})
(root/'results/impact-002.json').write_text(json.dumps(impact,indent=2)+'\n')
print(json.dumps(dict(generated=[dict(name=r['name'],seconds=round(r['wall_seconds'],3),actual_compiles=r['executed_cpp_compiles']) for r in report['runs']],negative=neg['status'],snapshot=impact['records'])))
