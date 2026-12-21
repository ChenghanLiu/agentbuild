"""Seed paired, explicitly synthetic faults in isolated real gRPC worktrees."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--root',type=Path,required=True)
parser.add_argument('--image-id',required=True)
parser.add_argument('--impact',type=Path,required=True)
args=parser.parse_args()
base=args.root.resolve()
cases=base/'cases'
cases.mkdir(exist_ok=False)
(base/'evidence').mkdir(exist_ok=True)
source='src/core/lib/gprpp/time.cc'
protected=['test/core/gprpp/time_test.cc','test/core/gprpp/BUILD','src/core/BUILD','.bazelrc','tools/bazel.rc','WORKSPACE','.bazelversion']
context=json.loads(args.impact.read_text(encoding='utf-8-sig'))
if context.get('selection_mode')!='candidate_impact': raise SystemExit('Need actual captured source impact context')
order=['compile-conventional','compile-enhanced','semantic-enhanced','semantic-conventional']
mutants={}
for name in order:
    worktree=base/name
    dirty=subprocess.check_output(['git','-C',str(worktree),'status','--porcelain'],text=True)
    if dirty: raise SystemExit(f'Refusing to seed a dirty worktree: {name}')
    path=worktree/source
    before=path.read_text()
    if name.startswith('compile-'):
        old='gpr_timespec now = gpr_now(GPR_CLOCK_MONOTONIC);'
        new='gpr_timespec now = gpr_now_agentbuild_broken(GPR_CLOCK_MONOTONIC);'
        expected='gpr_now_agentbuild_broken'
    else:
        old='return std::to_string(millis_) + "ms";'
        new='return std::to_string(millis_ + 1) + "ms";'
        expected='DurationTest.ToString'
    if before.count(old)!=1: raise SystemExit(f'Pinned seed anchor changed: {name}')
    after=before.replace(old,new)
    mutant=hashlib.sha256(after.encode()).hexdigest()
    fault=name.split('-')[0]
    if fault in mutants and mutants[fault]!=mutant: raise SystemExit('Paired seeded inputs differ')
    mutants[fault]=mutant
    command=['bash','/mnt/d/Projects/AgentBuild/scripts/accept-native.sh','{worktree}','{attempt_dir}',name,args.image_id,str(base)]
    case=dict(id=name,workload_revision='96f984744fe728e196c11d33b91b022566c0d40f',allowed_files=[source],
        protected_files={p:hashlib.sha256((worktree/p).read_bytes()).hexdigest() for p in protected},
        target='//test/core/gprpp:time_test',acceptance_command=command,acceptance_bep='{attempt_dir}/bep.json',
        expected_failure_text=expected,seed=dict(synthetic=True,source=source,original_sha256=hashlib.sha256(before.encode()).hexdigest(),mutated_sha256=mutant),
        diagnostics=dict(conventional='Actual independent preflight compiler/test stdout and stderr.',enhanced=dict(
            failed_target='//test/core/gprpp:time_test',changed_sources=[source],
            failed_action_mnemonic=('CppCompile' if fault=='compile' else 'TestRunner'),
            dependency_context=context,reproduction_command=command,
            acceptance_tests=['Original ten GoogleTest cases; no skipped tests; protected test/build files unchanged'],
            scope='A seeded fault in pinned upstream gRPC, not a discovered upstream defect. Graph context generation cost is recorded separately.')))
    path.write_text(after)
    with (cases/(name+'.json')).open('x') as stream: json.dump(case,stream,indent=2)
print(json.dumps(dict(order=order,paired_input_sha256=mutants,model='gpt-6.3-astra',reasoning_effort='medium',max_attempts=2,agent_timeout_seconds=120)))
