#!/usr/bin/env python3
"""Generate inputs and freeze standard CLI plans, without RF forward evaluations."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import yaml
ROOT=Path(__file__).resolve().parents[3]
OUT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'src'))
from lpf.search.component_constraints import validate_values
from lpf.search.development_plan import freeze_run
from lpf.search.plan import Loader
from lpf.search.source import source_identity
from lpf.search.storage import sha,vector_sha

def load(p): return json.loads(p.read_text())
def save(p,x):
    assert not p.exists(), p
    p.write_text(json.dumps(x,indent=2,allow_nan=False)+'\n')
def main():
    assert all(os.environ.get(k)=='1' for k in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS'))
    phase=sys.argv[1]; assert phase in ('tertiary','precision')
    raw=Path(sys.argv[2]) if phase=='precision' else None
    selection=load(OUT/'selection.json')['selected']; assert 1<=len(selection)<=4
    seeds=[r['seed'] for r in selection]; n=len(seeds)
    bounds=load(ROOT/'project/diagnostics/issue529/stage2-inputs/bounds.json')
    cfg0=yaml.safe_load((ROOT/'project/diagnostics/issue535/inputs/A.yaml').read_text())
    names=('A','B','C') if phase=='tertiary' else ('A','B','C','D')
    indices=[0,111] if phase=='tertiary' else [seg*1001+offset for seg in range(28) for offset in (0,500,1000)]
    grid_search, grid_terminal, budget_per=(70,476,{'rf_forwards':10001,'rf_samples':700476,'independent_mna_samples':2}) if phase=='tertiary' else (196,28028,{'rf_forwards':10001,'rf_samples':1988028,'independent_mna_samples':84})
    folder=OUT/f'{phase}-inputs'; folder.mkdir(exist_ok=False)
    save(folder/'bounds.json',bounds)
    reports={}; source=source_identity(ROOT)
    for name in names:
        starts={}
        for row in selection:
            seed=row['seed']; vector=row['vector']; digest=row['vector_sha256']
            if phase=='precision' and name!='D':
                plan=load(raw/name/'plan.json'); state=load(raw/name/'run.json')
                assert state['status']=='completed'
                js=next(j for j in state['jobs'] if j['seed']==seed)
                assert js['status']=='completed'
                result=load(raw/name/js['job_id']/'result.json')
                receipt=load(raw/name/js['job_id']/'receipt.json')
                for path,meta in receipt['files'].items():
                    b=(raw/name/js['job_id']/path).read_bytes(); assert len(b)==meta['bytes'] and hashlib.sha256(b).hexdigest()==meta['sha256']
                assert js['raw']['receipt.json']['sha256']==hashlib.sha256((raw/name/js['job_id']/'receipt.json').read_bytes()).hexdigest()
                assert result['initial_vector_sha256']==digest and result['plan']==plan
                c=result['terminal']['candidates'][0]; step=result['steps'][0]
                assert c['vector']==step['solver_result']['x'] and c['vector_sha256']==vector_sha(c['vector'])
                assert c['physical']['component_policy_pass'] and c['physical']['checked_settings']==6 and c['physical']['min_L_eigenvalue_H']>0 and not c['physical']['connection_role_evidence_incomplete']
                assert c['external_passivity']==c['power_balance']=='checked_on_terminal_grid' and c['independent']['status']=='pass' and c['independent']['sample_indices']==[0,111]
                assert sum(r['sensitivity_evaluations'] for r in step['local_run_details'])==step['forward_count']
                best=min(step['local_run_details'],key=lambda r:r['best_objective'])
                assert best['best_vector']==c['vector'] and best['best_objective']==step['solver_result']['objective']
                vector,digest=c['vector'],c['vector_sha256']
            starts[str(seed)]={'baseline':{'vector':vector,'vector_sha256':digest}}
        cfg=copy.deepcopy(cfg0); cfg['seeds']=seeds; cfg['terminal_points']=17 if phase=='tertiary' else 1001
        cfg['budget']={k:v*n for k,v in budget_per.items()}
        step=cfg['arms'][0]['steps'][0]
        step['points_per_interval']=2 if phase=='tertiary' else 5
        step['stop_points_per_interval']=3 if phase=='tertiary' else 9
        step['options']={'max_evaluations':10000,'ftol':1e-6 if phase=='tertiary' else 1e-8,'x_scale':1.0 if phase=='tertiary' else 'jac','restart_sigma':({'A':.1,'B':.1,'C':.03}[name] if phase=='tertiary' else None)}
        if phase=='tertiary': step['options']['restart_center']='last' if name=='A' else 'best'
        config_file=folder/f'{name}.yaml'; config_file.write_text(yaml.safe_dump(cfg,sort_keys=False))
        save(folder/f'{name}-starts.json',starts)
        plan,d,profile,model,_=freeze_run(yaml.load(config_file.read_text(),Loader=Loader),starts,root=ROOT,spot_checks={'terminal':indices},search_bounds=bounds,checkpoint_interval=1000)
        p=plan.data
        assert profile.fingerprint=='d50e6c9fef3e41b8258c00cbd14436a3bcb1d84444d50cf4a445ccf5d288e417'
        assert cfg['definition']['definition_sha256']=='bc50042a1b0b1ebf19c0272fb2ee944b52cd76e14eb8d44673bfa57f6033c068'
        assert len(p['jobs'])==n and len(p['grids']['baseline/search']['frequency_hz'])==grid_search and len(p['grids']['terminal']['frequency_hz'])==grid_terminal
        assert p['search_bounds']==bounds and p['spot_checks']=={'terminal':indices}
        assert all(j['reservation']==budget_per for j in p['jobs'])
        for j in p['jobs']:
            assert vector_sha(j['vector'])==j['vector_sha256']==starts[str(j['seed'])]['baseline']['vector_sha256']
            v=validate_values(d,model.schema,j['vector'],json.loads(profile.base_json))
            assert v['component_policy_pass'] and v['checked_settings']==6 and v['min_L_eigenvalue_H']>0 and not v['connection_role_evidence_incomplete']
        for s in p['rf_profile']['external_s2p'].values(): assert hashlib.sha256((ROOT/s['path']).read_bytes()).hexdigest()==s['sha256']
        reports[name]={'plan':p,'plan_sha256':plan.sha256}
    manifest={'source':source,'source_sha256':sha(source),'phase':phase,'selection_sha256':hashlib.sha256((OUT/'selection.json').read_bytes()).hexdigest(),'files_sha256':{p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())},'plans':reports,'reservation_per_plan':{k:v*n for k,v in budget_per.items()}}
    save(OUT/f'{phase}-preflight.json',manifest)
    print('PASS',phase,'plans',names,'seeds',seeds,'reservation/plan',manifest['reservation_per_plan'],flush=True)
if __name__=='__main__': main()
