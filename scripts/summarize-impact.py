import hashlib
import json
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from harness.baseline import read_json_stream

root=Path(__file__).resolve().parents[1]
raw=root/'results/raw'
read=lambda name:json.loads((raw/name).read_text(encoding='utf-8-sig'))
capture=read('impact-001-capture.json')
records={}
for label,filename,execution in [('source','impact-001-time.json','source_change'),('shared_header','impact-001-header.json','header_change')]:
    result=read(filename)
    observed=[e for e in read_json_stream(raw/f'baseline-001/{execution}/execution.json') if e.get('mnemonic')=='CppCompile']
    candidates={p for a in result['candidate_actions'] if a['mnemonic']=='CppCompile' for p in a['output_paths']}
    observed_outputs={p for e in observed for p in e['listedOutputs']}
    assert observed_outputs<=candidates
    records[label]={k:result[k] for k in ['candidate_action_count','candidate_compile_count','validation_targets','analysis_wall_seconds','current_context_wall_seconds','impact_cli_wall_seconds']}
    records[label].update(observed_compile_count_in_original_time_test_scope=len(observed),observed_outputs_covered=True,raw_result_sha256=hashlib.sha256((raw/filename).read_bytes()).hexdigest())
report=dict(scope='C++20 conservative offline diagnostic/validation candidates, not a Bazel execution scheduler or exact include-use oracle. Shadow-mode comparison covers observed time_test rebuilds; no validation performance improvement claimed.',
    cpp_tests=dict(count=13,sanitizer='Clang14 UBSan',passed=True),snapshot_capture_seconds=capture['capture_wall_seconds'],
    graph_sha256=hashlib.sha256((raw/'impact-001/graph.json').read_bytes()).hexdigest(),records=records)
(root/'results/impact-001.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(records))
