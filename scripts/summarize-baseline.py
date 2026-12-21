"""Publish small measured summaries without committing raw build artifacts."""
import argparse
import hashlib
import json
from pathlib import Path

parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('run',type=Path)
parser.add_argument('output',type=Path)
args=parser.parse_args()
raw=json.loads((args.run/'summary.json').read_text())
if raw['status']!='VERIFIED' or raw.get('tracked_status_after'):
    raise SystemExit('Refusing to summarize an unsuccessful or unrestored experiment')
summary={k:raw[k] for k in ['status','revision','target','jobs','local_ram_mb','measurement_scope']}
summary['scope']=('Two Buildbarn workers on one Docker Desktop physical machine; distributed execution mechanisms, not multi-machine scalability.' if raw.get('remote_only') else 'Single Docker Desktop machine, local execution only.')+' Single observation per condition, no performance improvement claim.'
summary['implementation']={k:raw.get('environment',{}).get('implementation',{}).get(k) for k in ['git_head','git_dirty','source_sha256']}
metadata_file=args.run/'cold'/'remote-metadata.json'
if metadata_file.exists():
    remote=json.loads(metadata_file.read_text())
    summary['remote_cold_evidence']={k:remote[k] for k in ['executed_action_count','worker_execution_counts','worker_successful_cpp_compile_counts','cache_result_record_count','error_record_count']}
summary['graph']={k:raw['graph'][k] for k in ['action_count','artifact_count','cpp_compile_count','cpp_link_count','dependency_set_count']}
summary['runs']=[dict(name=r['name'],wall_seconds=r['wall_seconds'],mnemonics=r['execution']['mnemonics'],test_status=r['test_evidence']['status'],test_cached=r['test_evidence']['test_results_cached']) for r in raw['runs']]
summary['raw_files_sha256']={str(p.relative_to(args.run)).replace('\\','/'):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(args.run.rglob('*')) if p.is_file()}
args.output.parent.mkdir(parents=True,exist_ok=True)
if args.output.exists(): raise SystemExit('Refusing to replace a retained summary')
args.output.write_text(json.dumps(summary,indent=2)+'\n')
print(args.output)
