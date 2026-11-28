#!/usr/bin/env python3
"""Audit standard CLI evidence and summarize paired results without RF evaluation."""
import csv
import hashlib
import json
from pathlib import Path
import sys
import numpy as np
ROOT=Path(__file__).resolve().parents[3]
OUT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'src'))
from lpf.search.storage import sha,vector_sha
RAW=Path(sys.argv[1])
def load(p): return json.loads(p.read_text())
def digest(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def stats(vals):
    return dict(zip(('min','q1','median','q3','max'),map(float,np.quantile(vals,[0,.25,.5,.75,1])),strict=True))
def main():
    output=Path(sys.argv[2]) if len(sys.argv)>2 else OUT/'results.json'; assert not output.exists()
    selected=load(OUT/'selection.json')['selected']; seeds=[r['seed'] for r in selected]
    bands=list(csv.DictReader((ROOT/'rf/bands.csv').open())); assert len(bands)==28
    allrows={}; total={'rf_forwards':7,'rf_samples':7*476,'independent_mna_samples':14}
    gridids={}
    for phase in ('tertiary','precision'):
        pre=load(OUT/f'{phase}-preflight.json'); allrows[phase]={}
        for name,pf in pre['plans'].items():
            base=RAW/phase/name; ex=load(RAW/phase/f'{name}-execution.json'); assert ex['status']=='completed' and ex['exit'] in (0,4)
            plan,state=load(base/'plan.json'),load(base/'run.json')
            assert plan==pf['plan'] and sha(plan)==state['plan_sha256']==pf['plan_sha256'] and state['status']=='completed'
            assert state['source_sha256']==pre['source_sha256'] and state['plan_raw']=={'bytes':(base/'plan.json').stat().st_size,'sha256':digest(base/'plan.json')}
            assert [j['seed'] for j in state['jobs']]==seeds
            starts=load(OUT/f'{phase}-inputs'/f'{name}-starts.json')
            searchn,terminaln=(70,476) if phase=='tertiary' else (196,28028)
            indices=[0,111] if phase=='tertiary' else [seg*1001+i for seg in range(28) for i in (0,500,1000)]
            assert plan['spot_checks']=={'terminal':indices}
            assert plan['rf_profile']['effective_sha256']=='d50e6c9fef3e41b8258c00cbd14436a3bcb1d84444d50cf4a445ccf5d288e417'
            grids=plan['grids']; assert len(grids['baseline/search']['frequency_hz'])==searchn and len(grids['terminal']['frequency_hz'])==terminaln
            ids=(grids['baseline/search']['sha256'],grids['terminal']['sha256']); gridids.setdefault(phase,ids); assert ids==gridids[phase]
            step_cfg=plan['config']['arms'][0]['steps'][0]; assert (step_cfg['solver'],step_cfg['objective'],step_cfg['aggregation'])==('trf','signed_margin_db','sum')
            expected_options={'max_evaluations':10000,'ftol':1e-6 if phase=='tertiary' else 1e-8,'x_scale':1.0 if phase=='tertiary' else 'jac','restart_sigma':({'A':.1,'B':.1,'C':.03}[name] if phase=='tertiary' else None)}
            if phase=='tertiary': expected_options['restart_center']='last' if name=='A' else 'best'
            assert step_cfg['effective_options']==expected_options
            rows=[]
            for js,jp in zip(state['jobs'],plan['jobs'],strict=True):
                job=base/js['job_id']; inp,result,receipt=(load(job/f'{k}.json') for k in ('input','result','receipt'))
                assert js['status']=='completed' and js['seed']==jp['seed']==inp['seed']==result['seed']
                assert inp['plan']==result['plan']==plan and inp['plan_sha256']==result['plan_sha256']==state['plan_sha256']
                assert inp['source']==result['source']==pre['source'] and inp['source_sha256']==result['source_sha256']==pre['source_sha256']
                assert inp['start']==starts[str(js['seed'])]['baseline'] and inp['start']['vector']==result['initial_vector'] and vector_sha(result['initial_vector'])==result['initial_vector_sha256']==inp['start']['vector_sha256']
                assert set(js['raw'])==set(receipt['files'])|{'receipt.json'}
                for f,meta in js['raw'].items():
                    path=job/f; assert meta=={'bytes':path.stat().st_size,'sha256':digest(path)}
                    if f!='receipt.json': assert receipt['files'][f]==meta
                step=result['steps'][0]; c=result['terminal']['candidates'][0]
                assert step['solver_options']==step_cfg['effective_options'] and step['grid_sha256']==grids['baseline/search']['sha256'] and step['rf_cache_mode']=='off'
                assert js['actual']==dict(rf_forwards=step['forward_count']+1,rf_samples=step['forward_count']*searchn+terminaln,independent_mna_samples=len(indices))
                assert js['reservation']==jp['reservation']==inp['reservation'] and step['forward_count']<=10000
                for k in total: total[k]+=js['actual'][k]
                assert c['vector']==step['solver_result']['x'] and vector_sha(c['vector'])==c['vector_sha256']
                physical=c['physical']; assert physical['component_policy_pass'] and physical['checked_settings']==6 and physical['min_L_eigenvalue_H']>0 and not physical['connection_role_evidence_incomplete']
                assert c['external_passivity']==c['power_balance']=='checked_on_terminal_grid'
                assert c['independent']['status']=='pass' and c['independent']['sample_indices']==indices and c['independent']['passivity']==c['independent']['power_balance']=='pass_at_samples'
                grid=c['response']['grid']; il=np.asarray(c['response']['il_db']); margins=np.asarray(c['signed_margins_db'])
                assert len(il)==terminaln and all(grid[k]==grids['terminal'][k] for k in ('frequency_hz','segment','setting'))
                assert abs(float(max(margins))-c['terminal_signed_max_margin_db'])<1e-12
                seg=np.asarray(grid['segment']); types=np.array([bands[s]['type'] for s in seg]); regions=np.array([bands[s]['region'] for s in seg])
                obs=[]; best=None; count=0; details=step['local_run_details']
                box=np.asarray(plan['search_bounds']); lo=box[:,0]; width=box[:,1]-lo; free=width>0
                rng=np.random.default_rng(js['seed'])
                for i,run in enumerate(details):
                    assert run['run_index']==i
                    if i==0: assert run['start_vector']==inp['start']['vector']
                    elif phase=='tertiary':
                        center=np.asarray(details[i-1]['final_vector'] if name=='A' else best['best_vector'])
                        z=(center[free]-lo[free])/width[free]; expected=lo.copy()
                        expected[free]=np.clip(lo[free]+np.clip(z+rng.normal(0,expected_options['restart_sigma'],free.sum()),0,1)*width[free],lo[free],box[free,1])
                        np.testing.assert_array_equal(expected,run['start_vector'])
                    for field in ('start_vector','initial_evaluated_vector','best_vector','final_vector'): assert vector_sha(run[field])==run[field+'_sha256']
                    count+=run['sensitivity_evaluations']
                    improved=best is None or run['best_objective']<best['best_objective']
                    if improved: best=run
                    obs.append({'forward':count,'local_J':run['best_objective'],'cumulative_J':best['best_objective'],'cumulative_vector_sha256':best['best_vector_sha256'],'improved':improved,'run':run})
                assert count==step['forward_count'] and len(details)==step['local_runs'] and step['restart_count']==len(details)-1
                assert best['best_vector']==c['vector'] and best['best_objective']==step['solver_result']['objective']
                cps=[]
                for p in sorted((job/'checkpoints').iterdir()):
                    cp=load(p); ob=cp['observation']; assert vector_sha(ob['vector'])==ob['vector_sha256']
                    cps.append({'forward':cp['forward_count'],'objective':ob['objective'],'vector_sha256':ob['vector_sha256'],'sha256':digest(p)})
                # CP is an instantaneous observation and may improve the best known before a run ends.
                series=[(o['forward'],o['cumulative_J']) for o in obs]+[(o['forward'],o['objective']) for o in cps]
                limits={str(n):min((v for f,v in series if f<=n),default=None) for n in (1000,2000,5000,10000)}
                improvements=[o['forward'] for o in obs if o['improved']]
                row={'seed':js['seed'],'job_id':js['job_id'],'initial_vector_sha256':result['initial_vector_sha256'],'vector':c['vector'],'vector_sha256':c['vector_sha256'],'search_J':step['solver_result']['objective'],'terminal_max_margin_db':c['terminal_signed_max_margin_db'],'terminal_positive_squared_db2':float(np.square(np.maximum(margins,0)).sum()),'worst_il_db':float(np.max(il[types=='pass'])),'min_h2_db':float(np.min(il[regions=='H2'])),'min_h3_db':float(np.min(il[regions=='H3'])),'feasible':c['performance_feasible'],'converged':step['converged'],'stop_reason':step['stop_reason'],'actual':js['actual'],'receipt_sha256':digest(job/'receipt.json'),'local_run_count':len(details),'local_observations':obs,'checkpoints':cps,'observed_best_by_forward':limits,'last_local_boundary_improvement_forward':improvements[-1],'terminal_physical_min_eigenvalue_H':physical['min_L_eigenvalue_H'],'local_wall_s':sum(r['wall_s'] for r in details)}
                rows.append(row)
            metrics=('search_J','terminal_max_margin_db','terminal_positive_squared_db2','worst_il_db','min_h2_db','min_h3_db')
            allrows[phase][name]={'rows':rows,'stats':{k:stats([r[k] for r in rows]) for k in metrics},'wall_seconds':ex['wall_seconds'],'plan_sha256':state['plan_sha256'],'run_sha256':digest(base/'run.json')}
    assert load(OUT/'tertiary-preflight.json')['source_sha256']==load(OUT/'precision-preflight.json')['source_sha256']
    assert total['rf_forwards']<=280036 and total['rf_samples']<=40217968 and total['independent_mna_samples']<=1384
    paired={}; reproducibility={}; bounds=np.asarray(load(OUT/'tertiary-inputs/bounds.json')); width=bounds[:,1]-bounds[:,0]
    for phase,conditions in allrows.items():
        base=conditions['D' if phase=='precision' else 'A']['rows']
        paired[phase]={}
        for name,cond in conditions.items():
            paired[phase][name]=[{'seed':r['seed'],'delta_from_'+('D' if phase=='precision' else 'A'):{k:r[k]-b[k] for k in ('search_J','terminal_max_margin_db','terminal_positive_squared_db2','worst_il_db','min_h2_db','min_h3_db')}} for r,b in zip(cond['rows'],base,strict=True)]
            if phase=='precision':
                # Best is selected on dense terminal max margin, squared violation and seed.
                best=min(cond['rows'],key=lambda r:(r['terminal_max_margin_db'],r['terminal_positive_squared_db2'],r['seed']))
                matches=[]
                for r in cond['rows']:
                    d=float(np.linalg.norm((np.asarray(r['vector'])-np.asarray(best['vector']))/width))
                    matches.append({'seed':r['seed'],'converged':r['converged'],'normalized_euclidean_distance_to_best':d,'within_tolerance':r['converged'] and abs(r['search_J']-best['search_J'])<=.002 and all(abs(r[k]-best[k])<=.005 for k in ('worst_il_db','min_h2_db','min_h3_db'))})
                reproducibility[name]={'best_seed':best['seed'],'best_converged':best['converged'],'matching_converged_seeds':[r['seed'] for r in matches if r['within_tolerance']],'criterion_pass':best['converged'] and sum(r['within_tolerance'] for r in matches)>=3,'matches':matches}
    report={'conditions':allrows,'paired_deltas':paired,'reproducibility':reproducibility,'actual_total_including_fixed':total,'grid_sha256':gridids,'notes':['Finite grids and external ports; no continuous-band, physical realization, or formal RF compliance guarantee.', 'CP is instantaneous; local best is known at completed local-run boundary. Prefixes do not establish alternative budget trajectories.', 'Tertiary 70-point and precision 196-point Search J are different grids, not comparable.', 'D has no tertiary budget, so this is not an equal-total-budget comparison.', 'Reproducibility tolerances are provisional; best selected by dense Terminal maximum margin then positive squared sum then seed.']}
    output.write_text(json.dumps(report,indent=2,allow_nan=False)+'\n')
    print('PASS 28 jobs, RF validations, receipt/raw SHAs, paired results. Total',total)
if __name__=='__main__': main()
