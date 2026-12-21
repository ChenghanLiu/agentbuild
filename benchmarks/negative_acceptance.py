"""Execute missing-input and skipped-test rejection against real gRPC."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

from harness import baseline
from harness.remote_case import REVISION

parser=argparse.ArgumentParser(description=__doc__)
for name in ['workload','results','output-base']: parser.add_argument('--'+name,type=Path,required=True)
parser.add_argument('--image-id',required=True)
args=parser.parse_args()
args.results.mkdir(parents=True,exist_ok=False)
source=args.workload/'src/core/lib/gprpp/time.cc'
test=args.workload/'test/core/gprpp/time_test.cc'
original={source:source.read_bytes(),test:test.read_bytes()}
report=dict(status='RUNNING',revision=baseline.git(args.workload,'rev-parse','HEAD'),cases=[])
def run(name):
    directory=args.results/name
    directory.mkdir()
    argv=[sys.executable,'-m','harness.accept_grpc','--workload',str(args.workload),'--evidence',str(directory),
          '--output-base',str(args.output_base),'--image-id',args.image_id]
    baseline.write_json(directory/'command.json',dict(argv=argv,cwd=str(args.workload)))
    started=time.perf_counter()
    with (directory/'stdout.log').open('wb') as out,(directory/'stderr.log').open('wb') as err:
        code=baseline.execute_logged(argv,cwd=Path('/agentbuild'),stdout=out,stderr=err,timeout=300)
    result=json.loads((directory/'acceptance.json').read_text())
    result.update(case=name,wrapper_exit_code=code,wall_seconds=time.perf_counter()-started)
    report['cases'].append(result)
    return result,directory

def interrupted(signum,frame): raise KeyboardInterrupt('Interrupted negative-control experiment')
signal.signal(signal.SIGTERM,interrupted)
try:
    if report['revision']!=REVISION or baseline.git(args.workload,'status','--porcelain','--untracked-files=no'):
        raise RuntimeError('Require a clean pinned upstream checkout')
    for path,data in original.items():
        (args.results/(path.name+'.original')).write_bytes(data)
    primed,where=run('priming_control')
    if primed['status']!='PASSED' or primed['gtest']['testcases']!=10:
        raise RuntimeError('Could not prime verified original outputs before the missing-input control')
    source.unlink()
    missing,where=run('missing_input')
    diagnostics=(where/'stderr.log').read_text(errors='replace')
    if missing['wrapper_exit_code']!=1 or missing.get('returncode',0)==0 or 'time.cc' not in diagnostics or not re.search('missing input|does not exist|not found',diagnostics,re.I):
        raise RuntimeError('Missing-source control did not establish an expected failed build')
    source.write_bytes(original[source])
    pattern=rb'(TEST\([A-Za-z0-9_]+,\s*[A-Za-z0-9_]+\)\s*\{)'
    seeded,count=re.subn(pattern,rb'\1\n  GTEST_SKIP() << "AgentBuild negative acceptance probe";',original[test],count=1)
    if count!=1: raise RuntimeError('Pinned original test anchor changed')
    test.write_bytes(seeded)
    skipped,where=run('skipped_test')
    if skipped['wrapper_exit_code']!=1 or skipped.get('returncode')!=0 or 'skip' not in skipped.get('error','').lower():
        raise RuntimeError('Skipped-test control was not independently rejected')
    # A successful Bazel test process alone must not hide the skipped test.
    baseline.verify_bep(where/'bep.json','//test/core/gprpp:time_test')
    test.write_bytes(original[test])
    restored,where=run('restored_control')
    if restored['status']!='PASSED' or restored['gtest']['testcases']!=10:
        raise RuntimeError('Restored original test suite failed')
    report['status']='VERIFIED_NEGATIVE_CONTROLS'
except BaseException as exc:
    report.update(status='FAILED',error=str(exc) or type(exc).__name__)
finally:
    for path,data in original.items(): path.write_bytes(data)
    report['restored_sha256']={p.relative_to(args.workload).as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in original}
    report['tracked_status_after']=baseline.git(args.workload,'status','--porcelain','--untracked-files=no')
    if report['tracked_status_after'] or any(p.read_bytes()!=data for p,data in original.items()):
        report.update(status='FAILED',restoration_error='Original upstream inputs not restored')
    baseline.write_json(args.results/'summary.json',report)
print(json.dumps(dict(status=report['status'],error=report.get('error'),cases=[dict(case=c['case'],status=c['status']) for c in report['cases']])))
raise SystemExit(0 if report['status']=='VERIFIED_NEGATIVE_CONTROLS' else 1)
