"""Retain small measured remote-cache summaries; raw evidence stays local."""
import hashlib
import json
from pathlib import Path
import statistics

root=Path(__file__).resolve().parents[1]
cases=[]
for path in sorted((root/'results/raw').glob('remote-*/summary.json')):
    data=json.loads(path.read_text())
    if 'measured_command' not in data: continue
    evidence=data.get('evidence',{})
    remote=evidence.get('metadata',{})
    hits=remote.get('cache_result_record_count',0)
    misses=remote.get('cache_miss_record_count',0)
    cases.append(dict(run=path.parent.name,status=data['status'],mode=data['mode'],
        wall_seconds=data['measured_command']['wall_seconds'],
        cpp_remote_cache_hits=evidence.get('cpp_remote_cache_hits'),
        action_cache_hits=hits,action_cache_misses=misses,
        action_cache_hit_rate=(hits/(hits+misses) if hits+misses else None),
        worker_successful_cpp_compile_counts=remote.get('worker_successful_cpp_compile_counts',{}),
        expected_failure=evidence.get('negative_control'),
        raw_summary_sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
warm=[c['wall_seconds'] for c in cases if c['mode']=='warm' and c['status']=='VERIFIED']
report=dict(scope='Single physical machine; each warm run uses fresh local Bazel action/output state and a primed shared remote AC/CAS. No custom optimization or multi-machine scalability claim.',
    cache_rate_denominator='Successful action-result lookups plus NOT_FOUND action-result lookups in captured RPC logs; uncached TestRunner work is separate.',
    cases=cases,warm_statistics=dict(samples=len(warm),median_seconds=statistics.median(warm) if warm else None,min_seconds=min(warm) if warm else None,max_seconds=max(warm) if warm else None))
(root/'results/remote-cases.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report['warm_statistics']))
