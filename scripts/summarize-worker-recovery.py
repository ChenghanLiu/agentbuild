import json
from pathlib import Path

root=Path(__file__).resolve().parents[1]
raw=root/'results/raw/worker-failure-001'
summary=json.loads((raw/'summary.json').read_text())
assert summary['status']=='VERIFIED'
metadata=summary['evidence']['metadata']
recovered=[]
for error in metadata['records']:
    if error.get('kind')!='execution_error': continue
    successes=[r for r in metadata['records'] if r.get('kind')=='executed' and r['action_id']==error['action_id']]
    for success in successes:
        if success['rpc_end']['unix_ns']<=error['rpc_end']['unix_ns']: continue
        recovered.append(dict(action_id=error['action_id'],target=error.get('target_id'),failed_worker=error['worker'],successful_worker=success['worker'],execution_status=error['execution_status'],
            failure_to_success_seconds=(success['rpc_end']['unix_ns']-error['rpc_end']['unix_ns'])/1e9))
assert recovered,'No actual failed-action retry correlation'
report=dict(status='VERIFIED_UPSTREAM_RECOVERY',scope='Bazel/Buildbarn recovery on one physical machine; AgentBuild injects/records/verifies, not a custom distributed scheduler.',
    injection=json.loads((raw/'injection.json').read_text(encoding='utf-8-sig')),
    recovery=json.loads((raw/'recovery.json').read_text(encoding='utf-8-sig')),
    wall_seconds=summary['measured_command']['wall_seconds'],tests=summary['evidence']['tests'],
    worker_successful_cpp_compile_counts=metadata['worker_successful_cpp_compile_counts'],recovered_actions=recovered)
(root/'results/worker-recovery-001.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report))
