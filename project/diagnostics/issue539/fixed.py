#!/usr/bin/env python3
"""One fixed-vector terminal evaluation per first-arrival candidate; no search."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import numpy as np

ROOT = Path(__file__).resolve().parents[3]
OUT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT/'src'))
from lpf.minimax_profile import load_minimax_profile, signed_margins
from lpf.rf_core.independent import evaluate_independent_response
from lpf.search.component_constraints import _check_vector_box, validate_values
from lpf.search.evaluation import raw_numbers
from lpf.search.performance import compile_profile_grid, build_evaluation_grid, grid_fingerprint
from lpf.search.proposals import definition_from_data
from lpf.search.source import source_identity
from lpf.search.storage import sha, vector_sha

def load(p): return json.loads(p.read_text())
def save(p, data): p.write_text(json.dumps(raw_numbers(data), indent=2, allow_nan=False)+'\n')
def main():
    assert all(os.environ.get(k) == '1' for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'))
    ledger = OUT/'fixed-ledger.json'
    assert not ledger.exists(), 'STOP: existing ledger; no retry'
    arrivals = load(OUT/'arrivals.json')
    box = load(ROOT/'project/diagnostics/issue529/stage2-inputs/bounds.json')
    data = load(ROOT/'project/diagnostics/issue361/definition.json')
    assert sha(data) == 'bc50042a1b0b1ebf19c0272fb2ee944b52cd76e14eb8d44673bfa57f6033c068'
    profile = load_minimax_profile('RF-T010', root=ROOT, allow_trial=True)
    assert profile.fingerprint == 'd50e6c9fef3e41b8258c00cbd14436a3bcb1d84444d50cf4a445ccf5d288e417'
    for s in arrivals['rf_profile']['external_s2p'].values():
        assert hashlib.sha256((ROOT/s['path']).read_bytes()).hexdigest() == s['sha256']
    d = definition_from_data(data); model = profile.build_model(d)
    requirements = compile_profile_grid(profile); grid = build_evaluation_grid(requirements,17)
    assert len(grid.frequency_hz)==476 and set(grid.segment)==set(range(28)) and set(grid.setting)==set(range(6))
    assert all(np.count_nonzero(grid.segment == seg)==17 for seg in range(28))
    spots = [0,111]; assert len(set(spots))==2
    rows = [r for r in arrivals['rows'] if '0.05' in r['hits']]
    assert len(rows)==7
    starts=[]
    for row in rows:
        hit=row['hits']['0.05']; x=hit['best_vector']
        assert vector_sha(x)==hit['best_vector_sha256'] and hit['best_objective']<=.05
        _check_vector_box(x,box)
        physical=validate_values(d,model.schema,x,json.loads(profile.base_json))
        assert physical['component_policy_pass'] and physical['checked_settings']==6 and physical['min_L_eigenvalue_H']>0 and not physical['connection_role_evidence_incomplete']
        starts.append({'seed':row['seed'],'hit':hit,'physical':physical})
    # The total cap includes maximum 8 fixed and maximum 4 selected, before any RF evaluation.
    fixed={'rf_forwards':8,'rf_samples':8*476,'independent_mna_samples':16}
    tertiary={'rf_forwards':12*10001,'rf_samples':12*(10000*70+476),'independent_mna_samples':24}
    precision={'rf_forwards':16*10001,'rf_samples':16*(10000*196+28028),'independent_mna_samples':16*84}
    total={k:fixed[k]+tertiary[k]+precision[k] for k in fixed}
    assert total=={'rf_forwards':280036,'rf_samples':40217968,'independent_mna_samples':1384}
    source=source_identity(ROOT)
    state={'source':source,'source_sha256':sha(source),'fixed_source_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),'arrivals_sha256':hashlib.sha256((OUT/'arrivals.json').read_bytes()).hexdigest(),'profile':profile.fingerprint,'definition_sha256':sha(data),'bounds_sha256':sha(box),'grid_sha256':grid_fingerprint(grid),'overall_caps':{'fixed':fixed,'tertiary':tertiary,'precision':precision,'total':total},'jobs':[{'seed':r['seed'],'vector_sha256':r['hit']['best_vector_sha256'],'status':'not_started'} for r in starts]}
    save(ledger,state)
    for index, row in enumerate(starts):
        job=state['jobs'][index]; seed=row['seed']; x=row['hit']['best_vector']
        job['status']='unknown'; save(ledger,state)
        begin=time.monotonic()
        response=model.evaluator(grid).evaluate(x,check_power=True)
        assert response.policy_fingerprint==profile.fingerprint and response.grid is grid
        independent=[]
        for i in spots:
            ref=evaluate_independent_response(model,x,float(grid.frequency_hz[i]),int(grid.setting[i]))
            for key in ('s','il_db','apl_db','in_rl_db','out_rl_db'):
                assert np.allclose(getattr(response,key)[i],ref[key],rtol=0,atol=1e-9),(seed,i,key)
            independent.append({'index':i,'reference':ref})
        regions=np.array([requirements.intervals[int(i)].region for i in grid.segment])
        types=np.array([requirements.intervals[int(i)].type for i in grid.segment])
        _, margins=signed_margins(profile,grid,response)
        result={'seed':seed,'hit':row['hit'],'physical':row['physical'],'response':response,'signed_margins_db':margins,'max_signed_margin_db':float(np.max(margins)),'positive_violation_squared_sum_db2':float(np.square(np.maximum(margins,0)).sum()),'worst_il_db':float(np.max(response.il_db[types=='pass'])),'min_h2_db':float(np.min(response.il_db[regions=='H2'])),'min_h3_db':float(np.min(response.il_db[regions=='H3'])),'independent':{'status':'pass','sample_indices':spots,'results':independent},'external_passivity':'checked_on_terminal_grid','power_balance':'checked_on_terminal_grid','actual':{'rf_forwards':1,'rf_samples':476,'independent_mna_samples':2},'wall_seconds':time.monotonic()-begin}
        path=OUT/f'fixed-{seed}.json'; assert not path.exists(); save(path,result)
        job.update(status='completed', result=path.name, result_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),actual=result['actual']); save(ledger,state)
        print(seed, result['max_signed_margin_db'],flush=True)
    results=[load(OUT/j['result']) for j in state['jobs']]
    selected=sorted((r for r in results if r['max_signed_margin_db']<=.15),key=lambda r:(r['max_signed_margin_db'],r['positive_violation_squared_sum_db2'],r['seed']))[:4]
    save(OUT/'selection.json',{'selected':[{'seed':r['seed'],'vector':r['hit']['best_vector'],'vector_sha256':r['hit']['best_vector_sha256'],'search_J':r['hit']['best_objective'],'terminal_max_margin_db':r['max_signed_margin_db'],'terminal_positive_violation_squared_sum_db2':r['positive_violation_squared_sum_db2']} for r in selected], 'candidate_count':len(selected),'ordering':'terminal max margin, positive violation squared sum, seed','input_ledger_sha256':hashlib.sha256(ledger.read_bytes()).hexdigest()})
    print('selected', [r['seed'] for r in selected],flush=True)
if __name__=='__main__': main()
