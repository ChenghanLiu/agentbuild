"""Publish measured pilot metrics only; never publish native agent rollouts."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--root',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
parser.add_argument('--raw-copy',type=Path,required=True)
args=parser.parse_args()
if args.output.exists() or args.raw_copy.exists(): raise SystemExit('Refusing to overwrite retained evidence')
shutil.copytree(args.root/'evidence',args.raw_copy)
cases=[]
for trial in ['compile-conventional','compile-enhanced','semantic-enhanced','semantic-conventional']:
    source=args.root/'evidence'/trial
    for p in source.rglob('*'):
        if p.is_file():
            assert hashlib.sha256(p.read_bytes()).digest()==hashlib.sha256((args.raw_copy/trial/p.relative_to(source)).read_bytes()).digest()
    d=json.loads((source/'summary.json').read_text())
    case=json.loads((args.root/'cases'/(trial+'.json')).read_text())
    assert d['status']=='VERIFIED_REPAIR'
    assert d['model']=='gpt-6.3-astra' and d['reasoning_effort']=='medium'
    assert d['max_attempts']==2 and d['agent_timeout_seconds']==120 and d['verification_timeout_seconds']==900
    assert all(a['verification']['passed'] for a in d['attempts'][-1:])
    for name,digest in case['protected_files'].items():
        assert hashlib.sha256((args.root/trial/name).read_bytes()).hexdigest()==digest
    usage=[u for a in d['attempts'] for u in a['events']['reported_usage']]
    tokens={key:sum(u.get(key,0) for u in usage) for key in ['input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens']}
    verification=source/f"attempt-{len(d['attempts'])}"/'verification'
    acceptance=json.loads((verification/'acceptance.json').read_text())
    assert acceptance['status']=='PASSED' and acceptance['gtest']['testcases']==10 and acceptance['gtest']['skipped']==0
    cases.append(dict(case=trial,fault=trial.split('-')[0],arm=d['arm'],status=d['status'],attempts=len(d['attempts']),
        synthetic_seed_sha256=case['seed']['mutated_sha256'],original_tests=10,protected_files_unchanged=True,
        feedback_seconds=d['time_to_actionable_feedback_seconds'],agent_seconds=d['agent_seconds'],
        post_repair_verification_seconds=d['verification_seconds'],total_seconds=d['total_seconds'],
        repair_and_verification_seconds=d['agent_seconds']+d['verification_seconds'],reported_cli_tokens=tokens,
        raw_summary_sha256=hashlib.sha256((source/'summary.json').read_bytes()).hexdigest()))
for fault in ['compile','semantic']:
    assert len({c['synthetic_seed_sha256'] for c in cases if c['fault']==fault})==1
report=dict(scope='Pilot: two deliberately seeded faults in real pinned gRPC, one trial per fault/arm. Not discovered upstream bugs, a production repair benchmark or statistically established gains.',
    model='gpt-6.3-astra',reasoning_effort='medium',native_cli_version='0.172.0',
    fixed_budget=dict(max_attempts=2,agent_timeout_seconds=120,verification_timeout_seconds=900),
    order=[c['case'] for c in cases],cases=cases,
    arm_results={arm:dict(verified=sum(c['status']=='VERIFIED_REPAIR' for c in cases if c['arm']==arm),attempted=2) for arm in ['conventional','enhanced']},
    diagnostic_context_scope='Enhanced feedback used a precomputed advisory three-root graph. Acceptance always ran all original time_test cases; the graph did not omit tests or determine success.',
    context_costs_excluded_from_trial_timings=dict(snapshot_capture_seconds=22.168671569990693,source_analysis_seconds=1.7266334690066287),
    interpretation='Report graph enrichment costs separately. Different startup/cache/model-tool trajectories and this small sample prevent an end-to-end efficiency claim. Tokens are cumulative per-exec CLI-reported usage, with cached input separately stated.')
args.output.write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(dict(arm_results=report['arm_results'],cases=[{k:c[k] for k in ['case','attempts','agent_seconds','post_repair_verification_seconds','total_seconds']} for c in cases])))
