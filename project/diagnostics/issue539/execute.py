#!/usr/bin/env python3
"""Sequentially invoke the standard develop CLI, no retry or internal runner API."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
ROOT=Path(__file__).resolve().parents[3]
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'src'))
from lpf.search.source import source_identity
from lpf.search.storage import sha

def load(p): return json.loads(p.read_text())
def write(p,v): p.write_text(json.dumps(v,indent=2,allow_nan=False)+'\n')
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat()
def main():
    phase=sys.argv[1]; raw=Path(sys.argv[2]); assert phase in ('tertiary','precision') and raw.is_dir()
    assert all(os.environ.get(k)=='1' for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'))
    pre=load(HERE/f'{phase}-preflight.json'); folder=HERE/f'{phase}-inputs'
    assert sha(source_identity(ROOT))==pre['source_sha256']
    for f,digest in pre['files_sha256'].items(): assert hashlib.sha256((folder/f).read_bytes()).hexdigest()==digest
    target=raw/phase; assert not target.exists(); target.mkdir()
    indices=[0,111] if phase=='tertiary' else [seg*1001+offset for seg in range(28) for offset in (0,500,1000)]
    for name in pre['plans']:
        cmd=[sys.executable,'scripts/run_rf_search.py','develop','--config',str(folder/f'{name}.yaml'),'--starts',str(folder/f'{name}-starts.json'),'--search-bounds',str(folder/'bounds.json'),'--output',str(target/name),'--spot-checks',json.dumps({'terminal':indices},separators=(',',':')),'--checkpoint-interval-forwards','1000','--rf-cache-mode','lk']
        record={'status':'unknown','command':cmd,'started_utc':now(),'preflight_source_sha256':pre['source_sha256']}; write(target/f'{name}-execution.json',record)
        t=time.monotonic()
        with (target/f'{name}.log').open('w') as log: proc=subprocess.run(cmd,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        record.update(exit=proc.returncode,finished_utc=now(),wall_seconds=time.monotonic()-t); write(target/f'{name}-execution.json',record)
        print(phase,name,'exit',proc.returncode,'wall',record['wall_seconds'],flush=True)
        if proc.returncode not in (0,4): print('STOP abnormal; no retry',flush=True); return 1
        plan=load(target/name/'plan.json'); state=load(target/name/'run.json')
        if plan!=pre['plans'][name]['plan'] or state['plan_sha256']!=pre['plans'][name]['plan_sha256'] or state['source_sha256']!=pre['source_sha256'] or state['status']!='completed':
            print('STOP plan/source/ledger mismatch; no retry',flush=True); return 1
        for js in state['jobs']:
            job=target/name/js['job_id']; receipt=load(job/'receipt.json')
            assert js['status']=='completed'
            for f,meta in js['raw'].items():
                b=(job/f).read_bytes(); assert len(b)==meta['bytes'] and hashlib.sha256(b).hexdigest()==meta['sha256']
                if f!='receipt.json': assert receipt['files'][f]==meta
            assert set(js['raw'])==set(receipt['files'])|{'receipt.json'}
        record['status']='completed'; write(target/f'{name}-execution.json',record)
    print('COMPLETE',phase,flush=True); return 0
if __name__=='__main__': sys.exit(main())
